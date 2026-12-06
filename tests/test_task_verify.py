"""Tests for ``devloop tasks verify``: what it runs, what it records, and what it never does.

The property test runs random sequences of verifies, commits, edits and faults in a real
repository. Each acceptance command is a script outside the repository that appends its
task, ``HEAD`` and exit code to a ledger, so the test knows every run that really
happened: a record may change only as :func:`devloop.task_records.move` of one of them.
"""

from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import git

from devloop import task_records as tr
from devloop import task_store as store
from devloop import task_verify as tv
from devloop.cli import main
from devloop.task_file import Task
from devloop.task_records import PassedAt, Record, Regressed

IDS = ("a", "b", "c")
COMMIT = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q"]


class World:
    """A repository with three tasks whose acceptance commands write a ledger."""

    def __init__(self, tmp_path: Path) -> None:
        """Create the repository and commit the plan; every command exits 1 at first."""
        self.root, self.ledger = tmp_path / "repo", tmp_path / "ledger"
        self.ledger.mkdir()
        (self.root / ".devloop").mkdir(parents=True)
        git(self.root, "init", "-q", "-b", "main")
        for task_id in IDS:
            self.exit(task_id, 1)
            (self.ledger / f"{task_id}.sh").write_text(
                f'echo "{task_id} $(git rev-parse HEAD) $(cat {self.ledger}/{task_id}.exit)"'
                f" >> {self.ledger}/runs\n"
                f"test -f {self.ledger}/{task_id}.do && sh {self.ledger}/{task_id}.do\n"
                f"exit $(cat {self.ledger}/{task_id}.exit)\n"
            )
        self.plan({})
        self.first = self.head()

    def plan(self, changes: dict[str, dict[str, object]]) -> None:
        """Commit the task file, with ``changes`` to a task's fields."""
        tasks = [
            {
                "id": task_id,
                "title": "A task",
                "tier": 2,
                "files": ["src/*"],
                "acceptance": f"sh {self.ledger}/{task_id}.sh",
                **changes.get(task_id, {}),
            }
            for task_id in IDS
        ]
        text = json.dumps({"version": 1, "tasks": tasks})
        (self.root / ".devloop" / "tasks.json").write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "plan")

    def exit(self, task_id: str, code: int) -> None:
        """Make ``task_id``'s command exit ``code`` from now on."""
        (self.ledger / f"{task_id}.exit").write_text(str(code))

    def exits(self) -> dict[str, int]:
        """Return the exit code each task's command has now."""
        return {i: int((self.ledger / f"{i}.exit").read_text()) for i in IDS}

    def also(self, task_id: str, shell: str) -> None:
        """Make ``task_id``'s command run ``shell`` too, until :meth:`tidy`."""
        (self.ledger / f"{task_id}.do").write_text(shell)

    def tidy(self) -> None:
        """Remove what a step left: extra shell, stray files, and a detached ``HEAD``."""
        for extra in self.ledger.glob("*.do"):
            extra.unlink()
        (self.root / "stray.txt").unlink(missing_ok=True)
        git(self.root, "checkout", "-q", "main")

    def head(self) -> str:
        """Return ``HEAD``'s full id."""
        return git(self.root, "rev-parse", "HEAD").strip()

    def runs(self) -> list[tuple[str, str, int]]:
        """Return every run that really happened: task, ``HEAD`` then, exit code."""
        ledger = self.ledger / "runs"
        lines = ledger.read_text().splitlines() if ledger.exists() else []
        return [(i, head, int(code)) for i, head, code in (line.split() for line in lines)]

    def records_bytes(self) -> bytes | None:
        """Return the records file's bytes, or None when there is none."""
        path = self.root / ".git" / store.RECORDS
        return path.read_bytes() if path.exists() else None

    def is_ancestor(self, commit: str) -> bool:
        """Return whether ``commit`` is in ``HEAD``'s history."""
        done = subprocess.run(
            ["git", "-C", str(self.root), "merge-base", "--is-ancestor", commit, "HEAD"],
            check=False,
        )
        return done.returncode == 0


