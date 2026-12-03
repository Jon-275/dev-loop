"""``devloop upgrade``: move a project's pins to the installed devloop, all together.

The installed devloop is the target: its templates are the ones rendered, so no other
release can be. ``upgrade`` re-renders every caller workflow ``devloop init --callers``
wrote (its seal names the caller and the values it was rendered with) at the ref of the
installed release, sets ``framework.version`` to that release's minor version, then
re-renders what ``devloop sync`` renders. It prints the sections of ``docs/upgrading.md``
that lie between the old version and the new one: those are steps for a person, which
nothing here checks.

The ref is found as ``init`` finds it (:func:`devloop.init._resolve`): the commit the
install records, or ``--ref``. Nothing is read from the network and nothing is sent.

States and invariants:

- Old: every pin at the old ref and version. New: every pin at the target ref, the
  installed minor in ``framework.version``, and nothing for sync to do.
- The old release is the lowest the project names: ``framework.version`` and every tag
  the workflows call. A commit's release cannot be told offline: when a caller moves
  from one and ``framework.version`` is already new, the steps are "not judged".
- Every refusal is decided before the first write, on the whole planned tree: a target
  that is not a commit or tag, a tag newer than the target or the installed release, a
  workflow it may not move, a caller the new templates cannot render from its seal, a
  ``devloop.toml`` it may not edit, a layout sync refuses, and any pin problem the
  moved workflows would have.
- The callers are written under sync's lock from a plan made again under it, then sync
  runs, then the steps are printed, and ``devloop.toml`` is written last. A run that
  stops before that last write still has the old version, so running it again prints
  the steps again and finishes; one that stops after it has printed them.
- ``--dry-run`` writes nothing.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from devloop import __version__
from devloop.config import CONFIG_FILE, ConfigError, load_config
from devloop.init import (
    Request,
    _folders,
    _resolve,
)
from devloop.pins import (
    TAG,
    is_pin,
    read_workflows,
    refs,
    text_problems,
)
from devloop.repin import Refused, callers, config_with_version
from devloop.sync import TEMPORARY_DIR, SyncError, _locked, _own_folder, _write, apply
from devloop.sync import plan as sync_plan

#: A heading of ``docs/upgrading.md`` that a release's steps sit under.
_HEADING = re.compile(r"## From (\d+)\.(\d+) to (?:(\d+)\.(\d+)|the next version)\s*")
DOCS_URL = "https://github.com/Jon-275/dev-loop/blob/{ref}/docs/upgrading.md"


@dataclass(frozen=True)
class Plan:
    """What an upgrade writes, and what its user should read."""

    ref: str
    #: The old release's minor version, or ``None`` when a commit hides it.
    old: str | None
    new: str
    #: Each workflow to write, by project path, with its new bytes.
    files: dict[str, bytes]
    #: ``devloop.toml`` with the new version, or ``None`` when it has it already.
    config: bytes | None
    notes: list[str] = field(default_factory=list)
    #: The sections of ``docs/upgrading.md`` between the old version and the new.
    sections: list[str] = field(default_factory=list)
    #: Why the steps are not judged (an unknown old release, a heading not placed).
    not_judged: list[str] = field(default_factory=list)
    #: The refs this upgrade moves from, a stopped run's included: what its record names.
    moved_from: tuple[str, ...] = ()


def _minor(version: str) -> tuple[int, int]:
    """Return the first two numbers of a version (``N.N`` or ``N.N.N``)."""
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def _release(tag: str) -> tuple[int, ...]:
    """Return a release tag ``vA.B.C`` as numbers."""
    return tuple(int(n) for n in tag[1:].split("."))


def _notes_text() -> str:
    """Return ``docs/upgrading.md``: packaged in the wheel, or from a source checkout.

    Raises:
        SyncError: neither can be read; the sections are never left out silently.

    """
    packaged = resources.files("devloop").joinpath("upgrading.md")
    if packaged.is_file():
        return packaged.read_text("utf-8")
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file() and (checkout / "docs/upgrading.md").is_file():
        return (checkout / "docs/upgrading.md").read_text("utf-8")
    raise SyncError("this install has no docs/upgrading.md to print the upgrade's steps from")


def sections(text: str, old: str, new: str) -> tuple[list[str], list[str]]:
    """Return the sections from ``old`` to ``new``, and each ``## From`` heading not placed.

    A section ``## From A.B to C.D`` applies when ``old <= A.B`` and ``C.D <= new``.
    "to the next version" is the step from ``A.B`` to the minor after it, the heading the
    release renames.
    """
    low, high = _minor(old), _minor(new)
    found, unplaced = [], []
    for part in re.split(r"(?m)^(?=## )", text):
        if not part.startswith("## From "):
            continue
        head = _HEADING.fullmatch(part.split("\n", 1)[0])
        if head is None:
            unplaced.append(part.split("\n", 1)[0])
            continue
        start = int(head[1]), int(head[2])
        end = (int(head[3]), int(head[4])) if head[3] else (start[0], start[1] + 1)
        if low <= start and end <= high:
            found.append(part.rstrip() + "\n")
    return found, unplaced


def _old(current: str, moving: set[str], new: str, notes: list[str]) -> str | None:
    """Return the lowest release the project names, or ``None`` when a commit hides it.

    ``moving`` are the refs that move to the target. Each tag gives its minor; a commit
    gives nothing, so with ``framework.version`` already new the old release is unknown.
    """
    lowest = min([_minor(current)] + [_minor(r[1:]) for r in moving if re.fullmatch(TAG, r)])
    commits = sorted(r for r in moving if not re.fullmatch(TAG, r))
    for commit in commits:
        notes.append(f"not checked: which release commit {commit} is, or that it is older")
    if commits and lowest == _minor(new):
        return None
    return f"{lowest[0]}.{lowest[1]}"


#: What a run that has started writing records: the old release, so a run after a stop
#: still knows it when the workflows that named it have already moved. Removed at the end.
RECORD = ".devloop/upgrade.json"


def _recorded(
    root: Path, old: str | None, target: str, named: set[str], notes: list[str]
) -> tuple[str | None, set[str]]:
    """Return the old release a stopped run of this upgrade recorded, and the refs it moved.

    ``old`` is what the pins say now, ``None`` when a commit hides it, and ``named`` every
    ref the workflows name now. The record is trusted only when it is this run's: its
    target is ``target``, and the workflows name nothing but the refs it moved from and
    the target. Then it gives the old release unless the pins prove an older one. Any
    other record is stale or unreadable, and the old release is not known.
    """
    path = root / RECORD
    if not path.exists() and not path.is_symlink():
        return old, set()
    try:
        record = json.loads(path.read_bytes())
        found, ref, moved = record.get("old"), record.get("ref"), record.get("from")
    except (OSError, ValueError, AttributeError):
        found = ref = moved = None
    if (
        not isinstance(found, str)
        or not re.fullmatch(r"\d+\.\d+", found)
        or ref != target
        or not isinstance(moved, list)
        or not all(isinstance(r, str) for r in moved)
        or not named <= set(moved) | {target}
    ):
        notes.append(f"{RECORD} is not a record of this upgrade to {target}: not used")
        return None, set()
    notes.append(f"{RECORD}, left by a stopped run, names the old release {found}")
    # The record wins over commits, which hide the old release; a tag older than it wins.
    return (found if old is None else min(old, found, key=_minor)), set(moved)


def plan(root: Path, ref: str | None) -> Plan:
    """Return everything an upgrade of ``root`` to the installed devloop would write.

    Raises:
        Refused: anything the module's invariants list as a refusal.
        ConfigError: ``devloop.toml`` does not load.
        SyncError: no ref (see :func:`devloop.init._resolve`), a layout sync refuses, or
            no upgrade notes.

    """
    config = load_config(root / CONFIG_FILE)
    current, new = config.framework.version, ".".join(__version__.split(".")[:2])
    installed = _release(f"v{__version__}")
    if _minor(current) > _minor(new):
        raise Refused(
            f"framework.version is {current}, newer than the installed devloop {__version__}: "
            "install that release instead. Nothing was written"
        )
    target, notes = _resolve(Request((), ref))
    if not is_pin(target):
        raise Refused(f"--ref {target!r} is not a 40-character commit or a release tag")
    if ref is None:
        notes.append(
            f"the callers are pinned to {target}, the commit devloop {__version__} was "
            "installed from; whether that is the release or a later commit is not checked"
        )
    if why := _folders(root):
        raise Refused(f"{why}: upgrade writes no workflow through it. Nothing was written")
    sync_plan(root, config)  # a layout sync refuses is refused before anything is written
    _own_folder(root, RECORD)
    texts, unread = read_workflows(root)
    if unread:
        raise Refused("; ".join(unread) + ". Nothing was written")
    every: set[str] = set().union(*(refs(text) for text in texts.values()))
    moving = every - {target}
    ahead = [
        r
        for r in moving
        if re.fullmatch(TAG, r)
        and (
            _release(r) > installed
            or (re.fullmatch(TAG, target) and _release(r) > _release(target))
        )
    ]
    if ahead:
        raise Refused(
            f"the workflows call {', '.join(sorted(ahead))}, newer than {target}: that is a "
            "downgrade. Install that release instead. Nothing was written"
        )
    files = callers(texts, target, new, notes)
    left = text_problems({**texts, **{r: d.decode("utf-8") for r, d in files.items()}}, new)
    if left:
        raise Refused(f"moved, the workflows would still differ: {'; '.join(left)}")
    named = moving | ({target} if target in every else set())
    old, moved = _recorded(root, _old(current, moving, new, notes), target, named, notes)
    found: list[str] = []
    not_judged: list[str] = []
    if old is None:
        not_judged.append(
            f"the callers move from a commit and framework.version is already {new}: which "
            "release they were at is not known, so which steps apply is not judged"
        )
    elif old != new:
        found, unplaced = sections(_notes_text(), old, new)
        not_judged += [f"the heading {h!r} names no version upgrade can place" for h in unplaced]
    edited = config_with_version(root, new)
    return Plan(
        target, old, new, files, edited, notes, found, not_judged, tuple(sorted(moved | moving))
    )


def upgrade(
    root: Path, ref: str | None, dry_run: bool, report: Callable[[Plan, list[str]], None]
) -> Plan:
    """Plan the upgrade and, unless ``dry_run``, make it; ``report`` prints it.

    The workflows are written from a plan made again under sync's lock; sync then runs
    (it takes the lock itself), ``report`` prints the steps, and ``devloop.toml`` is
    written last, so a stop before it leaves the old version for the next run to read.
    """
    first = plan(root, ref)
    if dry_run:  # what sync would do now: the version is not in anything it renders
        report(
            first,
            [
                f"would {c.action} {c.path}"
                for c in sync_plan(root, load_config(root / CONFIG_FILE))
            ],
        )
        return first
    _own_folder(root, TEMPORARY_DIR)
    with _locked(root):
        again = plan(root, ref)
        if again.files or again.config is not None:  # before the first write, durably
            record = {"old": again.old, "ref": again.ref, "from": list(again.moved_from)}
            _write(root, RECORD, json.dumps(record).encode())
        for rel in sorted(again.files):
            _write(root, rel, again.files[rel])
    synced = apply(root, load_config(root / CONFIG_FILE))
    report(again, [f"{c.action} {c.path}" for c in synced])
    with _locked(root):
        version = config_with_version(root, again.new)
        if version is not None:
            _write(root, CONFIG_FILE, version)
        (root / RECORD).unlink(missing_ok=True)  # the last step: the steps were printed
        temporary = root / TEMPORARY_DIR
        if temporary.is_dir() and not any(temporary.iterdir()):
            temporary.rmdir()
    return again


def _printer(dry_run: bool) -> Callable[[Plan, list[str]], None]:
    """Return what prints a plan, the files sync changed, the notes and the steps."""

    def show(done: Plan, synced: list[str]) -> None:
        """Print ``done`` and what sync did."""
        verb = "would write" if dry_run else "writing"
        print(f"devloop {done.old or 'unknown'} -> {done.new}, callers at {done.ref}")
        for rel in sorted(done.files) + ([CONFIG_FILE] if done.config else []):
            print(f"{verb} {rel}")
        for line in synced:
            print(f"sync: {line}")
        for note in done.notes:
            print(f"note: {note}")
        if done.sections:
            print(f"\nSteps from {DOCS_URL.format(ref=done.ref)}, which upgrade does not check:\n")
            print("\n".join(done.sections))
            print(f"{len(done.sections)} section(s) of steps to apply by hand: not judged")
        for why in done.not_judged:
            print(f"not judged: {why} ({DOCS_URL.format(ref=done.ref)})")

    return show


def main(argv: Sequence[str]) -> int:
    """Run ``devloop upgrade``: 0 done, 1 refused, 2 could not run, 3 steps not judged."""
    parser = argparse.ArgumentParser(prog="devloop upgrade", description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    parser.add_argument("--ref", help="the commit of the installed release, if not recorded")
    parser.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    args = parser.parse_args(argv)
    try:
        done = upgrade(args.root.resolve(), args.ref, args.dry_run, _printer(args.dry_run))
    except Refused as error:
        print(f"devloop upgrade: {error}", file=sys.stderr)
        return 1
    except (ConfigError, SyncError, OSError, UnicodeDecodeError) as error:
        print(f"devloop upgrade: {error}", file=sys.stderr)
        return 2
    return 3 if not args.dry_run and (done.sections or done.not_judged) else 0
