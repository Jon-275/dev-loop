"""The one way a box's work enters the owner's clone: a bundle, checked, then a ref move.

A box hands back its commits as a git bundle. :func:`accept` stores it under the clone's
common dir and fetches its objects with fsck on, so a malformed object or a ``.git``
entry (in any case or HFS-ignorable form) is refused before it is kept. It then checks
that the bundle names one ``HEAD``, needs only commits the clone has, descends from the
head the box was given, and that its new objects, with every object its pack carries
that the clone lacks, unpack to no more than the cap. Only then, in one ref transaction,
it creates ``refs/devloop/import/<task>/<n>`` and moves ``refs/heads/run/<task>``, never
a ref it names, by compare-and-set: both change, or neither does. Only the call whose
transaction commits keeps its bundle.

A refusal (:class:`Refused`) writes no ref. Once the transaction is sent, a timeout or a
disk error is :class:`Unsettled` instead: the refs may have moved, so the caller re-reads
``run/<task>`` rather than taking the bundle as refused.

Git runs here with no system or global settings and no hooks, so nothing the loop does
not choose runs while a box's objects are read.

Limits:

- The objects of a bundle refused after its fetch (another history, too large once
  unpacked) stay in the object store, unreachable, until gc prunes them. They passed
  fsck, and the unpacked cap still counts them if a later bundle names them.
- A call killed mid-way leaves its ``.<n>-<pid>-*`` folder. The next call for the task
  removes it once that process is gone, first moving its bundle into place as the record
  if the import ref names that bundle's head. A reused pid delays this until it exits.
  Recovery trusts what is under ``.git/devloop/``, which only the loop, or a Plain
  session running as the owner, can write.
- Git builds a delta's result in memory at the size the delta declares, so a delta bomb
  can use memory beyond the unpacked cap before it is refused.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from devloop.task_file import ID

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
WORK = re.compile(r"\.([1-9][0-9]*)-([1-9][0-9]{0,8})-[a-z0-9_]+")  # .<n>-<pid>-<mkdtemp's>


class Refused(Exception):
    """The bundle was refused: no ref was written."""


class Unsettled(Exception):
    """The ref transaction was sent but did not finish cleanly: the refs may have moved."""


def _parsed[T](what: str, parse: Callable[[], T]) -> T:
    """Return ``parse()`` of bytes a box controls, or refuse the bundle if they do not parse."""
    try:
        return parse()
    except (ValueError, IndexError) as error:
        raise Refused(f"{what} cannot be parsed: {error}") from error


@dataclass(frozen=True)
class Caps:
    """The most bytes a bundle may have, and the most its new objects may unpack to."""

    bundle: int = 50 * 2**20
    unpacked: int = 500 * 2**20


def _git(
    common: Path, *args: str, data: bytes = b"", late: type[Exception] = Refused
) -> subprocess.CompletedProcess[bytes]:
    """Run git on the clone at ``common`` with no outside settings and no hooks.

    A git that runs too long raises ``late``: :class:`Refused` unless it may have
    written a ref.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, LC_ALL="C")
    command = ["git", f"--git-dir={common}", "--no-replace-objects"]
    for setting in (
        "core.hooksPath=/dev/null",
        "core.fsmonitor=false",
        "core.bigFileThreshold=1m",
        "fetch.fsckObjects=true",
        "transfer.fsckObjects=true",
        "fetch.fsck.hasDotgit=error",
        "gc.auto=0",  # no repack or server info written as a side effect of a fetch
        "maintenance.auto=false",
    ):
        command += ["-c", setting]
    try:
        return subprocess.run(
            [*command, *args], input=data, capture_output=True, check=False, env=env, timeout=600
        )
    except subprocess.TimeoutExpired as error:
        raise late(f"git {args[0]} took more than 600 s") from error


def _ok(common: Path, why: str, *args: str, data: bytes = b"") -> str:
    """Run git; return its output, or refuse the bundle with ``why`` and git's words."""
    done = _git(common, *args, data=data)
    if done.returncode:
        said = done.stderr.decode(errors="replace").strip()[:300]
        raise Refused(f"{why}: {said}")
    return done.stdout.decode(errors="replace")


