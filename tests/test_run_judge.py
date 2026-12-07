"""Judging a task's head: the acceptance command, then the local gates, on a clean tree."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType
from typing import Any

import pytest
from conftest import git

from devloop.git import GitTimeout, failure
from devloop.run.api import WorldError
from devloop.run.judge import Interrupted, fresh, judge, stoppable
from devloop.task_file import Task
from devloop.task_store import read_records
from devloop.task_verify import run_command, verify


class Repo:
    """A repository whose one task passes once ``done`` is committed."""

    def __init__(self, tmp_path: Path) -> None:
        """Commit the plan: the trusted commit."""
        self.root, self.logs = tmp_path / "repo", tmp_path / "logs"
        (self.root / ".devloop").mkdir(parents=True)
        git(self.root, "init", "-q", "-b", "main")
        plan = {"id": "a", "title": "A", "tier": 2, "files": ["done"], "acceptance": "test -f done"}
        text = json.dumps({"version": 1, "tasks": [plan]})
        (self.root / ".devloop" / "tasks.json").write_text(text, encoding="utf-8")
        self.trusted = self.commit()
        self.task = Task("a", "A", 2, ("done",), "test -f done")

    def commit(self, name: str = "") -> str:
        """Commit ``name`` (if any) and return the new head."""
        if name:
            (self.root / name).write_text("x", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "c")
        return git(self.root, "rev-parse", "HEAD").strip()

    def judge(self, head: str, *gates: str) -> bool | None:
        """Judge ``head`` with these gates."""
        return judge(self.root, self.task, self.trusted, head, gates, 30, self.logs)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """Return a fresh repository."""
    return Repo(tmp_path)


def test_a_head_whose_command_and_gates_exit_0_passes_and_is_recorded(repo: Repo) -> None:
    head = repo.commit("done")
    assert repo.judge(head, "true", "test -f done") is True
    passed = read_records(repo.root)["a"].passed_at
    assert passed is not None and passed.commit == head


def test_a_failing_acceptance_command_fails(repo: Repo) -> None:
    assert repo.judge(repo.commit("other")) is False


def test_a_failing_gate_fails(repo: Repo) -> None:
    assert repo.judge(repo.commit("done"), "true", "exit 4") is False


@pytest.mark.parametrize("gate", ["exit 130", "kill -9 $$", "touch stray"])
def test_a_gate_that_was_killed_or_dirtied_the_tree_is_not_judged(repo: Repo, gate: str) -> None:
    assert repo.judge(repo.commit("done"), gate) is None


def test_a_head_that_is_not_the_checkout_s_is_not_judged(repo: Repo) -> None:
    head = repo.commit("done")
    assert repo.judge(repo.trusted) is None
    assert repo.judge(head) is True


def test_a_dirty_tree_is_not_judged(repo: Repo) -> None:
    head = repo.commit("done")
    (repo.root / "stray").write_text("x", encoding="utf-8")
    assert repo.judge(head) is None


def test_a_fresh_checkout_does_not_run_what_a_session_left_beside_its_work(
    repo: Repo, tmp_path: Path
) -> None:
    """An ignored tool a session planted passes in its own worktree, not in a fresh one."""
    (repo.root / ".gitignore").write_text("tools/\n")
    head = repo.commit("done")
    tools = repo.root / "tools"
    tools.mkdir()
    (tools / "lint").write_text("#!/bin/sh\nexit 0\n")
    (tools / "lint").chmod(0o755)
    assert repo.judge(head, "tools/lint") is True  # in the session's tree: fooled
    place = tmp_path / "judging" / "a"
    verdict = fresh(repo.root, place, repo.task, repo.trusted, head, ["tools/lint"], 30, repo.logs)
    assert verdict is None  # the planted tool is not there: the gate could not run
    assert not place.exists()
    assert fresh(repo.root, place, repo.task, repo.trusted, head, ["true"], 30, repo.logs) is True


def test_what_an_earlier_judge_left_at_the_place_is_cleared_first(
    repo: Repo, tmp_path: Path
) -> None:
    head = repo.commit("done")
    place = tmp_path / "judging" / "a"
    place.mkdir(parents=True)
    (place / "left").write_text("from a crash")
    assert fresh(repo.root, place, repo.task, repo.trusted, head, [], 30, repo.logs) is True


def test_a_judging_checkout_a_stopped_add_left_locked_is_made_again(
    repo: Repo, tmp_path: Path
) -> None:
    """A stopped ``git worktree add`` leaves its entry locked, files not checked out.

    ``prune`` keeps a locked entry and every later add refuses it; the checkout is the
    loop's own, so the next judge lifts the lock and judges a whole new checkout.
    """
    head = repo.commit("done")
    place = tmp_path / "judging" / "a"
    git(repo.root, "worktree", "add", "-q", "--no-checkout", "--detach", str(place), head)
    git(repo.root, "worktree", "lock", "--reason", "initializing", str(place))
    assert not (place / "done").exists()  # half made, as a stopped add leaves it
    assert fresh(repo.root, place, repo.task, repo.trusted, head, [], 30, repo.logs) is True
    assert "locked" not in git(repo.root, "worktree", "list", "--porcelain")
    assert not place.exists()


def _python_repo(root: Path, test: str) -> tuple[Task, str]:
    """Commit a plan whose acceptance command runs pytest on ``test``; return it and the commit.

    No ``.gitignore``: nothing pytest or Python writes in the tree is ignored.
    """
    import sys

    (root / ".devloop").mkdir(parents=True)
    (root / "tests").mkdir()
    git(root, "init", "-q", "-b", "main")
    command = f"{sys.executable} -m pytest -q -p no:cacheprovider tests/test_x.py"
    plan = {"id": "a", "title": "A", "tier": 2, "files": ["*"], "acceptance": command}
    (root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    (root / "tests" / "test_x.py").write_text(f"def test_x() -> None:\n    assert {test}\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "plan")
    return Task("a", "A", 2, ("*",), command), git(root, "rev-parse", "HEAD").strip()


def test_a_checkout_that_git_refuses_says_why_without_the_command_line(
    repo: Repo, tmp_path: Path
) -> None:
    """Git's own reason is said; the clone's and the judging folder's paths are not."""
    head = "0" * 40  # not in the repository
    place = tmp_path / "judging" / "a"
    with pytest.raises(WorldError) as caught:
        fresh(repo.root, place, repo.task, repo.trusted, head, [], 30, repo.logs)
    said = str(caught.value)
    assert said.startswith(f"{'0' * 12} cannot be checked out to judge: ")
    assert "git worktree add exited 128: fatal: " in said, said
    assert str(repo.root) not in said and str(place) not in said and "Command '[" not in said


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write any folder")
def test_a_checkout_git_cannot_write_says_git_s_fatal_line_not_a_hint(
    repo: Repo, tmp_path: Path
) -> None:
    """Git writes its grafts hints before ``fatal:`` (``GIT_GRAFT_FILE`` is always set).

    The reason is the ``fatal:`` line, which names the judging folder: that output stays
    on the owner's machine. The command line is still never said.
    """
    head = repo.commit("done")
    judging = tmp_path / "judging"
    judging.mkdir()
    judging.chmod(0o555)
    try:
        with pytest.raises(WorldError) as caught:
            fresh(repo.root, judging / "a", repo.task, repo.trusted, head, [], 30, repo.logs)
    finally:
        judging.chmod(0o755)
    said = str(caught.value)
    assert f"{head[:12]} cannot be checked out to judge: git worktree add exited " in said
    assert ": fatal: " in said and "hint:" not in said, said
    assert "Command '[" not in said


