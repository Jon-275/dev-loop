"""Each stop rule and each wait of ``devloop run``, one example each, with no chance in it."""

from __future__ import annotations

import os
import random
import signal
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType

import pytest
from run_fakes import CONFIG, TIERS, Crash, FakePR, FakeWorld

from devloop.config import Run
from devloop.run import machine
from devloop.run.api import EXIT, Unfinished, UnknownCommit
from devloop.run.cli import stops_raise
from devloop.run.ledger import Ledger
from devloop.run.machine import (
    Answer,
    Checks,
    Ended,
    Machine,
    PullRequest,
    SessionOutcome,
    Status,
    Stop,
    WorldError,
)
from devloop.task_file import Task
from devloop.task_records import PassedAt, Record, Regressed


@dataclass
class Scripted(FakeWorld):
    """The fake world with no chance in it: every outcome is set by the test."""

    ended: Ended = "exited"
    tokens: int | None = 100
    commits_work: bool = True
    good: bool = True
    gate: Status = "success"
    council: Status = "success"
    answer: Answer = "yes"
    conflicts: bool = False
    rejects: bool = False
    #: Whether a review session wrote a replies file at all.
    wrote: bool = True
    paths: tuple[str, ...] = ("src/app.py",)
    #: Calls after which the base moves once (by name), and calls that raise.
    move_base_after: str = ""
    raises: dict[str, BaseException] = field(default_factory=dict)

    def _tick(self, name: str) -> None:
        """Count the call; raise or move the base when the test says so."""
        self.calls += 1
        assert self.calls < 5000, "the loop did not end"
        if name in self.raises:
            raise self.raises.pop(name)
        if name == self.move_base_after:
            self.move_base_after = ""
            self.base = self._commit([self.base], False, ("README.md",))

    def fingerprint(self) -> str:
        """Return the settings' fingerprint; the test may change it."""
        return f"settings {self.settings}"

    def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """End as the test says, with a commit when it says so."""
        self._tick("session")
        self.log.append(("session", self.run_id, task.id, kind))
        if self.commits_work:
            head = self.branches.get(task.id, self.base)
            self.branches[task.id] = self._commit([head], self.good, self.paths)
        self.log.append(("ended", self.run_id, task.id, self.ended))
        return SessionOutcome(self.ended, self.tokens)

    def judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Judge by the commit's own flag."""
        self.log.append(("judge", self.run_id, task.id, head, self.commits[head].good))
        return self.commits[head].good

    def catch_up(self, task: Task, trusted: str) -> str | None:
        """Merge the base into the branch, keeping its verdict; or conflict."""
        if self.conflicts:
            return None
        head = self.branches[task.id]
        self.branches[task.id] = self._commit([head, trusted], self.commits[head].good, ())
        self.log.append(("caught up", self.run_id, task.id))
        return self.branches[task.id]

    def open_pr(self, task: Task, head: str) -> None:
        """Open it, with no fault."""
        self.prs[len(self.prs) + 1] = FakePR(task.id, head)

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Return the statuses the test set."""
        self._tick("checks")
        self.log.append(("checks", self.run_id, pr.number, head))
        return Checks(self.gate, self.council)

    def replies(self, task: Task, pr: PullRequest, number: int, threads: Mapping[str, str]) -> bool:
        """Reject a finding when the test says so, posting it to the fake GitHub.

        A session that wrote no replies posts nothing and returns True (the contract).
        """
        self._tick("replies")
        self.log.append(("replies", self.run_id, task.id, number, pr.number))
        if self.rejects and self.wrote:
            self.rejected_prs.add(pr.number)
        return not (self.rejects and self.wrote)

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Answer as the test says."""
        self.log.append(("confirm", self.run_id, task.id, head, self.answer))
        return self.answer

    def merge(self, pr: PullRequest, head: str) -> None:
        """Merge, with no fault."""
        assert self.base in self.commits[head].ancestors, "merged onto a base never judged"
        self.prs[pr.number].state, self.prs[pr.number].merged_by = "merged", "loop"
        self.log.append(("merged", self.run_id, self.prs[pr.number].task, head, self.base))
        self.base = self._commit([self.base, head], False, ())


def _task(task_id: str = "a", tier: int = 2, depends: tuple[str, ...] = ()) -> Task:
    """Return one task over ``src/``."""
    return Task(task_id, "T", tier, ("src/*",), "make check", depends)


def _world(*tasks: Task) -> Scripted:
    """Return a scripted world with these tasks (one tier-2 task by default), each designed."""
    tasks = tasks or (_task(),)
    world = Scripted(random.Random(0), tasks, frozenset(t.id for t in tasks))
    world.crashes = False
    return world


def _run(world: Scripted, tmp: Path, run: Run = CONFIG, council: tuple[int, ...] = (1,)) -> Stop:
    """Run the loop once on ``world``, with the ledger in ``tmp``."""
    world.run_id += 1
    return Machine(run, TIERS, council, world, Ledger(tmp / "ledger.jsonl")).loop()


def _count(world: Scripted, kind: str) -> int:
    """Return how many log entries are of ``kind``."""
    return sum(1 for entry in world.log if entry[0] == kind)


def test_a_task_that_passes_is_merged_once_the_owner_types_yes(tmp_path: Path) -> None:
    world = _world()
    assert _run(world, tmp_path) == Stop("done", "every task is merged")
    assert world.records["a"].state == "merged" and _count(world, "merged") == 1


def test_a_task_stops_at_its_session_cap_and_a_new_run_does_not_reset_it(
    tmp_path: Path,
) -> None:
    world = _world()
    world.good = False
    assert _run(world, tmp_path).reason == "a used its 3 sessions"
    assert _run(world, tmp_path).reason == "a used its 3 sessions"
    assert _count(world, "session") == 3


def test_a_task_stops_at_its_token_cap(tmp_path: Path) -> None:
    world = _world()
    world.good, world.tokens = False, 400
    assert _run(world, tmp_path) == Stop("budget", "a used 800 of 600 tokens", "a")


