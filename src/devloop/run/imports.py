"""The one way a box's work enters the owner's clone: a bundle, checked, then a ref move.

A box hands back its commits as a git bundle. :func:`accept` stores it under the clone's
common dir and fetches its objects with fsck on, so a malformed object or a ``.git``
entry (in any case or HFS-ignorable form) is refused before it is kept. It then checks
that the bundle names one ``HEAD``, needs only commits the clone has, descends from the
head the box was given, and unpacks to no more than the cap. Only then, in one ref
transaction, it creates ``refs/devloop/import/<task>/<n>`` and moves
``refs/heads/run/<task>`` by compare-and-set: both change, or neither does.

Git runs here with no system or global settings and no hooks, so nothing the loop does
not choose runs while a box's objects are read.

A limit: the objects of a bundle refused after its fetch (another history, too large
once unpacked) stay in the object store, unreachable, until gc prunes them. They passed
fsck, and the unpacked cap still counts them if a later bundle names them.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from devloop.task_file import ID

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class Refused(Exception):
    """The bundle was refused: no ref was written."""


@dataclass(frozen=True)
class Caps:
    """The most bytes a bundle may have, and the most its new objects may unpack to."""

    bundle: int = 50 * 2**20
    unpacked: int = 500 * 2**20


def _git(common: Path, *args: str, data: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    """Run git on the clone at ``common`` with no outside settings and no hooks."""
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
        raise Refused(f"git {args[0]} took more than 600 s") from error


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
    written, unless every check holds and the branch has not moved since.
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
    stored = common / "devloop" / "run" / "imports" / task / f"{n}.bundle"
    try:
        stored.parent.mkdir(parents=True, exist_ok=True)
        part = stored.with_name(stored.name + ".part")
        part.write_bytes(bundle)
        part.replace(stored)
    except OSError as error:
        raise Refused(f"the bundle cannot be stored: {error}") from error
    try:
        return _checked(common, task, n, stored, given, expect, caps)
    except Refused:
        stored.unlink(missing_ok=True)  # only an accepted bundle is kept, as its record
        raise


def _checked(
    common: Path, task: str, n: int, stored: Path, given: str, expect: str | None, caps: Caps
) -> str:
    """Check the bundle at ``stored`` and take it in, as :func:`accept` says; return its head."""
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
        data=new.encode(),
    )
    unpacked = sum(int(size) for size in sizes.split())
    if unpacked > caps.unpacked:
        raise Refused(f"the bundle unpacks to {unpacked} bytes, over the cap of {caps.unpacked}")
    absent = "0" * len(head)
    moves = (
        f"start\ncreate refs/devloop/import/{task}/{n} {head}\n"
        f"update refs/heads/run/{task} {head} {expect or absent}\nprepare\ncommit\n"
    )
    _ok(common, f"compare-and-set on run/{task} lost", "update-ref", "--stdin", data=moves.encode())
    return head