def checked_verify(
    world: World, monkeypatch: pytest.MonkeyPatch, fault: str = "", flagged: str = ""
) -> tv.Report:
    """Verify every task under ``fault`` and assert the invariants on what is left."""
    head, tasks = world.head(), store.tasks_at(world.root, world.head())
    before, before_bytes = store.read_records(world.root), world.records_bytes()
    ran_before = len(world.runs())
    plan = (world.root / ".devloop" / "tasks.json").read_bytes()
    calls = 0

    def interrupted(task: Task, root: Path, log: Path) -> tv.Ran:
        """Run the first command for real, then be interrupted."""
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return tv.run_command(task, root, log)

    def no_space(*args: object) -> None:
        raise OSError(28, "No space left on device")

    records = world.root / ".git" / store.RECORDS
    meddled = {"corrupt": b"{", "forge": b"?"}.get(fault, b"")

    def meddling(task: Task, root: Path, log: Path) -> tv.Ran:
        """Run the command, which also corrupts the records or forges another task's."""
        nonlocal meddled
        if fault == "forge":
            other = next(i for i in IDS if i != task.id)
            forged = Record("passed", None, PassedAt(head, "v1:forged"))
            meddled = store.dump_records({**before, other: forged}).encode()
        records.parent.mkdir(exist_ok=True)
        records.write_bytes(meddled)
        return tv.run_command(task, root, log)

    with monkeypatch.context() as patch:
        if fault in ("replace", "fsync"):
            patch.setattr(os, fault, no_space)
        runner = {"interrupt": interrupted, "corrupt": meddling, "forge": meddling}
        report = tv.verify(world.root, rev="HEAD", run=runner.get(fault, tv.run_command))
    if meddled:  # nothing was judged, and verify wrote nothing over what the command left
        assert world.records_bytes() == meddled
        assert report.count("not judged") == len(IDS) and report.exit_code == 3
        cause = "cannot be read" if fault == "corrupt" else "changed while it ran, and were kept"
        assert cause in report.outcomes[0].cause, report.outcomes[0]
        assert all("not run: " in outcome.cause for outcome in report.outcomes[1:])
        records.unlink()
        if before_bytes is not None:
            records.write_bytes(before_bytes)

    after, new_runs = store.read_records(world.root), world.runs()[ran_before:]  # still valid
    outcomes = {outcome.id: outcome for outcome in report.outcomes}
    assert sorted(outcomes) == sorted(IDS) and len(report.outcomes) == len(IDS)
    assert sum(report.count(verdict) for verdict in tv.VERDICTS) == len(IDS)
    assert (world.root / ".devloop" / "tasks.json").read_bytes() == plan
    assert not list((world.root / ".git" / "devloop").glob("*.tmp"))
    for task in tasks:
        was, now = before.get(task.id, Record()), after.get(task.id, Record())
        outcome = outcomes[task.id]
        if now == was:
            # Nothing written: so nothing but a pass already recorded here may be reported.
            assert outcome.verdict != "regressed"
            if outcome.verdict == "passed":
                assert was.passed_at == PassedAt(head, tr.definition_hash(task))
            continue
        # Something written: only as the move of a run that really happened, cleanly.
        assert fault not in ("dirty", "replace", "fsync") and task.id != flagged, (fault, outcome)
        code = next(code for i, at, code in new_runs if i == task.id and at == head)
        assert 0 <= code <= 125
        event = tr.Passed(head) if code == 0 else tr.Failed(head, code)
        assert now == tr.move(task, was, event)
        assert outcome.verdict == ("passed" if code == 0 else "regressed")
        assert code == 0 or (was.passed_at and world.is_ancestor(was.passed_at.commit))
    if after == before:
        assert world.records_bytes() == before_bytes
    failed = report.count("failed") + report.count("regressed")
    assert report.exit_code == (1 if failed else 0 if report.count("passed") == len(IDS) else 3)
    if not fault:  # liveness: a clean, unfaulted run is recorded
        for task_id, code in world.exits().items():
            now = after.get(task_id, Record())
            if code == 0:
                assert outcomes[task_id].verdict == "passed" and now.regressed is None
                assert now.passed_at is not None and now.passed_at.commit == head
            elif code > 125:
                assert outcomes[task_id].verdict == "not judged"
            else:
                assert outcomes[task_id].verdict in ("failed", "regressed")
        assert git(world.root, "status", "--porcelain", "-uall") == ""
    return report


@pytest.mark.parametrize("seed", range(10))
def test_after_any_sequence_no_state_was_invented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    rng, world = random.Random(seed), World(tmp_path)
    steps = ["verify", "verify", "exit", "exit", "commit", "edit", "dirty", "dirties", "commits"]
    steps += ["old", "replace", "fsync", "interrupt", "corrupt", "forge"]
    for _ in range(10):
        step, task_id = rng.choice(steps), rng.choice(IDS)
        if step == "exit":
            world.exit(task_id, rng.choice([0, 0, 0, 1, 2, 127, 130]))
        elif step == "commit":
            git(world.root, "commit", "-q", "--allow-empty", "-m", "work")
        elif step == "edit":
            world.plan({task_id: {"title": f"Edited {rng.random()}"}})
        elif step == "verify":
            checked_verify(world, monkeypatch)
        elif step == "dirty":
            (world.root / "stray.txt").write_text("x")
            ran = len(world.runs())
            report = checked_verify(world, monkeypatch, "dirty")
            assert report.count("not judged") == len(IDS) and len(world.runs()) == ran
        elif step == "dirties":
            world.also(task_id, "touch stray.txt")
            checked_verify(world, monkeypatch, "command", task_id)
        elif step == "commits":
            world.also(task_id, f"git {' '.join(COMMIT)} --allow-empty -m moved")
            checked_verify(world, monkeypatch, "command", task_id)
        elif step == "old":
            git(world.root, "checkout", "-q", "--detach", world.first)
            checked_verify(world, monkeypatch, "old")
        else:
            checked_verify(world, monkeypatch, step)
        world.tidy()
    for task_id in IDS:  # and at the end, a clean verify of passing commands passes them all
        world.exit(task_id, 0)
    assert checked_verify(world, monkeypatch).exit_code == 0
    file = store.load(world.root, "HEAD")
    assert [file.standing(task_id) for task_id in IDS] == ["passed"] * 3


@pytest.fixture
def world(tmp_path: Path) -> World:
    """Return a fresh repository with its three failing tasks."""
    return World(tmp_path)


def causes(report: tv.Report) -> dict[str, str]:
    """Return each task's verdict and cause, as one text."""
    return {outcome.id: f"{outcome.verdict}: {outcome.cause}" for outcome in report.outcomes}


def test_a_regression_runs_first_and_is_told_from_unfinished_work(world: World) -> None:
    world.exit("c", 0)
    assert causes(tv.verify(world.root, rev="HEAD", ids=["c"])) == {"c": "passed: "}
    passed_at = store.read_records(world.root)["c"].passed_at
    git(world.root, "commit", "-q", "--allow-empty", "-m", "work")
    world.exit("c", 3)
    report = tv.verify(world.root, rev="HEAD")
    assert [outcome.id for outcome in report.outcomes] == ["c", "a", "b"]
    unfinished = "failed: exit 1"
    assert causes(report) == {"c": "regressed: exit 3", "a": unfinished, "b": unfinished}
    assert (
        report.lines()[-1] == "3 task(s): 0 passed, 2 failed, 1 regressed, 0 not judged, 0 not run"
    )
    assert report.exit_code == 1
    record = Record("in_progress", None, passed_at, Regressed(world.head(), 3))
    assert store.read_records(world.root) == {"c": record}
    with pytest.raises(tr.UnknownTask):
        tv.verify(world.root, rev="HEAD", ids=["C"])