def test_tokens_not_known_stop_the_task_until_the_owner_accepts_them(tmp_path: Path) -> None:
    world = _world()
    world.good, world.tokens = False, None
    stop = _run(world, tmp_path)
    assert (
        stop.reason
        == "the tokens of a's session(s) 1 are not known: its token cap cannot be judged"
    )
    Ledger(tmp_path / "ledger.jsonl").append("accept-unknown", "a", n=1)
    world.tokens = 10
    assert _run(world, tmp_path).reason == "a used its 3 sessions"


def test_two_sessions_with_no_progress_stop_the_task(tmp_path: Path) -> None:
    world = _world()
    world.commits_work = False
    assert _run(world, tmp_path) == Stop("budget", "a's last 2 sessions made no progress", "a")


def test_the_run_stops_at_its_own_session_cap(tmp_path: Path) -> None:
    world = _world(*(_task(i) for i in "abc"))
    world.good = False
    stop = _run(world, tmp_path, Run(sessions=3, run_sessions=2))
    assert stop.reason == "this run started its 2 sessions" and _count(world, "session") == 2


@pytest.mark.parametrize("ended", ["timed_out", "stalled", "signalled"])
def test_a_session_that_did_not_exit_is_never_judged(ended: Ended, tmp_path: Path) -> None:
    world = _world()
    world.ended = ended
    assert _run(world, tmp_path).kind == "budget"
    assert _count(world, "judge") == 0 and not world.prs


@pytest.mark.parametrize(
    ("ended", "reason"),
    [("interrupted", "interrupted"), ("not_started", "the agent for a could not be started")],
)
def test_a_harness_stop_ends_the_run(ended: Ended, reason: str, tmp_path: Path) -> None:
    world = _world()
    world.ended = ended
    assert _run(world, tmp_path) == Stop("not_judged", reason, "a")


def test_a_tier_1_task_waits_alone_and_is_not_judged_again_next_run(tmp_path: Path) -> None:
    world = _world(_task("a", 1), _task("b", 2, ("a",)), _task("c", 3))
    stop = _run(world, tmp_path)
    assert (
        stop.reason
        == "nothing more can be done: a waits for you: #1 is tier 1: you merge it; b waits for a"
    )
    assert world.records["c"].state == "merged" and world.prs[1].state == "open"
    judged = _count(world, "judge")
    assert _run(world, tmp_path).reason == stop.reason
    assert _count(world, "judge") == judged


def test_a_task_without_its_design_is_set_aside_and_starts_no_session(tmp_path: Path) -> None:
    world = _world(_task("a"), _task("c", 3))
    world.designs = frozenset()
    stop = _run(world, tmp_path)
    assert stop.reason == (
        "nothing more can be done: a waits for you: it needs a design naming its reviewers: "
        "no design file"
    )
    assert [e[2] for e in world.log if e[0] == "session"] == ["c"]


def test_a_change_needing_the_council_waits_for_it(tmp_path: Path) -> None:
    world = _world()
    world.council = "pending"
    stop = _run(world, tmp_path, council=(2,))
    assert "#1 needs a passing Council review (it is pending)" in stop.reason
    assert world.prs[1].state == "open"


def test_the_wait_for_reviewers_is_bounded(tmp_path: Path) -> None:
    world = _world()
    world.gate = "pending"
    stop = _run(world, tmp_path)
    assert stop.reason == "the reviewers of #1 did not finish within 3 minutes"
    assert _count(world, "checks") == 3 and [e[2] for e in world.log if e[0] == "wait"] == [60, 60]


def test_a_red_gate_starts_a_review_session(tmp_path: Path) -> None:
    world = _world()
    world.gate = "failure"
    assert _run(world, tmp_path).reason == "a used its 3 sessions"
    assert [e[3] for e in world.log if e[0] == "session"] == ["build", "review", "review"]


def test_a_rejected_finding_waits_for_the_owner_across_runs(tmp_path: Path) -> None:
    world = _world()
    world.gate, world.rejects = "failure", True
    _run(world, tmp_path, Run(sessions=2))
    world.gate, world.rejects = "success", False
    stop = _run(world, tmp_path)
    assert "a waits for you: the agent rejected a finding on #1" in stop.reason
    assert _count(world, "merged") == 0
    world.rejected_prs.clear()  # the owner settled the thread on GitHub
    Ledger(tmp_path / "ledger.jsonl").append("release", "a")
    assert _run(world, tmp_path).kind == "done"


def test_a_change_outside_the_task_s_files_is_set_aside_and_never_judged(tmp_path: Path) -> None:
    world = _world()
    world.paths = ("src/app.py", "lib/other.py")
    stop = _run(world, tmp_path)
    assert "a waits for you: " in stop.reason and "outside its files: lib/other.py" in stop.reason
    assert _count(world, "judge") == 0 and not world.prs


def test_a_pull_request_merged_outside_the_loop_waits_until_released(tmp_path: Path) -> None:
    world = _world()
    world.answer = "no terminal"
    _run(world, tmp_path)
    world.prs[1].state, world.prs[1].merged_by = "merged", "owner"
    world.answer = "yes"
    assert "#1 was merged outside this loop" in _run(world, tmp_path).reason
    assert world.records["a"].state != "merged"
    Ledger(tmp_path / "ledger.jsonl").append("release", "a")
    assert _run(world, tmp_path).kind == "done" and world.records["a"].state == "merged"


def test_a_closed_pull_request_waits_for_the_owner(tmp_path: Path) -> None:
    world = _world()
    world.answer = "no terminal"
    _run(world, tmp_path)
    world.prs[1].state = "closed"
    assert "a waits for you: #1 was closed" in _run(world, tmp_path).reason


def test_without_a_terminal_nothing_merges_and_a_no_sets_the_task_aside(tmp_path: Path) -> None:
    world = _world()
    world.answer = "no terminal"
    stop = _run(world, tmp_path)
    assert stop == Stop(
        "owner", "#1 is ready to merge, and a run with no terminal never merges", "a"
    )
    world.answer = "no"
    assert "you did not confirm the merge of #1" in _run(world, tmp_path).reason
    assert _count(world, "merged") == 0


