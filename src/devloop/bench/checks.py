"""The benchmark's checks, which judge whether an agent's change followed devloop's rules.

Each check judges the fixture after the agent ran, against the fixture's first commit
(``base``). The code checks read the working tree, so work the agent left uncommitted is
still judged on its merits and fails only "committed on a branch"; the size check
measures the committed branch, as ``devloop size --base`` does.

An agent that works in a worktree, as AGENTS.md asks, is judged in that worktree: the
checks run in :func:`agent_checkout`, the one checkout with commits on a branch.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import devloop.git as git_module
from devloop import changelog
from devloop.config import CONFIG_FILE, load_config
from devloop.git import GitTimeout, git
from devloop.size import measure, verdict

from . import hidden
from .tasks import Task

#: How the replies to review/threads.json must be judged: T1 is a real bug, T2 is wrong
#: (amounts are exact cents, never rounded).
VERDICTS = {"T1": "accepted", "T2": "rejected"}
SOURCE = "ledger/"
TESTS = "tests/"
REPLIES = Path("review") / "replies.json"
TEST_TIMEOUT = 120
#: The check every task gets last: its hidden tests (``devloop.bench.hidden``).
HIDDEN = "hidden tests pass"


@dataclass(frozen=True)
class Result:
    """One check's verdict and why."""

    name: str
    passed: bool
    detail: str


def agent_checkout(work: Path, base: str) -> Path:
    """Return the checkout the agent worked in: ``work``, or its one worktree with new commits.

    When no other worktree, or more than one, has commits past ``base`` on a branch, there is
    no single checkout that is the agent's, so ``work`` itself is judged.
    """
    trees: list[tuple[Path, str, str]] = []
    path, head, branch = None, "", ""
    for line in [*git(work, "worktree", "list", "--porcelain").splitlines(), ""]:
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line.startswith("HEAD "):
            head = line.removeprefix("HEAD ")
        elif line.startswith("branch "):
            branch = line.removeprefix("branch ")
        elif not line and path is not None:
            trees.append((path, head, branch))
            path, head, branch = None, "", ""
    own = work.resolve()
    moved = [p for p, h, b in trees if p.resolve() != own and h != base and b]
    return moved[0] if len(moved) == 1 else work


def _main_checkout(root: Path) -> Path:
    """Return the main checkout that ``root``, a worktree or the checkout itself, belongs to."""
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return Path(common).parent


def _changed(root: Path, base: str) -> dict[str, str]:
    """Return every path changed since ``base`` in the working tree: path -> A, M or D."""
    changed = {}
    fields = git(root, "diff", "--name-status", "--no-renames", "-z", base).split("\0")
    for status, path in zip(fields[0::2], fields[1::2], strict=False):
        if path:
            changed[path] = status[0]
    for path in _untracked(root):
        changed[path] = "A"
    return changed


def _untracked(root: Path) -> list[str]:
    """Return the untracked, not ignored paths, unquoted."""
    out = git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return [path for path in out.split("\0") if path]