def test_hidden_changes_and_a_failed_git_read_are_not_judged(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.exit("a", 0)
    (world.root / "kept.txt").write_text("x")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "a file")
    git(world.root, "update-index", "--assume-unchanged", "kept.txt")
    (world.root / "kept.txt").write_text("changed, and hidden from git status")
    report = tv.verify(world.root, rev="HEAD")
    assert "kept.txt (hidden)" in causes(report)["a"] and report.exit_code == 3
    git(world.root, "update-index", "--no-assume-unchanged", "kept.txt")
    git(world.root, "checkout", "-q", "--", "kept.txt")

    def broken(root: Path) -> tuple[str, list[str]]:
        raise subprocess.CalledProcessError(128, "git", stderr="fatal: index.lock exists")

    monkeypatch.setattr(tv, "tree_state", broken)
    report = tv.verify(world.root, rev="HEAD")
    assert "index.lock" in causes(report)["a"] and report.count("not judged") == 3
    assert store.read_records(world.root) == {} and world.runs() == []


def test_a_branch_is_not_judged_by_a_command_it_changed(world: World) -> None:
    world.plan({"a": {"acceptance": "true"}})
    report = tv.verify(world.root, rev=world.first)
    assert "differs from the one at" in causes(report)["a"]
    assert causes(report)["b"] == "failed: exit 1" and store.read_records(world.root) == {}
    assert [run[0] for run in world.runs()] == ["b", "c"]  # the trusted text ran, not `true`


def test_a_fail_where_the_pass_never_happened_is_not_a_regression(world: World) -> None:
    git(world.root, "commit", "-q", "--allow-empty", "-m", "work")
    world.exit("a", 0)
    tv.verify(world.root, rev="HEAD", ids=["a"])
    before = world.records_bytes()
    git(world.root, "checkout", "-q", "--detach", world.first)
    world.exit("a", 1)
    report = tv.verify(world.root, rev="HEAD", ids=["a"])
    assert "is not in this history" in causes(report)["a"] and report.exit_code == 3
    assert world.records_bytes() == before


def test_a_blocked_task_is_not_run_and_a_record_changed_meanwhile_is_kept(world: World) -> None:
    store.update_record(world.root, "a", Record(), Record("blocked"))
    world.exit("b", 0)

    def meanwhile(task: Task, root: Path, log: Path) -> tv.Ran:
        """Block the task from elsewhere while its command runs."""
        store.update_record(root, task.id, Record(), Record("blocked"))
        return tv.run_command(task, root, log)

    report = tv.verify(world.root, rev="HEAD", ids=["a", "b"], run=meanwhile)
    assert causes(report) == {
        "a": "not run: blocked",
        "b": "not judged: its record changed while the command ran",
    }
    assert store.read_records(world.root)["b"] == Record("blocked") and report.exit_code == 3


def test_the_command_runs_without_git_variables_and_its_group_dies_at_the_timeout(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = world.ledger / "pid"
    world.plan(
        {
            "a": {"acceptance": f"sleep 60 & echo $! > {pid}; wait", "timeout": 1},
            "b": {"acceptance": 'test -z "$GIT_PROBE" && test "$KEPT" = yes && ! read line'},
            "c": {"acceptance": "/nonexistent/tool"},
        }
    )
    monkeypatch.setenv("GIT_PROBE", "1")
    monkeypatch.setenv("KEPT", "yes")
    reader, writer = os.pipe()
    os.write(writer, b"a line the command must not be able to read\n")
    mine = os.dup(0)
    os.dup2(reader, 0)
    started = time.monotonic()
    try:
        report = tv.verify(world.root, rev="HEAD")
        assert time.monotonic() - started < 30  # not held until `sleep 60` ends by itself
    finally:
        os.dup2(mine, 0)
        for descriptor in (reader, writer, mine):
            os.close(descriptor)
    assert causes(report) == {
        "a": "not judged: timed out after 1 s",
        "b": "passed: ",
        "c": "not judged: exit 127: the command could not run or was killed",
    }
    assert "nonexistent" in (world.root / ".git" / tv.LOGS / "c.log").read_text()
    assert_gone(pid.read_text().strip())


def assert_gone(pid: str) -> None:
    """Fail unless the process ``pid`` is dead (or a zombie its parent has yet to reap)."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:  # the kill was sent; the kernel reaps in its own time
        gone = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, check=False)
        if gone.returncode or gone.stdout.strip().startswith(b"Z"):
            return
    pytest.fail("the command's child outlived the command")


def test_a_copier_that_cannot_start_leaves_nothing_open_or_running(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = world.ledger / "pid"

    def refuse(thread: threading.Thread) -> None:
        while not pid.exists():
            time.sleep(0.01)
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    task = Task("a", "A task", 2, ("src/*",), f"sleep 60 & echo $! > {pid}.new; mv {pid}.new {pid}")
    opened = sorted(os.listdir("/dev/fd"))
    ran = tv.run_command(task, world.root, world.ledger / "copier.log")
    assert ran == "its output could not be copied: can't start new thread"
    assert sorted(os.listdir("/dev/fd")) == opened
    assert_gone(pid.read_text().strip())


def test_a_termination_signal_kills_the_command_and_nothing_more_is_judged(world: World) -> None:
    pid = world.ledger / "pid"
    # The shell does not wait for its child: only the group's kill can stop it in time.
    world.plan({"a": {"acceptance": f"sleep 300 & echo $! > {pid}; kill -TERM $PPID; sleep 1"}})
    world.exit("b", 0)
    report = tv.verify(world.root, rev="HEAD")
    assert causes(report) == {
        "a": "not judged: interrupted",
        "b": "not judged: not run: interrupted",
        "c": "not judged: not run: interrupted",
    }
    assert store.read_records(world.root) == {} and report.exit_code == 3
    assert_gone(pid.read_text().strip())


def test_a_stop_that_lands_while_the_command_starts_still_kills_its_group(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SIGTERM as the command starts, before the wait: the command's group is still killed.

    Under load the signal can land inside ``Popen``; a handler that raised there
    skipped the kill, and the command and its child kept running.
    """
    pid = world.ledger / "pid"
    world.plan(
        {"a": {"acceptance": f"sleep 300 & echo $! > {pid}.new; mv {pid}.new {pid}; sleep 1"}}
    )
    world.exit("b", 0)
    real = tv._start

    def starting(task: Task, root: Path, output: int) -> subprocess.Popen[bytes]:
        child = real(task, root, output)
        while not pid.exists():
            time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)  # lands before the start has returned
        return child

    monkeypatch.setattr(tv, "_start", starting)
    report = tv.verify(world.root, rev="HEAD")
    assert causes(report)["a"] == "not judged: interrupted"
    assert_gone(pid.read_text().strip())