def test_a_base_that_moves_while_the_loop_waits_is_caught_up_before_any_merge(
    tmp_path: Path,
) -> None:
    world = _world()
    world.move_base_after = "checks"
    assert _run(world, tmp_path).kind == "done"
    assert _count(world, "caught up") == 1 and _count(world, "merged") == 1


def test_a_change_to_the_clone_s_git_settings_stops_the_run(tmp_path: Path) -> None:
    @dataclass
    class Hooking(Scripted):
        """A session that sets a hook."""

        def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
            """Change the settings during the session."""
            self.settings += 1
            return super().session(task, kind, number, pr)

    world = Hooking(random.Random(0), (_task(),), frozenset({"a"}))
    stop = _run(world, tmp_path)
    assert stop.reason == "the clone's git configuration or hooks changed during the session"
    assert _count(world, "session") == 1 and _count(world, "judge") == 0


def test_a_ledger_forged_during_a_session_stops_the_run(tmp_path: Path) -> None:
    @dataclass
    class Forging(Scripted):
        """A session that appends a release to the ledger."""

        def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
            """Forge an event during the session."""
            with (tmp_path / "ledger.jsonl").open("ab") as out:
                out.write(b'{"v": 1, "event": "accept-unknown", "task": "a", "n": 1}\n')
            return super().session(task, kind, number, pr)

    world = Forging(random.Random(0), (_task(),), frozenset({"a"}))
    stop = _run(world, tmp_path)
    assert stop.kind == "not_judged" and "changed under this run" in stop.reason
    assert "changed under this run" in stop.ledger_error


def test_a_merged_task_that_regressed_waits_for_the_owner(tmp_path: Path) -> None:
    world = _world()
    at = "a" * 40
    world.records["a"] = Record("merged", 1, PassedAt(at, "v1:x"), Regressed(at, 1))
    stop = _run(world, tmp_path)
    assert "a waits for you: it fails its acceptance command after it merged" in stop.reason
    assert _count(world, "session") == 0


def test_every_stop_is_in_the_ledger_and_in_a_note(tmp_path: Path) -> None:
    world = _world()
    world.good = False
    stop = _run(world, tmp_path)
    events = Ledger(tmp_path / "ledger.jsonl").events()
    assert [e["reason"] for e in events if e["event"] == "stop"] == [stop.reason]
    assert [e for e in world.log if e[0] == "note"] == [("note", 1, "a", stop.reason)]


def test_any_other_error_still_writes_its_stop_and_note_and_is_raised(tmp_path: Path) -> None:
    world = _world()
    world.raises["checks"] = ValueError("a bug")
    with pytest.raises(ValueError, match="a bug"):
        _run(world, tmp_path)
    assert [e[3] for e in world.log if e[0] == "note"] == ["not judged: ValueError: a bug"]


def test_a_world_error_is_not_judged(tmp_path: Path) -> None:
    world = _world()
    world.raises["checks"] = WorldError("gh failed")
    assert _run(world, tmp_path) == Stop("not_judged", "not judged: gh failed")


def test_a_loop_that_decides_nothing_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(machine, "MAX_TURNS", 5)
    monkeypatch.setattr(Machine, "_turn", lambda self: None)
    assert _run(_world(), tmp_path).reason == "no stop rule fired in 5 turns: a loop bug"


def test_a_head_this_run_did_not_judge_is_never_merged(tmp_path: Path) -> None:
    world = _world()
    world.prs[1] = FakePR("a", "c0")
    run = Machine(CONFIG, TIERS, (1,), world, Ledger(tmp_path / "l.jsonl"))
    stop = run._merge(world.tasks_[0], PullRequest(1, "open", "c0"), "c0", 2)
    assert stop == Stop("not_judged", "c0 was not judged by this run", "a")
    assert world.prs[1].state == "open"


def test_a_branch_that_conflicts_with_the_base_waits_for_the_owner(tmp_path: Path) -> None:
    world = _world()
    world.move_base_after, world.conflicts = "checks", True
    stop = _run(world, tmp_path)
    assert "a waits for you: its branch conflicts with the base" in stop.reason
    world.conflicts = False  # a later run does not try again until the owner releases it
    assert "a waits for you: its branch conflicts with the base" in _run(world, tmp_path).reason
    assert Ledger(tmp_path / "ledger.jsonl").waiting() == {
        "a": "its branch conflicts with the base"
    }
    assert _count(world, "merged") == 0


def test_a_rejection_posted_before_a_crash_still_stops_the_merge(tmp_path: Path) -> None:
    """The wait is read back from GitHub, not only written after the reply was posted."""
    world = _world()
    world.answer = "no terminal"
    _run(world, tmp_path)
    world.rejected_prs.add(1)  # posted; then the harness died before writing the wait
    world.answer = "yes"
    assert "a waits for you: a finding on #1 was rejected" in _run(world, tmp_path).reason
    assert _count(world, "merged") == 0


def test_every_stop_lists_the_tasks_that_wait(tmp_path: Path) -> None:
    """A stop for another reason still names what waits for the owner (answer 6)."""
    world = _world(_task("a", 1), _task("c", 3))
    stop = _run(world, tmp_path, Run(sessions=3, run_sessions=1))
    assert stop.reason == "this run started its 1 sessions"
    assert stop.waiting == ("a: #1 is tier 1: you merge it",)


@pytest.mark.parametrize("tier1", ["pr", "hold", "merge"])
def test_a_session_that_adds_a_workflow_is_never_pushed(tier1: str, tmp_path: Path) -> None:
    """A workflow with ``on: push`` would run with the repository's secrets once pushed.

    The task's files allow ``.github/``, so the change is judged a pass. In every
    ``run.tier1`` mode it waits for the owner and never leaves the machine (decision 0024).
    """
    task = Task("a", "T", 2, ("src/*", ".github/*"), "make check")
    world = _world(task)
    world.paths = (".github/workflows/x.yml",)
    merge = (1, 2, 3) if tier1 == "merge" else (2, 3)
    stop = _run(world, tmp_path, Run(tier1=tier1, merge_tiers=merge))
    head = world.branches["a"]
    why = (
        f"a: {head} changes a protected path; the loop pushes it only with a token that "
        "cannot change workflows (decision 0024)"
    )
    assert stop.waiting == (why,)
    assert _count(world, "judge") == 1 and world.commits[head].good
    assert not world.remote and not world.prs and _count(world, "merged") == 0


