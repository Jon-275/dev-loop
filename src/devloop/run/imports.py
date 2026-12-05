"""The one way a box's work enters the owner's clone: a bundle, checked, then a ref move.

A box hands back its commits as a git bundle. :func:`accept` stores it under the clone's
common dir and fetches its objects with fsck on, so a malformed object or a ``.git``
entry (in any case or HFS-ignorable form) is refused before it is kept. It then checks
that the bundle names one ``HEAD``, needs only commits the clone has, descends from the
head the box was given, and that its new objects, with every object its pack carries
that the clone lacks, unpack to no more than the cap. Only then, in one ref transaction,
it creates ``refs/devloop/import/<task>/<n>`` and moves ``refs/heads/run/<task>``, never
a ref it names, by compare-and-set: both change, or neither does. The call whose
transaction commits keeps its bundle as the record.

A refusal (:class:`Refused`) writes no ref. If the transaction fails, times out, cannot
start, or its record cannot be moved into place, git is gone by then, and the call reads
the refs back: if the import ref and ``run/<task>`` both name the head, the import
stands, so the record is placed (never over one already there) and the head returned;
if the import ref does not name it, the bundle is refused. It is :class:`Unsettled`
when the read fails, when the record cannot be placed, or when the import ref names the
head but ``run/<task>`` does not: the refs may have moved, so the caller re-reads
``run/<task>``, and the next call, in this process or another, records it. A rival
call for the same import with the same head is told it stands.

Git runs here with no system or global settings and no hooks, so nothing the loop does
not choose runs while a box's objects are read.

Limits:

- The objects of a bundle refused after its fetch (another history, too large once
  unpacked) stay in the object store, unreachable, until gc prunes them. They passed
  fsck, and the unpacked cap still counts them if a later bundle names them.
- A call killed mid-way, or left unsettled, leaves its ``.<n>-<pid>-*`` folder. The next
  call for the task removes it once that call is over (its process is gone, or, in this
  process, the call has returned), first moving its bundle into place as the record if
  the import ref names that bundle's head. A reused pid delays this until it exits.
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
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from devloop.task_file import ID

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
WORK = re.compile(r"\.([1-9][0-9]*)-([1-9][0-9]{0,8})-[a-z0-9_]+")  # .<n>-<pid>-<mkdtemp's>
#: The work folders of this process's calls still running, so recovery leaves them be,
#: by device and inode, which every spelling of the clone's path shares. A count, as a
#: freed inode can be given to a new folder before the old call forgets it.
_LIVE: dict[tuple[int, int], int] = {}
_LIVE_LOCK = threading.Lock()


class Refused(Exception):
    """The bundle was refused: no ref was written."""


class Unsettled(Exception):
    """The ref transaction was sent, and whether it committed cannot be read back."""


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
    :class:`Unsettled` when the ref transaction did not finish cleanly and the import ref
    cannot be read back, or the record cannot be moved into place: the refs may have
    moved, and the bundle is left for the next call to record.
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
        with _LIVE_LOCK:  # made and marked live at once, so no recovery takes it
            work = Path(tempfile.mkdtemp(prefix=f".{n}-{os.getpid()}-", dir=folder))
            live = _inode(work)
            _LIVE[live] = _LIVE.get(live, 0) + 1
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
        keep = True  # an interrupt, or an unsettled end, leaves it for _recover
        try:
            done = _git(common, "update-ref", "--stdin", data=moves.encode(), late=Unsettled)
            if done.returncode == 0:
                (work / "bundle").replace(folder / f"{n}.bundle")  # kept as the record
                keep = False
                return head
            why = f"git said: {done.stderr.decode(errors='replace').strip()[:300]}"
        except (Unsettled, OSError) as error:  # timed out (git killed and reaped), or a disk error
            why = str(error)
        try:
            _settle(common, task, n, head, work, why)
        except Refused:
            keep = False  # it did not commit: nothing moved, nothing to record
            raise
        keep = False
        return head
    finally:
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
        with _LIVE_LOCK:
            _LIVE[live] -= 1
            if not _LIVE[live]:
                del _LIVE[live]


def _inode(path: Path) -> tuple[int, int]:
    """Return the device and inode of ``path``, the same under any spelling of it."""
    seen = os.stat(path)
    return seen.st_dev, seen.st_ino


def _settle(common: Path, task: str, n: int, head: str, work: Path, why: str) -> None:
    """Read back whether the ref transaction of ``work`` committed, as git is gone now.

    If the import ref names ``head`` and so does ``run/<task>``, the import stands: place
    the record unless one is there. A rival call for the same ``n`` and head that lost
    the compare-and-set lands here too and is told the import stands, which it does; it
    keeps the record a committed call placed, but if the committer's own git also ended
    uncleanly, either bundle, both checked, may be the record. Raise :class:`Refused` if
    the import ref does not name ``head``, and :class:`Unsettled` if the refs cannot be
    read, only the import ref moved, or the record cannot be placed.
    """
    ref, branch = f"refs/devloop/import/{task}/{n}", f"refs/heads/run/{task}"
    unsettled = f"the refs may have moved: re-read run/{task} and import {n} ({why})"
    try:
        read = _git(
            common, "for-each-ref", "--format=%(refname) %(objectname) %(symref)", ref, branch
        )
    except (Refused, OSError) as error:
        raise Unsettled(f"{unsettled}: {error}") from error
    if read.returncode:
        raise Unsettled(f"{unsettled}: the refs cannot be read")
    lines = read.stdout.decode(errors="replace").splitlines()
    if f"{ref} {head} " not in lines:
        raise Refused(f"compare-and-set on run/{task} lost: {why}")
    if f"{branch} {head} " not in lines:
        raise Unsettled(f"{unsettled}: run/{task} does not name {head}")
    try:
        os.link(work / "bundle", work.parent / f"{n}.bundle")  # never over another's record
    except FileExistsError:
        pass  # placed by the call that committed, or by its rival with the same head
    except OSError as error:
        raise Unsettled(f"{unsettled}: the record cannot be kept: {error}") from error


def _recover(common: Path, task: str, folder: Path) -> None:
    """Finish or remove the folders in ``folder`` left by calls that are over.

    A call is over when its process is gone or, for this process, when it has returned.
    """
    for stale in folder.glob(".*"):
        name = WORK.fullmatch(stale.name)
        if not name or int(name[2]) < 2:
            continue  # not a work folder this module makes
        n, pid = name.groups()
        if int(pid) == os.getpid():
            with _LIVE_LOCK:
                try:
                    if _inode(stale) in _LIVE:
                        continue  # a call in this process is still using it
                except FileNotFoundError:
                    continue  # its call has removed it
        else:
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