def _counting_starts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Count the commands started: return the list each start's task id is added to."""
    started: list[str] = []
    real = tv._start

    def start(task: Task, root: Path, output: int) -> subprocess.Popen[bytes]:
        started.append(task.id)
        return real(task, root, output)

    monkeypatch.setattr(tv, "_start", start)
    return started


def test_a_stop_noted_just_before_a_command_starts_starts_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that lands while a task's records are read, before its command: no start."""
    world.exit("a", 0)
    started = _counting_starts(monkeypatch)
    real, reads = store.read_records, [0]

    def read(root: Path) -> dict[str, Record]:
        reads[0] += 1
        if reads[0] == 2:  # the first read inside the run, before task a's command
            os.kill(os.getpid(), signal.SIGTERM)
        return real(root)

    monkeypatch.setattr(tv, "read_records", read)
    report = tv.verify(world.root, rev="HEAD")
    assert started == []
    assert causes(report)["a"] == "not judged: interrupted"
    assert causes(report)["b"] == "not judged: not run: interrupted"


def test_a_stop_between_tasks_runs_nothing_more(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop noted after a task's command ended: that task is judged, the rest not run."""
    world.exit("a", 0)
    started = _counting_starts(monkeypatch)

    def then_stop(task: Task, root: Path, log: Path) -> tv.Ran:
        ran = tv.run_command(task, root, log)
        os.kill(os.getpid(), signal.SIGTERM)
        return ran

    report = tv.verify(world.root, rev="HEAD", run=then_stop)
    assert started == ["a"]
    assert causes(report) == {
        "a": "passed: ",
        "b": "not judged: not run: interrupted",
        "c": "not judged: not run: interrupted",
    }


@pytest.mark.parametrize(("number", "name"), [(signal.SIGHUP, "HUP"), (signal.SIGINT, "INT")])
def test_a_signal_the_caller_ignores_stays_ignored(world: World, number: int, name: str) -> None:
    """Under nohup, or a background job's ignored Ctrl-C, the signal does not stop the run."""
    world.plan({"a": {"acceptance": f"kill -{name} $PPID; sleep 1"}})  # $PPID: this process
    before = signal.signal(number, signal.SIG_IGN)
    try:
        report = tv.verify(world.root, rev="HEAD", ids=["a"])
    finally:
        signal.signal(number, before)
    assert causes(report) == {"a": "passed: "}


class _CallerStop(Exception):
    """What a caller's own SIGTERM handler raises (as ``devloop run``'s judge does)."""


def test_a_caller_s_own_handler_gets_its_stop_and_the_command_is_still_killed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller's SIGTERM handler is left in place, and the command is still killed.

    Its exception comes out of verify, and the command's group is killed and reaped on the
    way out.
    """
    pid, go = world.ledger / "pid", world.ledger / "go"
    command = (
        f"sleep 300 & echo $! > {pid}.new; mv {pid}.new {pid}; "
        f"while [ ! -e {go} ]; do sleep 0.01; done; kill -TERM $PPID; sleep 1"
    )
    world.plan({"a": {"acceptance": command}})
    real = tv._wait

    def waiting(child: subprocess.Popen[bytes], timeout: float) -> int:
        go.touch()  # the command sends its SIGTERM only once the wait has begun
        return real(child, timeout)

    def stop(number: int, frame: object) -> None:
        raise _CallerStop

    monkeypatch.setattr(tv, "_wait", waiting)
    before = signal.signal(signal.SIGTERM, stop)
    try:
        with pytest.raises(_CallerStop):
            tv.verify(world.root, rev="HEAD")
    finally:
        signal.signal(signal.SIGTERM, before)
    assert_gone(pid.read_text().strip())


@pytest.mark.parametrize("code", [0, 1])
def test_a_command_that_ends_just_after_a_stop_is_not_judged(world: World, code: int) -> None:
    """A stop noted while the command was ending is never saved as a pass or a failure."""
    world.plan({"a": {"acceptance": f"kill -TERM $PPID; exit {code}"}})
    report = tv.verify(world.root, rev="HEAD", ids=["a"])
    assert causes(report) == {"a": "not judged: interrupted"} and report.exit_code == 3
    assert store.read_records(world.root) == {}


def test_a_stop_during_the_setup_starts_nothing_and_leaves_nothing_open(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that lands while the log and the pipe are set up: no start, no open file."""
    started = _counting_starts(monkeypatch)
    real = os.pipe

    def pipe() -> tuple[int, int]:
        os.kill(os.getpid(), signal.SIGTERM)  # lands after run_command's first check
        return real()

    task = Task("a", "A task", 2, ("src/*",), "exit 0")
    opened = sorted(os.listdir("/dev/fd"))
    with tv._noting():
        monkeypatch.setattr(os, "pipe", pipe)
        with pytest.raises(KeyboardInterrupt):
            tv.run_command(task, world.root, world.ledger / "setup.log")
        monkeypatch.setattr(os, "pipe", real)
    assert started == [] and sorted(os.listdir("/dev/fd")) == opened


def test_a_caller_s_stop_inside_the_start_is_handed_back_after_the_kill(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller's raising handler, with the signal inside the start: the group is killed.

    Then the caller's own exception comes out of verify.
    """
    pid = world.ledger / "pid"
    world.plan(
        {"a": {"acceptance": f"sleep 300 & echo $! > {pid}.new; mv {pid}.new {pid}; sleep 1"}}
    )
    real = tv._start

    def starting(task: Task, root: Path, output: int) -> subprocess.Popen[bytes]:
        child = real(task, root, output)
        while not pid.exists():
            time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)  # lands before the start has returned
        return child

    def stop(number: int, frame: object) -> None:
        raise _CallerStop

    monkeypatch.setattr(tv, "_start", starting)
    before = signal.signal(signal.SIGTERM, stop)
    try:
        with pytest.raises(_CallerStop):
            tv.verify(world.root, rev="HEAD")
    finally:
        signal.signal(signal.SIGTERM, before)
    assert_gone(pid.read_text().strip())


def test_ctrl_c_at_sig_dfl_is_a_default_and_the_run_reports_the_stop(world: World) -> None:
    """SIGINT at SIG_DFL is a default: the run reports the stop and the caller lives.

    The command's group is killed and the result is interrupted; no Ctrl-C is sent back
    to the caller, which SIG_DFL would end.
    """
    pid = world.ledger / "pid"
    command = f"sleep 300 & echo $! > {pid}.new; mv {pid}.new {pid}; kill -INT $PPID; sleep 1"
    world.plan({"a": {"acceptance": command}})
    caller = (
        "import json, signal, sys\n"
        "from pathlib import Path\n"
        "from devloop import task_verify as tv\n"
        "signal.signal(signal.SIGINT, signal.SIG_DFL)\n"
        "report = tv.verify(Path(sys.argv[1]), rev='HEAD', ids=['a'])\n"
        "print(json.dumps({o.id: f'{o.verdict}: {o.cause}' for o in report.outcomes}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", caller, str(world.root)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, (done.returncode, done.stderr)
    assert json.loads(done.stdout) == {"a": "not judged: interrupted"}
    assert_gone(pid.read_text().strip())


def test_ctrl_c_at_python_s_own_handler_is_reported_not_raised(world: World) -> None:
    """With Python's default Ctrl-C handler, the stop is the run's: no KeyboardInterrupt."""
    world.plan({"a": {"acceptance": "kill -INT $PPID; sleep 1"}})
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        report = tv.verify(world.root, rev="HEAD", ids=["a"])
    except KeyboardInterrupt:
        pytest.fail("the stop was sent back to the caller instead of reported")
    finally:
        signal.signal(signal.SIGINT, before)
    assert causes(report) == {"a": "not judged: interrupted"}


def test_a_caller_s_own_ctrl_c_function_gets_its_stop_back_once(world: World) -> None:
    """A Ctrl-C function the caller set is its own handler: the stop is handed back once."""
    world.plan({"a": {"acceptance": "kill -INT $PPID; sleep 1"}})
    calls: list[int] = []
    before = signal.signal(signal.SIGINT, lambda number, frame: calls.append(number))
    try:
        report = tv.verify(world.root, rev="HEAD", ids=["a"])
    finally:
        signal.signal(signal.SIGINT, before)
    assert causes(report) == {"a": "not judged: interrupted"}
    assert calls == [signal.SIGINT]


def test_a_caller_s_own_handler_gets_the_stop_exactly_once(world: World) -> None:
    """The stop handed back to a caller's handler reaches it once, never twice."""
    world.plan({"a": {"acceptance": "kill -TERM $PPID; sleep 1"}})
    calls: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, frame: calls.append(number))
    try:
        report = tv.verify(world.root, rev="HEAD", ids=["a"])
    finally:
        signal.signal(signal.SIGTERM, before)
    assert causes(report) == {"a": "not judged: interrupted"}
    assert calls == [signal.SIGTERM]


def test_the_command_line(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments = ["tasks", "verify", "--root", str(world.root)]
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert main([*arguments, "--task", "a"]) == 1
    world.exit("a", 0)
    store.update_record(world.root, "gone", Record(), Record("blocked"))
    assert main([*arguments, "--task", "a"]) == 0
    out = capsys.readouterr().out
    assert "(this branch's own text)" in out and "not a sandbox" in out
    assert "passed     a" in out and "1 task(s): 1 passed, 0 failed" in out
    assert "1 record(s) for ids no task has, kept: gone" in out
    world.exit("b", 127)
    world.exit("c", 0)
    assert main(arguments) == 3
    assert "not judged b: exit 127" in capsys.readouterr().out
    assert main([*arguments, "--task", "nope"]) == 2
    assert "no task has the id 'nope'" in capsys.readouterr().err
    assert main([*arguments, "--tasks-from", "nowhere"]) == 2
    assert "is not a commit here" in capsys.readouterr().err
    ran = len(world.runs())
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert main(arguments) == 2
    assert "not in GitHub Actions" in capsys.readouterr().err and len(world.runs()) == ran


def test_local_git_state_cannot_hide_a_change(world: World, tmp_path: Path) -> None:
    world.exit("a", 0)
    (world.root / ".gitignore").write_text("*.pyc\n")
    (world.root / "tool.sh").write_text("exit 0\n")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "files")
    exclude = world.root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)

    def hidden() -> str:
        """Return the cause verify gives for task a, then undo nothing."""
        return causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]

    exclude.write_text("helper.py\n")  # a rule outside the commit hides a new file
    (world.root / "helper.py").write_text("x")
    assert "helper.py (excluded locally)" in hidden()
    exclude.write_text("")
    elsewhere = tmp_path / "excludes"
    elsewhere.write_text("helper.py\n")
    git(world.root, "config", "core.excludesFile", str(elsewhere))
    assert "helper.py (excluded locally)" in hidden()
    git(world.root, "config", "--unset", "core.excludesFile")
    (world.root / "helper.py").unlink()
    (world.root / "sub").mkdir()  # an untracked .gitignore that hides itself and its folder
    (world.root / "sub" / ".gitignore").write_text("*\n")
    (world.root / "sub" / "helper.py").write_text("x")
    assert "sub/.gitignore (an untracked .gitignore;" in hidden()
    (world.root / "sub" / ".gitignore").unlink()
    (world.root / "sub" / "helper.py").unlink()
    git(world.root, "config", "core.fileMode", "false")  # a mode change git would not show
    (world.root / "tool.sh").chmod(0o755)
    assert "tool.sh" in hidden()
    (world.root / "tool.sh").chmod(0o644)
    assert world.runs() == [] and store.read_records(world.root) == {}
    assert hidden() == "passed: "