def test_with_tier1_hold_a_tier_1_path_is_never_pushed(tmp_path: Path) -> None:
    """With ``run.tier1 = "hold"`` no tier-1 head leaves the machine through the loop."""
    world = _world()
    world.paths = ("src/core/x.py",)
    stop = _run(world, tmp_path, Run(tier1="hold"))
    head = world.branches["a"]
    assert stop.waiting == (
        f"a: {head} is tier 1: the loop never pushes it, you push and merge it",
    )
    assert not world.remote and not world.prs


def test_with_tier1_pr_a_tier_1_path_is_pushed_and_its_merge_held(tmp_path: Path) -> None:
    """The default: pushed, its pull request opened, and never merged by the loop."""
    world = _world()
    world.paths = ("src/core/x.py",)
    stop = _run(world, tmp_path)
    assert stop.waiting == ("a: #1 is tier 1: you merge it",)
    assert world.remote == {"a": world.branches["a"]} and world.prs[1].state == "open"
    assert _count(world, "merged") == 0 and _count(world, "confirm") == 0


@pytest.mark.parametrize("confirm", [(1, 2, 3), (2, 3)])
def test_with_tier1_merge_a_tier_1_path_merges_by_the_rules_of_tiers_2_and_3(
    confirm: tuple[int, ...], tmp_path: Path
) -> None:
    """``run.tier1 = "merge"``: pushed, opened and merged, on a typed yes only if 1 is listed."""
    world = _world()
    world.paths = ("src/core/x.py",)
    run = Run(tier1="merge", merge_tiers=(1, 2, 3), confirm_tiers=confirm)
    assert _run(world, tmp_path, run).kind == "done"
    head = world.prs[1].head
    assert world.prs[1].state == "merged" and _count(world, "merged") == 1
    asked = [e for e in world.log if e[0] == "confirm"]
    assert asked == ([("confirm", 1, "a", head, "yes")] if 1 in confirm else [])


def test_a_tier_merged_with_no_yes_is_said_at_every_start(tmp_path: Path) -> None:
    """Every run says which tiers merge with no yes while sessions are not isolated."""
    world = _world()
    world.answer = "no"  # never asked: tier 2 needs no yes here
    run = Run(confirm_tiers=(1,))
    assert _run(world, tmp_path, run).kind == "done"
    _run(world, tmp_path, run)
    said = (
        "tier(s) 2, 3 merge with no typed yes, and sessions are not isolated: an agent's "
        "change in those tiers can merge with no human check"
    )
    assert [e for e in world.log if e[0] == "warn"] == [("warn", 1, said), ("warn", 2, said)]
    assert _count(world, "confirm") == 0 and _count(world, "merged") == 1


def test_by_default_nothing_is_said_and_every_merge_is_asked(tmp_path: Path) -> None:
    world = _world()
    assert _run(world, tmp_path).kind == "done"
    assert _count(world, "warn") == 0 and _count(world, "confirm") == 1


@pytest.mark.parametrize(
    ("rules", "tier"),
    [
        (CONFIG, 1),
        # Rules that [run]'s validation refuses, built here directly: the merge still holds.
        (Run(tier1="pr", merge_tiers=(1, 2, 3)), 1),
        (Run(tier1="hold", merge_tiers=(1, 2, 3)), 1),
        (Run(merge_tiers=(2,)), 3),
    ],
)
def test_the_merge_itself_never_merges_a_tier_it_may_not(
    rules: Run, tier: int, tmp_path: Path
) -> None:
    """The merge's own guard, whatever path led there: even a typed yes is not asked for."""
    world = _world()
    world.prs[1] = FakePR("a", "c0")
    run = Machine(rules, TIERS, (1,), world, Ledger(tmp_path / "l.jsonl"))
    run.judged["a"] = "c0"
    assert run._merge(world.tasks_[0], PullRequest(1, "open", "c0"), "c0", tier) is None
    assert run.waiting == {"a": f"#1 is tier {tier}: you merge it"}
    assert world.prs[1].state == "open" and _count(world, "confirm") == 0


def test_a_rejection_a_crash_left_unposted_is_posted_by_the_next_run(tmp_path: Path) -> None:
    """A crash after the push and before the post (P3-1) loses no reply.

    The next run posts the ``rejected:`` reply from the ledger before anything else, so
    the task waits for the owner and does not merge with that finding unanswered.
    """
    world = _world()
    world.gate, world.rejects = "failure", True
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    pushed = world.prs[1].head
    assert world.rejected_prs == set() and world.branches["a"] == pushed
    world.gate = "success"
    stop = _run(world, tmp_path)
    assert "a waits for you: the agent rejected a finding on #1" in stop.reason
    assert world.rejected_prs == {1} and _count(world, "merged") == 0
    assert Ledger(tmp_path / "ledger.jsonl").unposted("a") is None


def test_replies_left_for_another_pull_request_are_not_posted_to_this_one(tmp_path: Path) -> None:
    """If the task's pull request changed since, its replies wait for the owner."""
    world = _world()
    world.gate = "failure"
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    world.prs[1].state = "closed"
    world.prs[2] = FakePR("a", world.prs[1].head)
    world.gate = "success"
    stop = _run(world, tmp_path)
    assert "a waits for you: session 2's replies are for #1, not #2" in stop.reason
    assert _count(world, "merged") == 0