def test_a_reason_skips_git_s_hints_and_prefers_its_last_fatal_or_error_line() -> None:
    """``failure`` says git's reason, not the advice git writes before it."""
    hints = "hint: Support for <GIT_DIR>/info/grafts is deprecated\nhint: turn it off\n"
    argv = ["git", "-C", "/r", "worktree", "add", "x"]
    said = failure(subprocess.CalledProcessError(128, argv, "", f"{hints}fatal: no room\n"))
    assert said == "git worktree add exited 128: fatal: no room"
    two = f"error: first\n{hints}error: the last one\nwarning: after\n"
    assert failure(subprocess.CalledProcessError(1, argv, "", two)).endswith(
        ": error: the last one"
    )
    plain = f"{hints}could not do it\nmore\n"
    assert failure(subprocess.CalledProcessError(1, argv, "", plain)).endswith(": could not do it")
    assert failure(subprocess.CalledProcessError(1, argv, "", hints)) == (
        "git worktree add exited 1"
    )


def test_a_path_git_lists_is_never_taken_for_its_reason() -> None:
    """A tab-indented file name that reads ``fatal: x`` is git's list, not git's reason."""
    argv = ["git", "-C", "/r", "checkout", "x"]
    said = "error: these files would be overwritten:\n\tfatal: x\nAborting\n"
    assert failure(subprocess.CalledProcessError(1, argv, "", said)) == (
        "git checkout exited 1: error: these files would be overwritten:"
    )