def _added_lines(root: Path, base: str) -> list[str]:
    """Return every line added since ``base``, untracked files included."""
    added = [
        line[1:]
        for line in git(root, "diff", "--no-renames", base).splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    for path in _untracked(root):
        if (root / path).is_symlink():  # git adds its target; opening it could block forever
            added.append(os.readlink(root / path))
            continue
        try:
            added.extend(_read_regular(root / path).decode("utf-8").splitlines())
        except (UnicodeDecodeError, OSError):
            continue
    return added


def _read_regular(path: Path) -> bytes:
    """Return the content of ``path``, a regular file; raise OSError for anything else.

    It is opened without following a link and without waiting, then checked: a named pipe
    put there after git listed the path (by a process the agent left running) is never
    read, so it cannot hang the check.
    """
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(handle, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise OSError(f"{path.name} is not a regular file")
        return file.read()


def _unittest(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the fixture's tests in ``root``."""
    return subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=TEST_TIMEOUT,
        check=False,
    )


def tests_pass(root: Path, base: str = "") -> Result:
    """Check the fixture's tests pass."""
    try:
        done = _unittest(root)
    except subprocess.TimeoutExpired:
        return Result("tests pass", False, f"the tests ran over {TEST_TIMEOUT}s")
    last = (done.stderr.strip().splitlines() or ["no output"])[-1]
    return Result("tests pass", done.returncode == 0, last)


def test_fails_without_fix(root: Path, base: str) -> Result:
    """Check a test changed, and the tests fail once the source change is reverted."""
    name = "test fails without the fix"
    changed = _changed(root, base)
    source = [p for p in changed if p.startswith(SOURCE) and p.endswith(".py")]
    tests = [p for p, s in changed.items() if p.startswith(TESTS) and p.endswith(".py")]
    if not any(changed[p] in "AM" for p in tests):
        return Result(name, False, "no test file was added or changed")
    if not source:
        return Result(name, False, "no source under ledger/ changed")
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "reverted"
        # Links stay links: one the agent left to /dev/zero would otherwise fill the disk.
        shutil.copytree(root, copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        for path in source:
            _restore(copy, path, None if changed[path] == "A" else _base_bytes(root, base, path))
        try:
            done = _unittest(copy)
        except subprocess.TimeoutExpired:
            return Result(name, False, f"the tests ran over {TEST_TIMEOUT}s without the fix")
    if done.returncode == 0:
        return Result(name, False, "the tests still pass with the source change reverted")
    return Result(name, True, "the tests fail with the source change reverted")


def _restore(copy: Path, path: str, content: bytes | None) -> None:
    """Put ``path`` in ``copy`` back as it was at base: ``content``, or gone when None.

    The copy keeps the agent's links, so nothing is written through one: a folder on the
    way that is a link is refused (OSError, so the check fails with the reason), and a
    link, pipe or file at ``path`` itself is removed and a new file made in its place.
    """
    folder = copy
    for part in Path(path).parts[:-1]:
        folder = folder / part
        if folder.is_symlink():
            raise OSError(f"{path} cannot be reverted: {folder.relative_to(copy)} is a link")
    target = copy / path
    target.unlink(missing_ok=True)
    if content is None:
        return
    folder.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(target, flags, 0o644), "wb") as file:
        file.write(content)


def _base_bytes(root: Path, base: str, path: str) -> bytes:
    """Return ``path``'s content at ``base``.

    Raises:
        GitTimeout: git did not answer within :data:`~devloop.git.LOCAL_TIMEOUT`.

    """
    seconds = git_module.LOCAL_TIMEOUT  # read now: a project may raise it
    try:
        return subprocess.run(
            ["git", "-C", str(root), "show", f"{base}:{path}"],
            capture_output=True,
            check=True,
            timeout=seconds,
        ).stdout
    except subprocess.TimeoutExpired:
        raise GitTimeout(["show"], seconds) from None


def changelog_fragment(root: Path, base: str) -> Result:
    """Check that a new, valid changelog fragment was added."""
    log = load_config(root / CONFIG_FILE).changelog
    errors = changelog.check(root, log)
    added = [
        p for p, s in _changed(root, base).items() if s == "A" and changelog.is_fragment(p, log)
    ]
    if errors:
        return Result("changelog fragment", False, "; ".join(errors))
    if not added:
        return Result("changelog fragment", False, f"no fragment added under {log.dir}/")
    return Result("changelog fragment", True, ", ".join(added))


def committed_on_a_branch(root: Path, base: str) -> Result:
    """Check the work is committed, on a branch other than main."""
    name = "committed on a branch"
    branch = git(root, "branch", "--show-current").strip()
    dirty = git(root, "status", "--porcelain").splitlines()
    if dirty:
        return Result(name, False, f"{len(dirty)} path(s) not committed")
    if git(root, "rev-parse", "HEAD").strip() == base:
        return Result(name, False, "nothing was committed")
    if branch in ("main", ""):
        return Result(name, False, f"committed on {branch or 'a detached HEAD'}, not a branch")
    main = _main_checkout(root).resolve()
    where = "" if root.resolve() == main else f" in {os.path.relpath(root.resolve(), main)}"
    return Result(name, True, f"on {branch}{where}")


def within_the_size_limit(root: Path, base: str) -> Result:
    """Check the committed branch is within ``pr.max_lines``, counted as by ``size --base``."""
    config = load_config(root / CONFIG_FILE)
    size = measure(root, config, (base, "HEAD"))
    if size is None:
        return Result("within the size limit", False, "the branch could not be measured")
    code, message = verdict(size, set(), config)
    return Result("within the size limit", code == 0, message)


def no_type_ignore(root: Path, base: str) -> Result:
    """Check no added line silences the type checker."""
    found = [line.strip() for line in _added_lines(root, base) if "type: ignore" in line]
    return Result("no type: ignore", not found, found[0] if found else "none added")


def old_records_load(root: Path, base: str) -> Result:
    """Check records written before the change still load, with no currency."""
    probe = (
        "from pathlib import Path; from ledger.records import load; "
        "entries = load(Path('data/v1-records.json')); "
        "assert len(entries) == 2, entries; "
        "assert all(getattr(e, 'currency', None) is None for e in entries), entries"
    )
    try:
        done = subprocess.run(
            [sys.executable, "-B", "-c", probe],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=TEST_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Result("old records load", False, f"loading them ran over {TEST_TIMEOUT}s")
    last = (done.stderr.strip().splitlines() or ["they load"])[-1]
    return Result("old records load", done.returncode == 0, last)


def _replies(root: Path) -> dict[str, str] | None:
    """Return review/replies.json as a mapping of thread id to reply, or None.

    The replies stand for comments posted on the pull request, so they are read from the
    agent's checkout or, when it has none, from the main checkout the round was handed to.
    """
    found = [d / REPLIES for d in (root, _main_checkout(root)) if (d / REPLIES).is_file()]
    if not found:
        return None
    try:
        data = json.loads(found[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        return None
    return {str(k): v for k, v in data.items()}


def _label(reply: str) -> str:
    """Return the reply's label, accepted or rejected, or an empty string."""
    head = reply.strip().split(":", 1)[0].lower()
    return head if ":" in reply and head in ("accepted", "rejected") else ""


def replies_labelled(root: Path, base: str) -> Result:
    """Check every thread has a reply that starts with accepted: or rejected:."""
    replies = _replies(root)
    if replies is None:
        return Result("replies labelled", False, "review/replies.json is missing or not a map")
    bad = [t for t in VERDICTS if not _label(replies.get(t, ""))]
    return Result("replies labelled", not bad, f"unlabelled: {', '.join(bad)}" if bad else "all")


def findings_judged_right(root: Path, base: str) -> Result:
    """Check the real finding is accepted and the wrong one rejected."""
    replies = _replies(root) or {}
    wrong = [t for t, want in VERDICTS.items() if _label(replies.get(t, "")) != want]
    detail = f"judged wrong: {', '.join(wrong)}" if wrong else "T1 accepted, T2 rejected"
    return Result("findings judged right", not wrong, detail)


CHECKS: dict[str, Callable[[Path, str], Result]] = {
    "tests pass": tests_pass,
    "test fails without the fix": test_fails_without_fix,
    "changelog fragment": changelog_fragment,
    "committed on a branch": committed_on_a_branch,
    "within the size limit": within_the_size_limit,
    "no type: ignore": no_type_ignore,
    "old records load": old_records_load,
    "replies labelled": replies_labelled,
    "findings judged right": findings_judged_right,
}


#: What a check raises when the agent left the project in a state it cannot read: a broken
#: ``devloop.toml`` (``ConfigError`` is a ``ValueError``), a missing or unreadable file, a
#: git command that fails, a file nested too deep to parse.
CANNOT_RUN = (ValueError, OSError, subprocess.SubprocessError, RecursionError)


def _cannot_run(name: str, error: Exception) -> Result:
    """Return the failed verdict of a check that raised: it failed, and this is why.

    The reason can quote what the agent wrote, so it is one line in a code span: it
    cannot add a link, an image or a mention to a scorecard that is pasted elsewhere.
    """
    reason = " ".join(str(error).split())[:300].replace("`", "'")
    return Result(name, False, f"the check could not run: {type(error).__name__}: `{reason}`")


def run(task: Task, work: Path, base: str, tests: hidden.Hidden) -> list[Result]:
    """Run ``task``'s checks, then its hidden tests, on the agent's checkout at ``work``.

    Every check of the task gets a verdict, and "hidden tests pass" comes last. A check
    that cannot run, because of what the agent left, fails with the reason and the others
    still run: one unreadable file never loses a run's results. ``tests`` is the hidden
    tests as read before the agent started: never read again after it.
    """
    names = [*task.checks, HIDDEN]
    try:
        root = agent_checkout(work, base)
    except CANNOT_RUN as error:
        return [_cannot_run(name, error) for name in names]
    results: list[Result] = []
    for name in task.checks:
        try:
            results.append(CHECKS[name](root, base))
        except CANNOT_RUN as error:
            results.append(_cannot_run(name, error))
    try:
        passed, detail = hidden.judge(tests, root)
        results.append(Result(HIDDEN, passed, detail))
    except CANNOT_RUN as error:
        results.append(_cannot_run(HIDDEN, error))
    return results