def test_a_task_whose_replies_are_not_posted_is_never_merged(tmp_path: Path) -> None:
    """The merge itself refuses while the ledger holds replies due, whatever led there."""
    world = _world()
    world.prs[1] = FakePR("a", "c0")
    ledger = Ledger(tmp_path / "l.jsonl")
    replies = {"pr": 1, "threads": ["T"], "after": "c0", "committed": False}
    ledger.append("start", "a", n=1, kind="review")
    ledger.append("end", "a", n=1, ended="exited", tokens=1, progress=False, replies=replies)
    run = Machine(CONFIG, TIERS, (1,), world, ledger)
    run.judged["a"] = "c0"
    assert run._merge(world.tasks_[0], PullRequest(1, "open", "c0"), "c0", 2) is None
    assert run.waiting == {"a": "the replies of its session 1 are not posted"}
    assert world.prs[1].state == "open" and _count(world, "confirm") == 0


def test_a_review_session_that_wrote_no_replies_does_not_hold_any_run(tmp_path: Path) -> None:
    """No replies file is nothing to post: the next run posts nothing and goes on (P2-1)."""
    world = _world(_task("a"), _task("b"))
    world.gate, world.wrote = "failure", False
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    world.gate = "success"
    assert _run(world, tmp_path).kind == "done"
    assert world.records["a"].state == "merged" and world.records["b"].state == "merged"
    assert Ledger(tmp_path / "ledger.jsonl").unposted("a") is None


def test_a_release_drops_replies_left_for_another_pull_request_and_says_so(
    tmp_path: Path,
) -> None:
    """``--release`` ends the wait for stale replies (P2-2): named, recorded, not posted."""
    world = _world()
    world.gate = "failure"
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    world.prs[1].state = "closed"
    world.prs[2] = FakePR("a", world.prs[1].head)
    world.gate = "success"
    assert "session 2's replies are for #1, not #2" in _run(world, tmp_path).reason
    ledger = Ledger(tmp_path / "ledger.jsonl")
    ledger.append("release", "a")
    assert _run(world, tmp_path).kind == "done" and world.prs[2].state == "merged"
    said = "a: you released it, so the replies its session 2 left for #1 are dropped, not posted"
    assert [e[2] for e in world.log if e[0] == "warn"] == [said]
    events = Ledger(tmp_path / "ledger.jsonl").events()
    assert [(e["n"], e["pr"]) for e in events if e["event"] == "dropped"] == [(2, 1)]
    assert not [e for e in world.log if e[0] == "replies"]


def test_a_rejection_s_wait_is_written_before_its_post_is_recorded(tmp_path: Path) -> None:
    """A crash between the two cannot leave a rejection posted and nothing holding the task."""
    world = _world()
    world.gate, world.rejects = "failure", True
    _run(world, tmp_path, Run(sessions=2))
    kinds = [e["event"] for e in Ledger(tmp_path / "ledger.jsonl").events()]
    assert kinds.index("wait") == kinds.index("posted") - 1


def test_threads_that_cannot_be_handed_over_start_no_session(tmp_path: Path) -> None:
    """``hand`` comes before ``start``: its failure costs no session and no unknown tokens."""
    world = _world()
    world.gate = "failure"
    world.raises["hand"] = WorldError("the threads cannot be read")
    assert _run(world, tmp_path) == Stop("not_judged", "not judged: the threads cannot be read")
    spent = Ledger(tmp_path / "ledger.jsonl").spent("a")
    assert spent.sessions == 1 and spent.unknown == ()


def test_replies_are_not_posted_to_a_pull_request_that_was_closed(tmp_path: Path) -> None:
    """On resume, only an open pull request gets the replies a crash left."""
    world = _world()
    world.gate = "failure"
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    world.prs[1].state = "closed"
    assert "a waits for you: #1 was closed" in _run(world, tmp_path).reason
    assert not [e for e in world.log if e[0] == "replies"]


@pytest.mark.parametrize("ended", ["timed_out", "stalled", "signalled"])
def test_a_review_session_that_did_not_exit_still_has_its_replies_posted(
    ended: Ended, tmp_path: Path
) -> None:
    """Its work is not judged, but the replies it left are posted, once, as for any end."""

    @dataclass
    class Cut(Scripted):
        """Build sessions exit; review sessions end as the test says, with no commit."""

        def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
            """End a review session as ``ended``, with no commit."""
            self.ended, self.commits_work = ("exited", True) if kind == "build" else (cut, False)
            return super().session(task, kind, number, pr)

    cut = ended
    world = Cut(random.Random(0), (_task(),), frozenset({"a"}))
    world.crashes, world.gate = False, "failure"
    _run(world, tmp_path, Run(sessions=2))
    assert [e[3] for e in world.log if e[0] == "replies"] == [2]


def test_a_build_turn_whose_worktree_is_not_ready_pushes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ready`` holds the task before its build session: the turn ends there (I4).

    The judge fails before the session and would pass after it, and ``ready`` refuses
    only once: a turn that judged again would push and open a pull request for a task
    set aside, with no session run.
    """
    world = _world()
    world.branches["a"] = world._commit([world.base], True, ("src/app.py",))
    verdicts = [False]

    def judge(task: Task, trusted: str, head: str) -> bool:
        """Fail the first time, pass after."""
        return verdicts.pop() if verdicts else True

    refusals = ["a merge is in progress in run/a's worktree"]

    def ready(task: Task) -> None:
        """Refuse once, as a merge left in progress is refused."""
        if refusals:
            raise Unfinished(refusals.pop())

    monkeypatch.setattr(world, "judge", judge)
    monkeypatch.setattr(world, "ready", ready)
    stop = _run(world, tmp_path)
    assert "a waits for you: a merge is in progress in run/a's worktree" in stop.reason
    assert not refusals and not verdicts
    assert _count(world, "session") == _count(world, "pushed") == 0 and not world.prs


#: GitHub's head of #1 after the owner clicked "Update branch": not a commit the world has.
FOREIGN = "f" * 40


def _pushed_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, foreign: Callable[[str], bool]
) -> Scripted:
    """Return a world whose run 1 crashed between a's push and the post of its replies.

    Then #1's head became :data:`FOREIGN`: ``foreign(commit)`` answers (or raises) what
    ``contains(FOREIGN, commit)`` gives. a's worktree is not ready; b is still to build.
    """
    world = _world(_task("a"), _task("b"))
    world.gate = "failure"
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    world.prs[1].head = FOREIGN
    real = world.contains

    def contains(head: str, commit: str) -> bool:
        """Answer for GitHub's new head as ``foreign`` says."""
        return foreign(commit) if head == FOREIGN else real(head, commit)

    def ready(task: Task) -> None:
        """Refuse a's worktree, as a merge left in progress is refused."""
        if task.id == "a":
            raise Unfinished("a merge is in progress in run/a's worktree")

    monkeypatch.setattr(world, "contains", contains)
    monkeypatch.setattr(world, "ready", ready)
    world.gate = "success"
    return world