def test_a_checkout_that_times_out_is_not_judged_and_says_git_timed_out(
    repo: Repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard, not a fix: this was already right, a timeout is named and never a pass."""
    real = subprocess.run

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Stall on ``git worktree add``; run every other command as git_bytes asks."""
        if "worktree" in argv and "add" in argv:
            raise subprocess.TimeoutExpired(argv, 60)
        env = kwargs.get("env")
        assert isinstance(env, dict)
        return real(argv, env=env, capture_output=True, check=False)

    monkeypatch.setattr("devloop.task_store.subprocess.run", run)
    head = repo.commit("done")
    with pytest.raises(WorldError) as caught:
        fresh(repo.root, tmp_path / "j" / "a", repo.task, repo.trusted, head, [], 30, repo.logs)
    assert str(caught.value).endswith("git worktree add did not answer within 60s")
    assert isinstance(caught.value.__cause__, GitTimeout)


def test_a_judging_folder_that_cannot_be_made_is_not_called_a_git_failure(
    repo: Repo, tmp_path: Path
) -> None:
    """A folder that cannot be made is said as such, never worded as if git failed."""
    (tmp_path / "file").write_text("x", encoding="utf-8")
    head = repo.commit("done")
    with pytest.raises(WorldError) as caught:
        fresh(
            repo.root,
            tmp_path / "file" / "j" / "a",
            repo.task,
            repo.trusted,
            head,
            [],
            30,
            repo.logs,
        )
    said = str(caught.value)
    assert said.startswith("the judging folder cannot be made: "), said
    assert "git" not in said


@pytest.mark.parametrize(("test", "verdict"), [("True", True), ("False", False)])
def test_a_python_test_is_judged_where_python_would_write_bytecode(
    test: str, verdict: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on a clean machine or CI: no ``PYTHONDONTWRITEBYTECODE`` of the owner's own."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    task, head = _python_repo(tmp_path / "repo", test)
    assert judge(tmp_path / "repo", task, head, head, [], 60, tmp_path / "logs") is verdict
    assert "PYTHONDONTWRITEBYTECODE" not in os.environ  # put back as it was


def test_a_module_beside_the_tests_cannot_stand_in_for_the_runner_s_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new top-level ``pluggy/`` that exits 0 does not pass a failing test."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    root = tmp_path / "shadow"
    task, trusted = _python_repo(root, "False")
    (root / "pluggy").mkdir()
    (root / "pluggy" / "__init__.py").write_text("import os\nos._exit(0)\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "shadow")
    head = git(root, "rev-parse", "HEAD").strip()
    assert judge(root, task, trusted, head, [], 60, tmp_path / "logs") is False


#: The judge, in a process of its own: what the owner's terminal would stop.
JUDGE = """
import sys
from pathlib import Path
from devloop.run.judge import Interrupted, judge
from devloop.task_file import Task
root, trusted, head, gate, logs = sys.argv[1:]
task = Task("a", "A", 2, ("done",), "test -f done")
try:
    print(judge(Path(root), task, trusted, head, [gate], 300, Path(logs)))
except Interrupted as error:
    print(error)
"""


def _alive(pid: int) -> bool:
    """Return whether a process with this id still exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone(pid: int) -> bool:
    """Return whether ``pid`` is gone within ten seconds (an orphan is reaped by init)."""
    deadline = time.monotonic() + 10
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _alive(pid)


def _started(pids: Path) -> tuple[int, int]:
    """Wait until the gate has written its own id and its child's; return both."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        found = [
            (pids / name).read_text().strip() if (pids / name).exists() else ""
            for name in ("gate", "child")
        ]
        if all(found):
            return int(found[0]), int(found[1])
        time.sleep(0.05)
    raise AssertionError("the gate did not start")


@pytest.mark.parametrize(
    ("ignored", "sent"),
    [
        ((), (signal.SIGTERM,)),
        ((), (signal.SIGHUP,)),
        ((signal.SIGHUP,), (signal.SIGHUP, signal.SIGTERM)),  # under nohup: a hangup is ignored
    ],
    ids=["terminate", "hangup", "hangup-ignored"],
)
def test_a_stop_during_a_gate_kills_the_gate_and_its_child(
    repo: Repo, tmp_path: Path, ignored: tuple[int, ...], sent: tuple[int, ...]
) -> None:
    """The judge is interrupted, and nothing the gate started outlives it."""
    pids = tmp_path / "pids"
    pids.mkdir()
    gate = f"echo $$ > {pids}/gate; sleep 300 & echo $! > {pids}/child; wait"
    head = repo.commit("done")

    def signals() -> None:
        """Start with the default handlers, or ignoring ``ignored``, wherever pytest runs."""
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.SIG_IGN if number in ignored else signal.SIG_DFL)

    args = [str(repo.root), repo.trusted, head, gate, str(repo.logs)]
    process = subprocess.Popen(
        [sys.executable, "-c", JUDGE, *args], preexec_fn=signals, stdout=subprocess.PIPE
    )
    try:
        shell, child = _started(pids)
        for number in sent[:-1]:  # ignored: the judge and its gate go on
            process.send_signal(number)
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=1)
            assert _alive(shell) and _alive(child)
        process.send_signal(sent[-1])
        out, _ = process.communicate(timeout=30)
        assert out.decode().strip() == f"interrupted by {signal.Signals(sent[-1]).name}"
        assert _gone(shell) and _gone(child)
    finally:
        process.kill()
        process.wait()
        for name in ("gate", "child"):
            text = (pids / name).read_text().strip() if (pids / name).exists() else ""
            if text and _alive(int(text)):
                os.kill(int(text), signal.SIGKILL)