def test_a_replaced_head_cannot_make_a_changed_tree_look_clean(world: World) -> None:
    world.exit("a", 0)
    (world.root / "src.txt").write_text("committed")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "committed")
    real = world.head()
    (world.root / "src.txt").write_text("changed, and never committed")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "the change")
    changed = world.head()
    git(world.root, "reset", "-q", "--soft", real)
    git(world.root, "replace", real, changed)  # git status now compares against the change
    git(world.root, "reset", "-q")
    assert git(world.root, "status", "--porcelain") == ""
    assert "src.txt" in causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert store.read_records(world.root) == {}


def test_a_command_that_writes_other_records_is_not_judged(world: World) -> None:
    world.exit("a", 0)
    forged = Record("passed", None, PassedAt(world.head(), "v1:forged"))
    text = store.dump_records({"b": forged})
    records = world.root / ".git" / store.RECORDS
    world.also("a", f"mkdir -p {records.parent} && printf '%s' '{text}' > {records}")
    report = tv.verify(world.root, rev="HEAD")
    assert causes(report) == {
        "a": "not judged: the record(s) of b changed while it ran, and were kept",
        "b": "not judged: not run: other records changed while a ran",
        "c": "not judged: not run: other records changed while a ran",
    }
    assert store.read_records(world.root) == {"b": forged} and report.exit_code == 3