def accept(
    common: Path, task: str, n: int, bundle: bytes, given: str, expect: str | None, caps: Caps
) -> str:
    """Take session ``n`` of ``task``'s bundle into the clone at ``common``; return its head.

    ``given`` is the head the box was given, and ``expect`` the commit ``run/<task>``
    pointed at then (None: it did not exist). Raise :class:`Refused`, with no ref
    written, unless every check holds and the branch has not moved since. Raise
    :class:`Unsettled` when git times out or the disk fails once the ref transaction is
    sent: the refs may have moved, and the bundle is left for the next call to record.
    """
    if not ID.fullmatch(task) or n < 1 or not COMMIT.fullmatch(given):
        raise Refused(f"session {n} of task {task!r} given {given!r} is not one the loop names")
    if expect is not None and not COMMIT.fullmatch(expect):
        raise Refused(f"{expect!r} is not a commit")
    if len(bundle) > caps.bundle:
        raise Refused(f"the bundle is {len(bundle)} bytes, over the byte cap of {caps.bundle}")
    if (
        _git(common, "rev-parse", "-q", "--verify", f"refs/devloop/import/{task}/{n}").returncode
        == 0
    ):
        raise Refused(f"import {n} of {task} is already recorded: compare-and-set lost")
    if _git(common, "symbolic-ref", "-q", f"refs/heads/run/{task}").returncode == 0:
        raise Refused(f"run/{task} is a symbolic ref: only a branch of its own is moved")
    folder = common / "devloop" / "run" / "imports" / task
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _recover(common, task, folder)
        work = Path(tempfile.mkdtemp(prefix=f".{n}-{os.getpid()}-", dir=folder))  # its own
    except OSError as error:
        raise Refused(f"the bundle cannot be stored: {error}") from error
    keep = False  # whether the refs may have moved with the record not yet in place
    try:
        try:
            (work / "bundle").write_bytes(bundle)
        except OSError as error:
            raise Refused(f"the bundle cannot be stored: {error}") from error
        head = _checked(common, task, n, work, given, expect, caps)
        absent = "0" * len(head)
        moves = (
            f"start\noption no-deref\ncreate refs/devloop/import/{task}/{n} {head}\n"
            f"option no-deref\nupdate refs/heads/run/{task} {head} {expect or absent}\n"
            "prepare\ncommit\n"
        )
        keep = True  # an interrupt, a timeout or a failed move leaves it for _recover
        unsettled = f"the refs may have moved: re-read run/{task} and import {n}"
        try:
            done = _git(common, "update-ref", "--stdin", data=moves.encode(), late=Unsettled)
            if done.returncode:  # git's transaction failed whole: no ref moved
                keep = False
                said = done.stderr.decode(errors="replace").strip()[:300]
                raise Refused(f"compare-and-set on run/{task} lost: {said}")
            (work / "bundle").replace(folder / f"{n}.bundle")  # committed: kept as the record
        except OSError as error:  # git could not run, or the record could not be moved
            raise Unsettled(f"{unsettled}: {error}") from error
        except Unsettled as error:
            raise Unsettled(f"{unsettled}: {error}") from error
        keep = False
        return head
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)


def _recover(common: Path, task: str, folder: Path) -> None:
    """Finish or remove the folders in ``folder`` left by calls whose process is gone."""
    for stale in folder.glob(".*"):
        name = WORK.fullmatch(stale.name)
        if not name or int(name[2]) < 2:
            continue  # not a work folder this module makes
        n, pid = name.groups()
        try:
            os.kill(int(pid), 0)
            continue  # its call may still be running
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        ref = _git(common, "rev-parse", "-q", "--verify", f"refs/devloop/import/{task}/{n}")
        heads = _git(common, "bundle", "list-heads", str(stale / "bundle")).stdout.split()
        record = folder / f"{n}.bundle"
        if heads[:1] == ref.stdout.split() and heads and not record.exists():
            with contextlib.suppress(FileNotFoundError):  # another call took it first
                (stale / "bundle").replace(record)  # killed after its transaction committed
        shutil.rmtree(stale, ignore_errors=True)


def _checked(
    common: Path, task: str, n: int, work: Path, given: str, expect: str | None, caps: Caps
) -> str:
    """Check the bundle in ``work`` and fetch it, as :func:`accept` says; return its head."""
    stored, pack = work / "bundle", work / "carried.pack"
    _ok(
        common,
        "the bundle is malformed or needs commits the clone lacks",
        "bundle",
        "verify",
        "-q",
        str(stored),
    )
    heads = _ok(
        common, "the bundle's heads cannot be read", "bundle", "list-heads", str(stored)
    ).split()
    if len(heads) != 2 or heads[1] != "HEAD" or not COMMIT.fullmatch(heads[0]):
        raise Refused(f"the bundle must name one HEAD, and names {' '.join(heads)[:200]!r}")
    head = heads[0]
    data = stored.read_bytes()
    _, blank, body = data.partition(b"\n\n")  # the pack, after the header
    if not blank:
        raise Refused("the bundle has no blank line after its header")
    _ok(common, "unreadable pack", "index-pack", "--stdin", "--fix-thin", str(pack), data=body)
    idx = pack.with_suffix(".idx").read_bytes()
    listed = _ok(common, "the pack cannot be listed", "show-index", data=idx)
    carried = _parsed("the pack's index", lambda: listed.split()[1::3])
    known = _ok(
        common,
        "the clone's objects cannot be listed",
        "cat-file",
        "--batch-check=%(objectname)",
        data="\n".join(carried).encode(),
    )
    lacked = [line.split()[0] for line in known.splitlines() if line.endswith(" missing")]
    _ok(
        common,
        "fsck refused the bundle's objects",
        "fetch",
        "-q",
        "--no-tags",
        "--no-write-fetch-head",
        str(stored),
        "HEAD",
    )
    if _ok(common, "the bundle's head cannot be read", "cat-file", "-t", head).strip() != "commit":
        raise Refused(f"the bundle's head {head} is not a commit")
    for base in (given, expect):  # run/<task> only ever fast-forwards
        if base and _git(common, "merge-base", "--is-ancestor", base, head).returncode:
            raise Refused(f"the bundle's head {head} does not descend from {base}")
    new = _ok(
        common,
        "the new objects cannot be listed",
        "rev-list",
        "--objects",
        "--no-object-names",
        head,
        f"^{given}",
    )
    sizes = _ok(
        common,
        "the new objects cannot be sized",
        "cat-file",
        "--batch-check=%(objectsize)",
        data="\n".join({*new.split(), *lacked}).encode(),
    )
    if "missing" in sizes:  # the fetch skipped the pack, since the clone has its head
        raise Refused("the bundle carries objects its fetch did not keep")
    unpacked = _parsed("the object sizes", lambda: sum(int(size) for size in sizes.split()))
    if unpacked > caps.unpacked:
        raise Refused(f"the bundle unpacks to {unpacked} bytes, over the cap of {caps.unpacked}")
    return head
