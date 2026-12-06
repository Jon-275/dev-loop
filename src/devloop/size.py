"""``devloop size``: report a pull request's size and flag one over ``pr.max_lines``.

It counts added plus deleted lines on GitHub's merge ref (``HEAD^1..HEAD``, or
``REV^1..REV`` with ``--merge REV``), leaving
out the paths in ``pr.exclude``, the marked blocks in ``pr.exclude_blocks`` and the
skill copies ``devloop sync`` writes. Every excluded file is named. No ``.gitattributes``
changes the count: attributes are read from the empty tree (git 2.41 or later), so only
the machine's own attributes (``$GIT_DIR/info/attributes``, ``core.attributesFile``),
which no pull request can set, and a file's content decide whether git calls it binary.
A binary file's lines are counted as text, and it is named (decision 0031). Lines in files that
match ``pr.test_paths`` count half: the figure judged is the other lines plus half the
test lines, rounded up once on the total (decision 0019). Both parts and the raw total
are printed. Over the limit it fails unless the PR has the ``pr.large_label`` label.
An event known to carry no pull request (``NO_PR_EVENTS``), whose payload names none,
passes: there is nothing to measure. A pull request is measured or not judged, exit 3
(decision 0030): on a git that cannot be read, a shallow checkout that stops at the
merge, any other event (``merge_group`` included) or one whose payload cannot be read
or carries a pull request, a merge ref missing or not the pull request's (its second
parent is not the event's head), and labels that cannot be read, or only from a re-run's
payload, for a pull request over the limit.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path

from devloop.config import Config, ExcludeBlock
from devloop.git import GitTimeout, failure, file_at, git, git_raw, is_merge_ref
from devloop.github import carries_pull_request, current_labels, head_sha
from devloop.sync import MANIFEST

TOP_FILES = 10
SYNC_REASON = "written by devloop sync"
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_OPTIONS = (
    "--no-color",
    "--no-relative",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--ignore-submodules=none",
)
#: The empty tree of each object format. Diffs read their attributes from it, so no
#: ``.gitattributes`` (the pull request's, the base's or the working tree's) changes the
#: count: ``* -diff`` once made every file binary and counted 0 lines.
EMPTY_TREES = {
    "sha1": "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "sha256": "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}
#: What ``devloop size`` says when git refuses ``--attr-source`` (added in git 2.41).
OLD_GIT = "this git does not know --attr-source; devloop size needs git 2.41 or later"
#: The events whose pull request is measured; another that carries one is not judged.
PR_EVENTS = ("pull_request", "pull_request_target")
#: The events known to carry no pull request, which pass with "nothing to do". Every
#: other event is not judged: ``workflow_run`` and the check events list pull requests,
#: ``merge_group`` names one only in its ``head_ref``, and an event not listed may too.
NO_PR_EVENTS = ("push", "schedule", "workflow_dispatch", "release", "create")


def merge_ref(rev: str) -> tuple[str, str]:
    """Return the merge ``rev``'s first parent (the base) and the merge itself."""
    return f"{rev}^1", rev


@dataclass(frozen=True)
class FileCount:
    """Lines one file adds and deletes, why any are not counted, and whether they count half."""

    path: str
    added: int
    deleted: int
    reason: str = ""
    test: bool = False
    binary: bool = False

    @property
    def lines(self) -> int:
        """Added plus deleted lines."""
        return self.added + self.deleted


@dataclass(frozen=True)
class Size:
    """A pull request's counted and excluded line changes."""

    counted: tuple[FileCount, ...]
    excluded: tuple[FileCount, ...]

    @property
    def total(self) -> int:
        """Counted added plus deleted lines, test lines in full: the raw total."""
        return sum(item.lines for item in self.counted)

    @property
    def full(self) -> int:
        """Counted lines outside ``pr.test_paths``: source and docs, counted in full."""
        return sum(item.lines for item in self.counted if not item.test)

    @property
    def tests(self) -> int:
        """Counted lines in ``pr.test_paths``, before they are halved."""
        return sum(item.lines for item in self.counted if item.test)

    @property
    def weighted(self) -> int:
        """The figure judged against ``pr.max_lines``: full lines plus half the test lines.

        Rounded up once, on the test total, so splitting tests into files never lowers it.
        """
        return self.full + math.ceil(self.tests / 2)

    @property
    def excluded_total(self) -> int:
        """Added plus deleted lines left out of the count."""
        return sum(item.lines for item in self.excluded)