@pytest.mark.parametrize("shell", ["mkdir -p {0} && echo '{{' > {0}/{1}", "mv .git ../moved"])
def test_records_made_unreadable_during_a_run_still_give_the_whole_report(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    world.also("a", shell.format(world.root / ".git" / "devloop", "task-records.json"))
    assert main(["tasks", "verify", "--root", str(world.root)]) == 3
    out = capsys.readouterr().out
    assert "not judged a: the records" in out and "cannot be read" in out
    assert "not judged b: not run: the records cannot be read" in out
    assert "3 task(s): 0 passed, 0 failed, 0 regressed, 3 not judged, 0 not run" in out


def test_a_nul_in_a_command_is_refused_never_a_crash(
    world: World, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    task = Task("a", "A task", 2, ("src/*",), "true\0rm -rf x")
    log = world.ledger / "nul.log"
    assert "could not start" in str(tv.run_command(task, world.root, log))
    world.plan({"a": {"acceptance": "true\0rm -rf x"}})
    assert main(["tasks", "verify", "--root", str(world.root)]) == 2
    assert "with no NUL" in capsys.readouterr().err


def test_a_log_is_capped_and_each_worktree_has_its_own(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tv, "LOG_CAP", 100)
    world.plan({"a": {"acceptance": "head -c 100000 /dev/zero | tr '\\0' x; exit 3"}})
    report = tv.verify(world.root, rev="HEAD", ids=["a"])
    assert causes(report) == {"a": "failed: exit 3"}  # judged, though the log was cut
    logs = world.root / ".git" / tv.LOGS
    log = (logs / "a.log").read_text()
    note = "\n[devloop: the log stops at 100 bytes; the rest was discarded]\n"
    assert log == "x" * 100 + note  # bounded, and the note is there once
    other = tmp_path / "main"  # a linked worktree named main has a log of its own
    git(world.root, "worktree", "add", "-q", str(other), "-b", "side")
    assert tv.verify(other, rev="HEAD", ids=["a"]).outcomes[0].log == logs / "a.main.log"
    assert (logs / "a.log").read_text() == log


def test_the_whole_output_is_in_the_log_when_the_command_returns(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = tv._copy

    def slow(source: int, sink: int, cap: int) -> None:
        """Copy as verify does, but only after the command has ended."""
        time.sleep(0.5)
        copy(source, sink, cap)

    monkeypatch.setattr(tv, "_copy", slow)
    task = Task("a", "A task", 2, ("src/*",), "head -c 60000 /dev/zero | tr '\\0' y")
    log = world.ledger / "full.log"
    assert tv.run_command(task, world.root, log) == 0
    assert log.read_bytes() == b"y" * 60000


def test_a_log_that_cannot_be_written_never_stalls_the_command(tmp_path: Path) -> None:
    source, pipe = os.pipe()
    readonly = tmp_path / "readonly.log"
    readonly.write_text("")
    sink = os.open(readonly, os.O_RDONLY)  # every write to it fails
    sent: list[int] = []

    def produce() -> None:
        """Write far more than a pipe holds, as a chatty command does."""
        with open(pipe, "wb") as out:
            for _ in range(64):
                sent.append(out.write(b"z" * 65536))

    producer = threading.Thread(target=produce, daemon=True)
    producer.start()
    tv._copy(source, sink, 1 << 30)
    producer.join(timeout=10)
    assert sum(sent) == 64 * 65536 and readonly.read_text() == ""


def test_a_command_that_rewrites_its_own_record_is_not_judged(world: World) -> None:
    forged = Record("passed", None, PassedAt(world.head(), "v1:forged"))
    records = world.root / ".git" / store.RECORDS
    text = store.dump_records({"a": forged})
    world.also("a", f"mkdir -p {records.parent} && printf '%s' '{text}' > {records}")
    report = tv.verify(world.root, rev="HEAD", ids=["a"])
    assert causes(report) == {"a": "not judged: its record changed while the command ran"}
    assert report.exit_code == 3 and store.read_records(world.root) == {"a": forged}


def test_a_clean_filter_or_a_stale_index_cannot_hide_a_change(world: World) -> None:
    world.exit("a", 0)
    (world.root / "check.sh").write_text("exit 1\n")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "check")
    attributes = world.root / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("check.sh filter=hide\n")
    git(world.root, "config", "filter.hide.clean", "git show HEAD:check.sh")
    (world.root / "check.sh").write_text("exit 0\n")
    os.utime(world.root / "check.sh", (1e9, 1e9))  # older than the index: not racily clean
    assert git(world.root, "status", "--porcelain") == ""  # git itself is fooled
    assert "check.sh" in causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    attributes.unlink()  # every trace of the filter gone; the index's stat cache remains
    git(world.root, "config", "--remove-section", "filter.hide")
    assert git(world.root, "status", "--porcelain") == ""
    assert "check.sh" in causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert world.runs() == [] and store.read_records(world.root) == {}


def test_a_folder_link_or_a_converted_file_reads_as_changed(world: World, tmp_path: Path) -> None:
    world.exit("a", 0)
    (world.root / "lib").mkdir()
    (world.root / "lib" / "code.py").write_text("x = 1\n")
    (world.root / "link").symlink_to("lib/code.py")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "lib")
    assert tv.tree_state(world.root)[1] == []  # a committed symbolic link is clean
    copy = tmp_path / "copy"
    (world.root / "lib").rename(copy)
    (world.root / "lib").symlink_to(copy)  # the same bytes, reached through a link
    assert "lib/code.py" in tv.changed_files(world.root, world.head())
    (world.root / "lib").unlink()
    copy.rename(world.root / "lib")
    (world.root / ".gitattributes").write_text("*.py text eol=crlf\n")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "crlf")
    (world.root / "lib" / "code.py").unlink()
    git(world.root, "checkout", "--", "lib/code.py")  # git writes it with CRLF
    assert git(world.root, "status", "--porcelain") == ""
    assert tv.tree_state(world.root)[1] == [f"lib/code.py ({tv.RAW_ONLY})"]  # fail-closed