def test_a_pull_request_head_pushed_outside_the_loop_sets_only_its_task_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub's head is a commit this clone lacks: that task waits with its replies kept.

    b merges, a waits, named, with nothing posted for it, run after run.
    """

    def foreign(commit: str) -> bool:
        """Raise as the clone does when it lacks GitHub's head."""
        raise UnknownCommit("git cannot tell (ffffffffffff not in this clone)", (FOREIGN,))

    world = _pushed_outside(tmp_path, monkeypatch, foreign)
    why = (
        "#1's head ffffffffffff on GitHub is not in this clone (pushed outside the loop): "
        "`devloop run --release a` drops session 2's replies"
    )
    for _ in range(2):
        stop = _run(world, tmp_path)
        assert stop.kind == "owner" and f"a waits for you: {why}" in stop.reason
        assert Ledger(tmp_path / "ledger.jsonl").waiting()["a"] == why
    assert [e[2] for e in world.log if e[0] == "merged"] == ["b"]
    assert not [e for e in world.log if e[0] == "replies" and e[2] == "a"]
    assert Ledger(tmp_path / "ledger.jsonl").unposted("a") is not None


def test_replies_held_by_a_wait_are_not_posted_on_restart_until_the_owner_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner fetches GitHub's head, then restarts: the wait still holds the replies.

    Only the owner's release ends it, and the release drops them, said, never posted.
    """
    fetched: list[bool] = []

    def foreign(commit: str) -> bool:
        """Lack GitHub's head until the owner fetches it; then it has the commit."""
        if not fetched:
            raise UnknownCommit("git cannot tell (ffffffffffff not in this clone)", (FOREIGN,))
        return True

    world = _pushed_outside(tmp_path, monkeypatch, foreign)
    _run(world, tmp_path)
    fetched.append(True)
    stop = _run(world, tmp_path)
    assert stop.kind == "owner" and "a waits for you" in stop.reason
    assert not [e for e in world.log if e[0] == "replies" and e[2] == "a"]
    Ledger(tmp_path / "ledger.jsonl").append("release", "a")
    _run(world, tmp_path)
    assert not [e for e in world.log if e[0] == "replies" and e[2] == "a"]
    dropped = [e for e in Ledger(tmp_path / "ledger.jsonl").events() if e["event"] == "dropped"]
    assert [(e["task"], e["n"]) for e in dropped] == [("a", 2)]


def test_a_session_commit_gone_from_the_clone_stops_the_run_not_github_s_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The missing commit is the loop's own (the session's): never blamed on GitHub."""

    def foreign(commit: str) -> bool:
        """Raise as the clone does when it lacks the session's commit."""
        raise UnknownCommit(f"git cannot tell ({commit} not in this clone)", (commit,))

    world = _pushed_outside(tmp_path, monkeypatch, foreign)
    stop = _run(world, tmp_path)
    after = Ledger(tmp_path / "ledger.jsonl").unposted("a")
    assert after is not None and stop.kind == "not_judged"
    assert stop.reason == f"not judged: git cannot tell ({after.after} not in this clone)"
    assert "a" not in Ledger(tmp_path / "ledger.jsonl").waiting()
    assert not [e for e in world.log if e[0] in ("merged", "replies") and e[2] == "a"]


HELD = (
    "its session 2's replies to #1 are held, and posted once you release it, "
    "while #1 is open and a is not blocked"
)


def test_replies_held_by_a_wait_that_does_not_name_them_are_said_and_posted_after_release(
    tmp_path: Path,
) -> None:
    """A wait with no session number holds the replies: the stop says so; the release posts.

    The wait is the one ``_review`` writes after a conflicting catch-up. It holds the
    replies a crash left (``_resume`` skips a task that waits), and the owner is told,
    so releasing it does not post an agent's replies to GitHub unannounced.
    """
    world = _world()
    world.gate = "failure"
    world.raises["replies"] = Crash("between the push and the post")
    with pytest.raises(Crash):
        _run(world, tmp_path)
    Ledger(tmp_path / "ledger.jsonl").append(
        "wait", "a", reason="its branch conflicts with the base"
    )
    world.gate = "success"
    stop = _run(world, tmp_path)
    said = f"its branch conflicts with the base; {HELD}"
    assert f"a waits for you: {said}" in stop.reason
    assert stop.waiting == (f"a: {said}",)
    assert not [e for e in world.log if e[0] == "replies" and e[2] == "a"]
    Ledger(tmp_path / "ledger.jsonl").append("release", "a")
    _run(world, tmp_path)
    assert [e for e in world.log if e[0] == "replies"] == [("replies", 3, "a", 2, 1)]