def _no_attributes(root: Path) -> str:
    """Return git's option that reads attributes from the empty tree of ``root``'s format.

    Raises:
        ValueError: the repository's object format is not one devloop knows.

    """
    form = git(root, "rev-parse", "--show-object-format").strip()
    if form not in EMPTY_TREES:
        raise ValueError(f"unknown object format {form[:40]!r}")
    return f"--attr-source={EMPTY_TREES[form]}"


def _explained(error: subprocess.CalledProcessError) -> subprocess.CalledProcessError:
    """Return ``error``, or, when git refused ``--attr-source``, one that says why."""
    said = error.stderr if isinstance(error.stderr, str) else ""
    if "unknown option" in said and "attr-source" in said:
        return subprocess.CalledProcessError(error.returncode, error.cmd, error.output, OLD_GIT)
    return error


def _diff(root: Path, *args: str) -> str:
    """Run ``git diff`` with ``args`` and no attributes from any ``.gitattributes``.

    Attributes come from the empty tree of the repository's object format. A git older
    than 2.41 refuses ``--attr-source``: that is raised as a failure that says so, never
    measured without it.

    Raises:
        ValueError: the repository's object format is not one devloop knows.
        subprocess.CalledProcessError: git failed, or is older than 2.41.

    """
    try:
        return git(root, _no_attributes(root), "diff", *_OPTIONS, *args)
    except subprocess.CalledProcessError as error:
        raise _explained(error) from None


def _as_text(root: Path, item: FileCount, revs: tuple[str, str]) -> FileCount:
    """Return ``item``, a file git calls binary, with its lines counted as text.

    The diff is read as bytes with ``--text``: one NUL byte must not hide a file's lines
    (decision 0031). Lines end at a line feed only, as git splits them.
    """
    try:
        patch = git_raw(
            root,
            _no_attributes(root),
            "diff",
            *_OPTIONS,
            "-U0",
            "--text",
            *revs,
            "--",
            f":(top,literal){item.path}",
        )
    except subprocess.CalledProcessError as error:
        raise _explained(error) from None
    added = deleted = 0
    in_hunk = False
    for line in patch.split(b"\n"):
        if line.startswith(b"diff --git "):  # a type change is two patches: headers again
            in_hunk = False
        elif line.startswith(b"@@ "):
            in_hunk = True
        elif in_hunk and line.startswith(b"+"):
            added += 1
        elif in_hunk and line.startswith(b"-"):
            deleted += 1
    return replace(item, added=added, deleted=deleted)


def _numstat(root: Path, revs: tuple[str, str]) -> list[FileCount]:
    """Return each file's added and deleted lines from ``revs[0]`` to ``revs[1]``.

    A file git counts no lines in (binary) counts 0 here and is marked binary.
    """
    counts = []
    for record in _diff(root, "--numstat", "-z", *revs).split("\0"):
        if record:
            added, deleted, path = record.split("\t", 2)
            counts.append(
                FileCount(
                    path,
                    int(added) if added.isdigit() else 0,
                    int(deleted) if deleted.isdigit() else 0,
                    binary=added == "-" and deleted == "-",
                )
            )
    return counts


def _synced(root: Path, targets: Sequence[str], revs: tuple[str, str]) -> set[str]:
    """Return the skill copies devloop sync wrote, before or after the PR, and the manifest.

    Both manifests count, so retiring a skill does not count its deleted copies. Only
    entries inside a skills target count, so a manifest cannot hide other files.
    """
    synced = {MANIFEST}
    for revision in revs:
        try:
            files = json.loads(file_at(root, revision, MANIFEST) or '{"files": []}')["files"]
        except (ValueError, KeyError, TypeError):
            continue
        synced.update(
            f for f in files if isinstance(f, str) and any(f.startswith(f"{t}/") for t in targets)
        )
    return synced


def _block_lines(text: str, start: str, end: str) -> set[int]:
    """Return the 1-based line numbers from each ``start`` line to its ``end`` line."""
    found: set[int] = set()
    opened: int | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if opened is None and line.strip() == start:
            opened = number
        elif opened is not None and line.strip() == end:
            found.update(range(opened, number + 1))
            opened = None
    return found