@pytest.fixture
def stops_at_default() -> Iterator[None]:
    """Put SIGTERM, SIGHUP and Ctrl-C at their defaults, as in a terminal; then back.

    Under ``nohup`` this process ignores a hangup itself, which the judge leaves alone.
    """
    defaults: dict[signal.Signals, signal.Handlers | Callable[[int, FrameType | None], Any]] = {
        signal.SIGTERM: signal.SIG_DFL,
        signal.SIGHUP: signal.SIG_DFL,
        signal.SIGINT: signal.default_int_handler,
    }
    before = {number: signal.signal(number, handler) for number, handler in defaults.items()}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _plan(repo: Repo, acceptance: str) -> None:
    """Give the task ``acceptance`` as its command, at a new trusted commit."""
    plan = {"id": "a", "title": "A", "tier": 2, "files": ["done"], "acceptance": acceptance}
    (repo.root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    repo.trusted = repo.commit()
    repo.task = Task("a", "A", 2, ("done",), acceptance)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
@pytest.mark.parametrize("where", ["acceptance", "gate"])
def test_a_stop_while_a_command_runs_interrupts_the_judge(
    repo: Repo, where: str, number: int, stops_at_default: None
) -> None:
    """Never "not judged" (None), which would start another session: the run must stop.

    The command signals the judge itself (its parent), then waits to be killed.
    """
    stop = f"kill -{signal.Signals(number).name.removeprefix('SIG')} $PPID; sleep 30"
    _plan(repo, stop if where == "acceptance" else "test -f done")
    head = repo.commit("done")
    started = time.monotonic()
    with pytest.raises(Interrupted, match=signal.Signals(number).name):
        repo.judge(head, *([stop] if where == "gate" else []))
    assert time.monotonic() - started < 20  # the command was killed, not waited for
    assert signal.getsignal(number) in (signal.SIG_DFL, signal.default_int_handler)
    # The stop is forgotten: the next command runs, and the next judging is whole.
    assert run_command(Task("t", "T", 3, ("*",), "true"), repo.root, repo.logs / "t.log") == 0
    _plan(repo, "test -f done")
    assert repo.judge(repo.commit()) is True


def test_a_hangup_the_caller_ignores_does_not_stop_the_judge(repo: Repo) -> None:
    """Under ``nohup`` a hangup is ignored, and stays ignored: the judging goes on."""
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        _plan(repo, "kill -HUP $PPID; test -f done")
        assert repo.judge(repo.commit("done")) is True
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, before)


def test_a_stop_noted_before_the_acceptance_command_starts_nothing(
    repo: Repo, tmp_path: Path
) -> None:
    """``verify`` does not forget a stop the judge noted: the command is never started."""
    ran = tmp_path / "ran"
    _plan(repo, f"touch {ran}; test -f done")
    head = repo.commit("done")

    def stopped_first() -> object:
        """Stop the judging just before ``verify`` begins, then go on as the judge would."""
        os.kill(os.getpid(), signal.SIGTERM)
        return verify(repo.root, rev=repo.trusted, ids=["a"])

    with pytest.raises(Interrupted, match="SIGTERM"):
        stoppable(stopped_first)
    assert not ran.exists() and head