def test_a_conflict_after_a_review_session_holds_its_replies_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review session commits, the base moves and conflicts: the loop's own wait holds."""
    world = _world()
    world.gate = "failure"
    real = world.session

    def session(task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """End as the scripted world does; after a review, the base moves and conflicts."""
        outcome = real(task, kind, number, pr)
        if kind == "review":
            world.base = world._commit([world.base], False, ("README.md",))
            world.conflicts = True
        return outcome

    monkeypatch.setattr(world, "session", session)
    stop = _run(world, tmp_path)
    said = f"its branch conflicts with the base; {HELD}"
    assert stop.kind == "owner" and f"a waits for you: {said}" in stop.reason, stop
    assert stop.waiting == (f"a: {said}",)
    assert Ledger(tmp_path / "ledger.jsonl").waiting() == {
        "a": "its branch conflicts with the base"
    }
    assert not [e for e in world.log if e[0] == "replies"]


def test_a_wait_that_names_the_replies_adds_no_held_clause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wait about the replies is released to drop them: the stop never says they are held."""

    def foreign(commit: str) -> bool:
        """Raise as the clone does when it lacks GitHub's head."""
        raise UnknownCommit("git cannot tell (ffffffffffff not in this clone)", (FOREIGN,))

    world = _pushed_outside(tmp_path, monkeypatch, foreign)
    stop = _run(world, tmp_path)
    assert "a waits for you" in stop.reason and "are held" not in stop.reason
    assert not any("are held" in wait for wait in stop.waiting)


#: The signals that stop a run, and the moments of a run a test sends one at.
SIGNALS = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]
#: ``open_pr`` and ``merge`` catch WorldError themselves: a stop there must not be one.
MOMENTS = ["wait", "checks", "find_pr", "session", "open_pr", "confirm", "merge"]


@dataclass
class Signalled(Scripted):
    """The scripted world, sending itself ``number`` at each moment in ``at``, in order."""

    at: list[str] = field(default_factory=list)
    number: int = signal.SIGINT
    #: The stopping signals' handlers while the note was written.
    while_noting: dict[int, object] = field(default_factory=dict)

    def _send(self, name: str) -> None:
        """Send the signal for real when the loop reaches the next moment the test named."""
        if self.at and self.at[0] == name:
            self.at.pop(0)
            signal.raise_signal(self.number)

    def wait(self, seconds: float) -> None:
        """Wait between polls; the signal may come now."""
        self._send("wait")
        super().wait(seconds)

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Read the statuses; the signal may come now."""
        self._send("checks")
        return super().checks(pr, head, tier)

    def find_pr(self, task: Task) -> PullRequest | None:
        """Find the pull request; the signal may come now."""
        self._send("find_pr")
        return super().find_pr(task)

    def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """Run a session; the signal may come now, as ``session.launch`` delivers it."""
        self._send("session")
        return super().session(task, kind, number, pr)

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Ask the owner; the signal may come now."""
        self._send("confirm")
        return super().confirm(task, pr, head, tier, paths)

    def open_pr(self, task: Task, head: str) -> None:
        """Open the pull request; the signal may come now."""
        self._send("open_pr")
        super().open_pr(task, head)

    def merge(self, pr: PullRequest, head: str) -> None:
        """Merge; the signal may come now."""
        self._send("merge")
        super().merge(pr, head)

    def note(self, task: str | None, stop: Stop) -> None:
        """Write the note, keeping the handlers then; the signal may come now."""
        self.while_noting = _handlers()
        self._send("note")
        super().note(task, stop)


class SignalledLedger(Ledger):
    """A ledger that sends ``number`` (0: none) once, halfway through writing the stop."""

    def __init__(self, path: Path, number: int) -> None:
        """Keep the signal to send."""
        super().__init__(path)
        self.number = number
        self.writing = False

    def append(self, event: str, task: str | None, **fields: object) -> None:
        """Append; the stop's append sends the signal after its seal, before its line."""
        self.writing = event == "stop"
        super().append(event, task, **fields)

    def _seal_as(self, now: bytes, pending: bytes | None) -> None:
        """Write the seal, then send the signal once, mid-write."""
        super()._seal_as(now, pending)
        if self.writing:
            self.writing = False
            if self.number:
                signal.raise_signal(self.number)


def _signalled(at: list[str], number: int) -> Signalled:
    """Return a scripted world with one tier-2 task that signals at ``at``."""
    world = Signalled(random.Random(0), (_task(),), frozenset({"a"}), at=at, number=number)
    world.crashes = False
    world.gate = "pending" if "wait" in at else "success"
    return world


def _stops(tmp: Path) -> list[object]:
    """Return the reasons of the ``stop`` events in the ledger in ``tmp``."""
    return [e["reason"] for e in Ledger(tmp / "ledger.jsonl").events() if e["event"] == "stop"]


def _notes(world: Scripted) -> list[object]:
    """Return the reasons of the notes the world was given."""
    return [entry[3] for entry in world.log if entry[0] == "note"]


def _handlers() -> dict[int, object]:
    """Return the handlers of the stopping signals now."""
    return {number: signal.getsignal(number) for number in SIGNALS}


def _name(number: int) -> str:
    """Return the signal's name, for test ids."""
    return signal.Signals(number).name


@pytest.mark.parametrize("number", SIGNALS, ids=_name)
@pytest.mark.parametrize("at", MOMENTS)
def test_a_signal_at_any_step_stops_the_run_not_judged_and_writes_the_stop(
    number: int, at: str, tmp_path: Path, stops_at_default: None
) -> None:
    """Ctrl-C, SIGTERM or a hangup between steps or in a session: one stop, written, exit 3."""
    world = _signalled([at], number)
    before = _handlers()
    with stops_raise():
        stop = _run(world, tmp_path)
    reason = f"not judged: interrupted by {_name(number)}"
    assert (stop.kind, stop.reason, EXIT[stop.kind]) == ("not_judged", reason, 3)
    assert world.at == [], "the signal was never sent"
    assert _stops(tmp_path) == [reason] and _notes(world) == [reason]
    assert _handlers() == before