def _changed_lines(diff: str) -> tuple[list[int], list[int]]:
    """Return (old line numbers deleted, new line numbers added) from a ``-U0`` diff."""
    deleted: list[int] = []
    added: list[int] = []
    old = new = 0
    in_hunk = False
    for line in diff.splitlines():
        header = _HUNK.match(line)
        if header:
            old, new, in_hunk = int(header.group(1)), int(header.group(2)), True
        elif not in_hunk:
            continue
        elif line.startswith("-"):
            deleted.append(old)
            old += 1
        elif line.startswith("+"):
            added.append(new)
            new += 1
    return deleted, added


def _split_block(
    root: Path, item: FileCount, block: ExcludeBlock, revs: tuple[str, str]
) -> list[FileCount]:
    """Split ``item`` into the lines outside its marked block and those inside."""
    diff = _diff(root, "-U0", *revs, "--", f":(top,literal){item.path}")
    deleted, added = _changed_lines(diff)
    old = _block_lines(file_at(root, revs[0], item.path), block.start, block.end)
    new = _block_lines(file_at(root, revs[1], item.path), block.start, block.end)
    in_deleted = sum(1 for n in deleted if n in old)
    in_added = sum(1 for n in added if n in new)
    parts = [
        FileCount(item.path, item.added - in_added, item.deleted - in_deleted),
        FileCount(item.path, in_added, in_deleted, "the marked block, in pr.exclude_blocks"),
    ]
    return [part for part in parts if part.lines or not part.reason]


def is_test(path: str, patterns: Sequence[str]) -> bool:
    """Return whether ``path`` matches one of ``pr.test_paths`` (``*`` crosses ``/``)."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def _reason(path: str, patterns: Sequence[str], synced: set[str]) -> str:
    """Return why ``path`` is not counted, or ``""`` when it is."""
    if path in synced:
        return SYNC_REASON
    for pattern in patterns:
        if fnmatchcase(path, pattern):
            return f"matches pr.exclude {pattern!r}"
    return ""


def measure(root: Path, config: Config, revs: tuple[str, str] | None = None) -> Size | None:
    """Sort a change into counted and excluded lines; None when HEAD is not a merge ref.

    ``revs`` (old, new) measures that range instead of the merge ref, as a local run does.
    """
    if revs is None:
        if not is_merge_ref(root):
            return None
        revs = merge_ref("HEAD")
    synced = _synced(root, config.agents.skills_targets, revs)
    blocks = {b.path: b for b in config.pr.exclude_blocks}
    counted: list[FileCount] = []
    excluded: list[FileCount] = []
    for item in _numstat(root, revs):
        reason = _reason(item.path, config.pr.exclude, synced)
        if reason:  # an excluded file is left out, never halved; a binary's lines named
            seen = _as_text(root, item, revs) if item.binary else item
            excluded.append(FileCount(item.path, seen.added, seen.deleted, reason))
        elif item.binary:  # counted in full, never split: its text may not decode
            counted.append(_as_text(root, item, revs))
        elif item.path in blocks and item.lines:
            for part in _split_block(root, item, blocks[item.path], revs):
                (excluded if part.reason else counted).append(part)
        else:
            counted.append(item)
    tests = config.pr.test_paths
    counted = [replace(item, test=is_test(item.path, tests)) for item in counted]
    return Size(tuple(counted), tuple(excluded))


def _parts(size: Size) -> str:
    """Return the two parts of the weighted figure, as the reader checks them."""
    return f"source and docs {size.full} + tests {size.tests} at half, rounded up"


def report(size: Size, test_paths: Sequence[str] = ()) -> list[str]:
    """Return the counted total and its parts, the largest files, binary and excluded files."""
    halved = f"pr.test_paths: {', '.join(test_paths)}; counted at half"
    lines = [
        f"Counted: {size.total} changed lines (added + deleted) in {len(size.counted)} files: "
        f"source and docs {size.full}, tests {size.tests} "
        f"({halved if test_paths else 'pr.test_paths is empty; nothing counted at half'})."
    ]
    largest = sorted(size.counted, key=lambda i: (-i.lines, i.path))[:TOP_FILES]
    if largest:
        lines.append(f"Largest {len(largest)} files:")
        for i in largest:
            half = "  (tests, half)" if i.test else ""
            lines.append(f"  {i.lines:6d}  (+{i.added} -{i.deleted})  {i.path}{half}")
    binary = sorted((i for i in size.counted if i.binary), key=lambda i: i.path)
    if binary:
        lines.append(f"Binary files, their lines counted as text: {len(binary)}.")
        lines += [f"  {i.lines:6d}  {i.path}" for i in binary]
    lines.append(f"Excluded: {size.excluded_total} lines in {len(size.excluded)} files.")
    lines += [
        f"  {i.lines:6d}  {i.path}: {i.reason}"
        for i in sorted(size.excluded, key=lambda i: (-i.lines, i.path))
    ]
    return lines


def verdict(
    size: Size, labels: set[str] | None, config: Config, source: str = ""
) -> tuple[int, str]:
    """Return (exit code, closing message) for ``size`` and the PR's labels.

    Over the limit, labels that could not be read (None) leave it not judged: exit 3,
    with ``source``, the line that says why.
    """
    limit, label = config.pr.max_lines, config.pr.large_label
    if size.weighted <= limit:
        return 0, f"Within the limit: {size.weighted} of {limit} ({_parts(size)})."
    over = (
        f"This pull request counts {size.weighted} lines ({_parts(size)}; "
        f"{size.total} changed in all), over the {limit}-line limit."
    )
    if labels is None:
        why = source.removeprefix("Labels: ").rstrip(".")
        return 3, (
            f"devloop size: not judged: the labels could not be read ({why}); the size is "
            f"over the limit ({size.weighted} of {limit}), so the check fails. Re-run the job "
            "once the GitHub API can be read (it needs GITHUB_TOKEN with pull-requests: read), "
            "or push or relabel to start a new run."
        )
    if label in labels:
        return 0, f"{over} It has the `{label}` label, so the check passes."
    return 1, (
        f"{over} Split it into PRs of one concern each, about {limit} lines or less, "
        f"stacked on each other's branches. If it cannot be split, add the `{label}` "
        "label and say why in the description."
    )


def _not_judged(error: OSError | ValueError | subprocess.CalledProcessError) -> str:
    """Return the start of the line for a size git could not read, with git's reason."""
    return f"devloop size: not judged: git could not be read ({failure(error)})"