def test_git_working_on_another_folder_is_not_judged(world: World, tmp_path: Path) -> None:
    world.exit("a", 0)
    clean = tmp_path / "clean"
    git(world.root, "worktree", "add", "-q", "--detach", str(clean))
    (world.root / "stray.txt").write_text("a change git would see")
    git(world.root, "config", "core.worktree", str(clean))
    assert git(world.root, "status", "--porcelain") == ""  # git reads the clean copy
    cause = causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert "not judged" in cause and f"is {clean.resolve()}" in cause
    git(world.root, "config", "core.bare", "true")
    git(world.root, "config", "--unset", "core.worktree")
    assert "not judged" in causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert world.runs() == [] and store.read_records(world.root) == {}


def test_status_runs_with_its_caches_and_shortcuts_off(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, ...]] = []

    def recording(root: Path, *args: str) -> str:
        seen.append(args)
        return store.plain_git(root, *args)

    monkeypatch.setattr(tv, "plain_git", recording)
    tv.tree_state(world.root)
    status = set(next(args for args in seen if "status" in args))
    off = {"core.fsmonitor=false", "core.untrackedCache=false", "core.fileMode=true"}
    assert off | {"core.checkStat=default", "core.trustctime=true"} <= status


def test_a_cache_that_hides_itself_names_the_ignore_line_to_commit(world: World) -> None:
    world.exit("a", 0)
    (world.root / ".pytest_cache").mkdir()
    (world.root / ".pytest_cache" / ".gitignore").write_text("*\n")
    cause = causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert "commit a line '.pytest_cache/' to .gitignore" in cause
    (world.root / ".gitignore").write_text("*\n")  # one at the top hides itself
    cause = causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert ".gitignore (an untracked .gitignore: commit it or remove it)" in cause
    (world.root / ".gitignore").write_text(".pytest_cache/\n")
    git(world.root, "add", ".gitignore")
    git(world.root, *COMMIT, "-m", "ignore the cache")
    assert causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"] == "passed: "


def test_a_submodule_is_not_judged(world: World, tmp_path: Path) -> None:
    world.exit("a", 0)
    sub = tmp_path / "sub"
    git(sub.parent, "init", "-q", str(sub))
    (sub / "s.sh").write_text("exit 1\n")
    git(sub, "add", "-A")
    git(sub, *COMMIT, "-m", "sub")
    git(world.root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "sub")
    git(world.root, *COMMIT, "-m", "a submodule")
    cause = causes(tv.verify(world.root, rev="HEAD", ids=["a"]))["a"]
    assert cause.endswith("cannot be judged: submodules are not verified (1 path(s): sub)")
    assert world.runs() == [] and store.read_records(world.root) == {}