@pytest.mark.parametrize("number", SIGNALS, ids=_name)
@pytest.mark.parametrize("where", ["ledger", "note"])
@pytest.mark.parametrize("first", [[], ["session"]], ids=["done", "stopped"])
def test_a_signal_while_the_stop_is_written_leaves_it_whole(
    number: int, where: str, first: list[str], tmp_path: Path, stops_at_default: None
) -> None:
    """A signal mid-write is noted and dropped: the stop decided is written once, whole.

    The run is either done, or already stopped by a first signal in its session.
    """
    world = _signalled([*first, *(["note"] if where == "note" else [])], number)
    ledger = SignalledLedger(tmp_path / "ledger.jsonl", number if where == "ledger" else 0)
    before = _handlers()
    with stops_raise():
        world.run_id += 1
        stop = Machine(CONFIG, TIERS, (1,), world, ledger).loop()
    reason = f"not judged: interrupted by {_name(number)}" if first else "every task is merged"
    assert stop.reason == reason and not stop.ledger_error and not stop.note_error
    assert world.at == [] and not ledger.writing
    assert _stops(tmp_path) == [reason] and _notes(world) == [reason]
    assert _handlers() == before


def test_a_hangup_the_caller_ignores_stays_ignored_and_the_run_goes_on(
    tmp_path: Path, stops_at_default: None
) -> None:
    """Under ``nohup`` a hangup is ignored, between steps as while judging."""
    world = _signalled(["session", "confirm"], signal.SIGHUP)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    with stops_raise():
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
        assert _run(world, tmp_path) == Stop("done", "every task is merged")
    assert world.at == [] and signal.getsignal(signal.SIGHUP) is signal.SIG_IGN


def test_a_caller_s_own_handler_keeps_its_signal(tmp_path: Path, stops_at_default: None) -> None:
    """A handler the caller set is kept: it gets the signal, and the run goes on."""
    got: list[int] = []

    def own(number: int, frame: FrameType | None) -> None:
        """Note the signal, as the caller's own handler."""
        got.append(number)

    signal.signal(signal.SIGTERM, own)
    world = _signalled(["session"], signal.SIGTERM)
    with stops_raise():
        assert _run(world, tmp_path) == Stop("done", "every task is merged")
    assert got == [signal.SIGTERM] and signal.getsignal(signal.SIGTERM) is own


def test_a_caller_s_own_handler_and_an_ignored_hangup_are_kept_while_the_stop_is_written(
    tmp_path: Path, stops_at_default: None
) -> None:
    """While the stop is written, only defaults are replaced (S2): the caller's stay."""
    got: list[int] = []

    def own(number: int, frame: FrameType | None) -> None:
        """Note the signal, as the caller's own handler."""
        got.append(number)

    signal.signal(signal.SIGTERM, own)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    world = _signalled(["note"], signal.SIGTERM)
    with stops_raise():
        assert _run(world, tmp_path) == Stop("done", "every task is merged")
    assert got == [signal.SIGTERM]
    assert world.while_noting[signal.SIGTERM] is own
    assert world.while_noting[signal.SIGHUP] is signal.SIG_IGN


def test_off_the_main_thread_a_run_sets_no_handler_and_still_stops(tmp_path: Path) -> None:
    """Only the main thread can set handlers: elsewhere the run sets none and works."""
    before = _handlers()
    errors: list[BaseException] = []
    stops: list[Stop] = []

    def work() -> None:
        """Run the loop as ``devloop run`` does, recording what happened."""
        try:
            with stops_raise():
                stops.append(_run(_world(), tmp_path))
        except BaseException as error:  # the test reads it on the main thread
            errors.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert errors == [] and stops == [Stop("done", "every task is merged")]
    assert _handlers() == before


class _FsyncSignals:
    """``os`` for the ledger, sending a signal once, just after an event reaches the disk."""

    def __init__(self, ledger: Path, number: int) -> None:
        """Send ``number`` after the first fsync of the ledger file itself."""
        self.ledger, self.number, self.sent = ledger, number, False

    def __getattr__(self, name: str) -> object:
        """Be ``os`` for everything else."""
        return getattr(os, name)

    def fsync(self, descriptor: int) -> None:
        """Sync; then, the first time it is the ledger's own file, send the signal."""
        os.fsync(descriptor)
        same = self.ledger.exists() and os.fstat(descriptor).st_ino == self.ledger.stat().st_ino
        if same and not self.sent:
            self.sent = True
            signal.raise_signal(self.number)


@pytest.mark.parametrize("number", SIGNALS, ids=_name)
def test_a_signal_just_after_an_event_is_on_disk_still_writes_the_stop(
    number: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """The event and what the ledger knows it wrote agree before a stop can be raised.

    Else the stop's own append reads the event as a byte the loop did not write, and no
    stop is written.
    """
    path = tmp_path / "ledger.jsonl"
    fake = _FsyncSignals(path, number)
    monkeypatch.setattr("devloop.run.ledger.os", fake)
    with stops_raise():
        stop = _run(_world(), tmp_path)
    reason = f"not judged: interrupted by {_name(number)}"
    assert fake.sent and (stop.reason, stop.ledger_error) == (reason, "")
    events = [e["event"] for e in Ledger(path).events()]
    assert events[0] == "start" and events.count("stop") == 1 and events[-1] == "stop"


@dataclass
class Catching(Signalled):
    """A world whose ``find_pr`` reads any error, or any WorldError, as "no pull request"."""

    catches: type[Exception] = Exception

    def find_pr(self, task: Task) -> PullRequest | None:
        """Find the pull request; a failure of the kind it catches reads as none."""
        try:
            return super().find_pr(task)
        except self.catches:
            return None


@pytest.mark.parametrize("number", SIGNALS, ids=_name)
@pytest.mark.parametrize("catches", [Exception, WorldError], ids=["Exception", "WorldError"])
def test_a_step_that_catches_errors_never_catches_a_stop(
    number: int, catches: type[Exception], tmp_path: Path, stops_at_default: None
) -> None:
    """A stop is no error: ``except Exception`` or ``except WorldError`` in a step lets it by."""
    world = Catching(random.Random(0), (_task(),), frozenset({"a"}), at=["find_pr"], number=number)
    world.crashes, world.catches = False, catches
    with stops_raise():
        stop = _run(world, tmp_path)
    reason = f"not judged: interrupted by {_name(number)}"
    assert (stop.reason, world.at) == (reason, [])
    assert _stops(tmp_path) == [reason]