def _start(root: Path, base: str) -> tuple[str | None, str]:
    """Return (the commit the branch left ``base`` at, "") or (None, why it could not be found).

    "Is it fetched?" is asked only when git answers that ``base`` is not a commit here;
    a git that fails or does not answer is named as such (decision 0030).
    """
    if not base or base.startswith("-"):
        return None, f"devloop size: {base!r} is not a revision"
    where = f"devloop size: cannot compare with {base}"
    commit = f"{base}^{{commit}}"
    step = "rev-parse"
    try:
        tip = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", commit)
        step = "merge-base"
        return git(root, "merge-base", tip.strip(), "HEAD").strip(), ""
    except subprocess.CalledProcessError as error:
        if error.returncode == 1 and not (error.stderr or "").strip():  # git's own "no"
            if step == "rev-parse":
                return None, f"{where}; is it fetched?"
            return None, (
                f"{where}: it has no commit in common with HEAD (unrelated histories, "
                "or a shallow clone that stops before they meet)."
            )
        return None, f"{_not_judged(error)}, so the branch from {base} was not measured."
    except (OSError, ValueError) as error:
        return None, f"{_not_judged(error)}, so the branch from {base} was not measured."


def local(root: Path, config: Config, base: str) -> tuple[int, list[str]]:
    """Measure the committed branch from where it left ``base``: 1 over the limit, 2 on error.

    The same exclusions as in CI apply. Labels are not read: over the limit, split the
    change or, if it cannot be split, label its pull request. Exit 2 is "could not run",
    which ``devloop verify`` reports as not judged; a git that fails or does not answer
    is named as such, never taken for a base that is not fetched.
    """
    old, why = _start(root, base)
    if old is None:
        return 2, [why]
    try:
        size = measure(root, config, (old, "HEAD"))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        return 2, [f"{_not_judged(error)}, so the branch from {base} was not measured."]
    if size is None:  # never: an explicit range is always measured
        return 2, [f"devloop size: cannot measure the branch from {base}"]
    code, message = verdict(size, set(), config)
    return code, [*report(size, config.pr.test_paths), message]


def _shallow_at(root: Path, commit: str) -> bool:
    """Return whether the clone is shallow and stops at ``commit``, so its parents are not there."""
    if git(root, "rev-parse", "--is-shallow-repository").strip() != "true":
        return False
    shallow = Path(git(root, "rev-parse", "--git-path", "shallow").strip())
    cut = (shallow if shallow.is_absolute() else root / shallow).read_text(encoding="utf-8")
    return commit in cut.split()