def test_the_raw_compare_reads_modes_skips_fifos_and_hashes_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    git(tmp_path, "init", "-q", "--object-format=sha256", str(root))
    (root / "empty").write_text("")
    (root / "tool.sh").write_text("exit 0\n")
    git(root, "add", "-A")
    git(root, *COMMIT, "-m", "files")
    head = git(root, "rev-parse", "HEAD").strip()
    other = tmp_path / "other"  # GIT_* in the environment never points git elsewhere
    git(tmp_path, "init", "-q", str(other))
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "no-index"))
    assert tv.tree_state(root) == (head, [])
    (root / "tool.sh").chmod(0o755)  # the same bytes, another mode
    assert tv.changed_files(root, head) == ["tool.sh"]
    (root / "tool.sh").chmod(0o644)
    (root / "empty").unlink()
    os.mkfifo(root / "empty")  # read, it would block; hashed, it would match the empty blob
    found: list[list[str]] = []
    reader = threading.Thread(target=lambda: found.append(tv.changed_files(root, head)))
    reader.start()
    reader.join(timeout=10)
    if reader.is_alive():
        os.close(os.open(root / "empty", os.O_WRONLY | os.O_NONBLOCK))  # let it end
        pytest.fail("reading a FIFO blocked")
    assert found == [["empty"]]


def test_a_command_that_moves_git_elsewhere_is_reported(world: World, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    world.also("a", f"git config core.worktree {tmp_path / 'elsewhere'}")
    report = causes(tv.verify(world.root, rev="HEAD"))
    cause = "not judged: the tree could not be read after it ran: git's work tree here is"
    assert report["a"].startswith(cause)
    assert report["b"] == "not judged: not run: the work tree changed while a ran"


@pytest.mark.parametrize("known", [True, False], ids=["another-branch", "not-in-this-clone"])
def test_a_fail_is_checked_against_this_history_when_it_rests_on_a_pass(
    world: World, known: bool
) -> None:
    """A pass on a commit this clone does not have is outside this history too, not an error."""
    tree = git(world.root, "rev-parse", "HEAD^{tree}").strip()
    made = git(world.root, "commit-tree", tree, "-m", "not in this history").strip()
    elsewhere = made if known else "e" * 40
    record = Record("in_progress", None, PassedAt(elsewhere, "v1:x"), Regressed(world.head(), 1))
    store.update_record(world.root, "a", Record(), record)  # a fail already recorded
    report = tv.verify(world.root, rev="HEAD", ids=["a"])
    assert "is not in this history" in causes(report)["a"] and report.exit_code == 3
    older = Record("passed", None, PassedAt(elsewhere, "v1:an older text"))
    store.update_record(world.root, "a", record, older)  # a fail resting on no pass
    report = tv.verify(world.root, rev="HEAD", ids=["a"])
    assert causes(report)["a"] == "failed: exit 1" and report.exit_code == 1
    assert store.read_records(world.root) == {"a": older}


def test_status_paths_are_read_whole_and_carry_no_raw_only_tag(world: World) -> None:
    (world.root / "check.sh").write_text("exit 0\n")
    (world.root / "kept.sh").write_text("exit 0\n")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "scripts")
    git(world.root, "mv", "check.sh", "renamed-check.sh")
    (world.root / "kept.sh").write_text("exit 1\n")
    assert tv.tree_state(world.root)[1] == ["check.sh", "kept.sh", "renamed-check.sh"]


def test_a_link_swapped_in_after_the_lstat_is_not_followed(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file, outside = world.root / "check.sh", tmp_path / "same.sh"
    file.write_text("exit 0\n")
    git(world.root, "add", "-A")
    git(world.root, *COMMIT, "-m", "check")
    outside.write_text("exit 0\n")
    file.unlink()
    file.symlink_to(outside)  # the same bytes, reached through a link
    real = os.lstat

    def before_the_swap(path: str | Path) -> os.stat_result:
        """Report the link as the regular file it was when the lstat ran."""
        return real(outside if Path(path) == file else path)

    monkeypatch.setattr(os, "lstat", before_the_swap)
    assert tv.changed_files(world.root, world.head()) == ["check.sh"]


def test_folder_names_that_end_in_a_space_keep_it(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only git's final newline is removed, as for the common folder."""
    world.root = world.root.rename(tmp_path / "repo ")
    assert tv.tree_state(world.root) == (world.head(), [])
    monkeypatch.setattr(tv, "plain_git", lambda root, *args: "/clone/.git/worktrees/wt \n")
    monkeypatch.setattr(tv, "common_dir", lambda root: Path("/clone/.git"))
    assert tv.log_name(tmp_path, "a") == "a.wt .log"


def test_the_tasks_after_a_history_git_cannot_read_name_that_cause(world: World) -> None:
    """A pass at a commit whose parent is gone: git cannot walk it, and says why."""
    tree = git(world.root, "rev-parse", "HEAD^{tree}").strip()
    lost = git(world.root, "commit-tree", tree, "-m", "lost parent").strip()
    child = git(world.root, "commit-tree", tree, "-p", lost, "-m", "parent gone").strip()
    found = world.root / ".git" / "objects" / lost[:2] / lost[2:]
    found.chmod(0o644)
    found.unlink()
    record = Record("in_progress", None, PassedAt(child, "v1:x"), Regressed(world.head(), 1))
    store.update_record(world.root, "a", Record(), record)
    report = tv.verify(world.root, rev="HEAD")
    assert causes(report)["a"].startswith(f"not judged: git cannot tell if {child[:12]}")
    assert causes(report)["b"] == "not judged: not run: git cannot read a history"
    assert report.exit_code == 3