def _not_this_merge(rev: str, commits: Sequence[str], head: str) -> str:
    """Return why ``rev`` (``commits``: it, then its parents) is not ``head``'s merge, or ""."""
    if len(commits) != 3:
        return (
            f"{rev} is not a merge ref, so the pull request was not measured. Check out "
            "GitHub's merge ref for the pull request (actions/checkout does so on pull_request)."
        )
    if commits[2] != head:
        return (
            f"{rev} is a merge, but not this pull request's: its second parent is "
            f"{commits[2]}, the event's pull request head is {head[:64]}, so the pull "
            "request was not measured. Check out GitHub's merge ref for this pull request."
        )
    return ""


def run(
    event: str,
    event_path: str | None,
    root: Path,
    config: Config,
    env: Mapping[str, str],
    base: str | None = None,
    merge: str = "HEAD",
) -> tuple[int, list[str]]:
    """Return (exit code, output lines) for ``event``: 0, 1, or 3 when not judged.

    A ``pull_request`` or ``pull_request_target`` event is measured on the merge
    ``merge`` (HEAD by default), whose second parent must be the event's pull request
    head. Labels are read only for a PR over the limit, the one case where they matter.
    Any doubt about the pull request, its size or its labels leaves it not judged:
    exit 3, never a pass (decision 0030). An event whose readable payload names no pull
    request passes. With ``base``, the committed branch is measured locally instead
    (:func:`local`).
    """
    if base is not None:
        return local(root, config, base)
    if not merge or merge.startswith("-"):
        return 2, [f"devloop size: {merge!r} is not a revision"]
    if event not in PR_EVENTS and event not in NO_PR_EVENTS:
        return 3, [
            f"devloop size: not judged: devloop size measures {' and '.join(PR_EVENTS)}, not "
            f"{event[:40] or 'no event'}: only {', '.join(NO_PR_EVENTS[:-1])} and "
            f"{NO_PR_EVENTS[-1]} are known to carry no pull request."
        ]
    if event not in PR_EVENTS:
        carries = carries_pull_request(event_path)
        if carries is None:
            return 3, [
                "devloop size: not judged: the event payload could not be read, so whether "
                f"this {event[:40] or 'run'} carries a pull request is unknown."
            ]
        if not carries:
            return 0, [f"devloop size: not a pull request ({event or 'no event'}); nothing to do."]
        return 3, [
            f"devloop size: not judged: devloop size measures {' and '.join(PR_EVENTS)}, not "
            f"{event[:40]}, and this event carries a pull request."
        ]
    head = head_sha(event_path)
    if head is None:
        return 3, [
            "devloop size: not judged: the event names no pull request head commit, so the "
            "merge cannot be checked as this pull request's."
        ]
    label = config.pr.large_label
    unknown = (
        f"; the size is unknown, so the check fails. Re-run the job; the `{label}` label "
        "does not help."
    )
    try:
        commits = git(root, "rev-list", "--parents", "-n", "1", "--end-of-options", merge).split()
        cut = len(commits) == 1 and _shallow_at(root, commits[0])
        why = "" if cut else _not_this_merge(merge, commits, head)
        size = None if cut or why else measure(root, config, merge_ref(commits[0]))
    except GitTimeout as error:
        return 3, [
            f"{_not_judged(error)}; the size is unknown, so the check fails. A re-run helps "
            "only if the runner was slow; a file git cannot diff in time cannot be measured. "
            f"The `{label}` label does not help."
        ]
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        return 3, [f"{_not_judged(error)}{unknown}"]
    if cut:
        return 3, [
            "devloop size: not judged: git could not be read (the checkout is shallow and "
            f"stops at {merge}, so its parents are not there; fetch at least 2 commits)"
            f"{unknown}"
        ]
    if size is None:
        return 3, [f"devloop size: not judged: {why}"]
    if size.weighted <= config.pr.max_lines:
        return 0, [*report(size, config.pr.test_paths), verdict(size, set(), config)[1]]
    labels, source = current_labels(event_path, env)
    code, message = verdict(size, labels, config, source)
    shown = [] if labels is None else [source]
    return code, [*report(size, config.pr.test_paths), *shown, message]
