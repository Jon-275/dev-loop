"""The loop's end state over random sessions, reviews and faults (design: ``design-run.md``).

A fake world plays git, the records, the agent and GitHub. Each case runs the loop, and
runs it again after every stop or crash, as an owner would, on the same files. Whatever
happened, the invariants of ``devloop.run.machine`` must hold at the end.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from run_fakes import CONFIG, FILES, TIERS, Crash, FakePR, FakeWorld

from devloop.config import Run
from devloop.config.run import TIER1_RULES, _run
from devloop.run.api import Checks, PullRequest, Stop
from devloop.run.ledger import Ledger
from devloop.run.machine import Machine
from devloop.task_file import Task
from devloop.task_records import Record, Regressed


@dataclass(frozen=True)
class Due:
    """A review session's replies, due: its run, number, PR, the head it left, and its push."""

    run: int
    n: object
    pr: object
    after: str
    committed: bool
    pushed: bool = False

    @property
    def ready(self) -> bool:
        """Return whether they may be posted: no commit, or the commit is pushed."""
        return not self.committed or self.pushed


def _int(value: object) -> int:
    """Return a log entry's run number."""
    assert isinstance(value, int)
    return value


def _tasks(rng: random.Random) -> tuple[Task, ...]:
    """Return two to four tasks, each depending on the one before now and then."""
    tasks: list[Task] = []
    for index in range(rng.randint(2, 4)):
        depends = (tasks[-1].id,) if tasks and rng.random() < 0.5 else ()
        accept = rng.choice(["pytest tests/test_app.py -q", "make check"])
        tier = rng.choice([1, 2, 2, 3, 3, 3])
        # Now and then a task whose files allow .github/: only the protected-path rule
        # then keeps a workflow its session adds from being pushed.
        files = (*FILES, ".github/*") if rng.random() < 0.5 else FILES
        tasks.append(Task(f"t{index}", "T", tier, files, accept, depends))
    return tuple(tasks)


class _Turns(Machine):
    """The machine, with the start of each turn written to the fake world's log."""

    def _turn(self) -> Stop | None:
        """Log the turn, then take it."""
        assert isinstance(self.world, FakeWorld)
        self.world.log.append(("turn", self.world.run_id))
        return super()._turn()


def _play(seed: int, tmp: Path, run: Run = CONFIG) -> tuple[FakeWorld, Ledger, list[Stop]]:
    """Run the loop on one random world, again after each stop or crash, up to 12 times."""
    rng = random.Random(seed)
    tasks = _tasks(rng)
    designs = frozenset(t.id for t in tasks if rng.random() < 0.9)
    ledger = Ledger(tmp / f"{seed}.jsonl")
    world = FakeWorld(rng, tasks, designs, ledger=ledger.path)
    stops: list[Stop] = []
    for run_id in range(12):
        world.run_id = run_id
        if run_id:
            world.depend()
        machine = _Turns(run, TIERS, (1, 2), world, Ledger(ledger.path))
        try:
            stops.append(machine.loop())
        except Crash:
            continue
        if not any(e[0] == "forged" for e in world.log):
            # Every stop names every task that waits for the owner, from the ledger too.
            waits = {f"{t}: {why}" for t, why in Ledger(ledger.path).waiting().items()}
            assert waits <= set(stops[-1].waiting), (waits, stops[-1])
        if stops[-1].kind == "done":
            break
    return world, ledger, stops


def _protected(path: str) -> bool:
    """Return whether one of the fake's paths is a protected path, worked out by hand."""
    return path.startswith(".github/") or path == "devloop.toml"


def _expected_tier(task: Task, paths: Sequence[str]) -> int:
    """Return the tier the fake's change must merge as, worked out by hand for its paths."""
    tier = task.tier
    for path in paths:
        named = path == "tests/test_app.py" and path in task.acceptance
        if path.startswith("src/core/") or _protected(path) or named:
            tier = 1
        elif not path.startswith("docs/"):
            tier = min(tier, 2)
    return tier


def _check(world: FakeWorld, ledger: Ledger, stops: list[Stop], run: Run = CONFIG) -> None:
    """Assert every invariant against what happened, under ``run`` (its ``tier1`` rule)."""
    log = world.log
    by_task = {t.id: t for t in world.tasks_}
    polls = -(-CONFIG.review_wait_minutes * 60 // CONFIG.poll_seconds)
    sessions: dict[str, int] = {}
    per_run: dict[int, int] = {}
    last_ended: dict[str, str] = {}
    passes: dict[tuple[int, str], str] = {}  # (run, task) -> the head this run judged good
    rejected: set[str] = set()
    interrupted: set[int] = set()  # runs the owner stopped while a command was judged
    rejected_prs: set[object] = set()
    depends = {t.id: set(t.depends_on) for t in world.initial}
    recorded: set[str] = set()  # tasks recorded merged
    regressed: set[str] = set()  # merged tasks that fail on the base (never cleared here)
    seen: set[str] = set()  # those that already failed when the current turn began
    kinds: dict[str, object] = {}  # the kind of each task's last session, and its PR
    prs: dict[str, object] = {}
    due: dict[str, Due] = {}  # each task's replies not yet posted
    posted: set[tuple[str, object]] = set()  # (task, session number) posted once
    closed: set[object] = set()  # pull requests the owner merged or closed
    unseen = False  # the session just ended changed the git settings or the ledger
    tampered: set[int] = set()  # runs after a fingerprint change, or a forged ledger
    forged = False
    reads = 0
    confirmed: set[tuple[object, ...]] = set()
    for at, entry in enumerate(log):
        kind, run_id = entry[0], _int(entry[1])
        reads = reads + 1 if kind == "checks" else reads if kind == "wait" else 0
        assert reads <= polls, "I8: more reads of the statuses than the wait allows"
        if kind == "confirm":
            # The owner is never asked twice about one head in one run.
            assert entry[1:4] not in confirmed, entry
            confirmed.add(entry[1:4])
        if kind == "pushed":
            pushed = world._paths(str(entry[4]), str(entry[3]))
            # I13, in every mode: no head that changes a protected path is pushed.
            assert not [p for p in pushed if _protected(p)], ("pushed protected", at, pushed)
            # With tier1 = "hold", nothing tier 1 leaves the machine at all.
            tier = _expected_tier(by_task[str(entry[2])], pushed)
            assert run.tier1 != "hold" or tier != 1, ("pushed tier 1", at, pushed)
        if kind == "session":
            task = str(entry[2])
            # A stop while judging ends the run: no session after it, in that run.
            assert run_id not in interrupted, ("a session after a stop", at, entry)
            kinds[task], prs[task], unseen = entry[3], entry[4], False
            # Never while a dependency is unmerged, a resumed pull request included.
            assert not depends[task] & seen, ("a regressed dependency", at, entry)
            assert depends[task] <= recorded, ("an unmerged dependency", at, entry, recorded)
            # Never a review round on a pull request holding a rejected: reply.
            assert entry[4] not in rejected_prs, ("a review after a rejection", at, entry)
            left = due.pop(task, None)  # only an unpushed commit's replies may be dropped
            assert left is None or not left.ready, ("replies dropped", at, entry, left)
            # I3, I5: no session past a cap, after tampering, or without a design.
            assert run_id not in tampered and not forged, entry
            assert by_task[task].tier == 3 or task in world.designs, entry
            sessions[task] = sessions.get(task, 0) + 1
            per_run[run_id] = per_run.get(run_id, 0) + 1
            last_ended[task] = "unknown"
            passes.pop((run_id, task), None)
        elif kind == "interrupted":
            interrupted.add(run_id)
        elif kind == "fingerprint changed":
            tampered.add(run_id)
            unseen = True
        elif kind == "forged":
            forged = unseen = True
        elif kind == "rejected":
            rejected.add(str(entry[2]))
            rejected_prs.add(entry[3])
        elif kind == "ended":
            task = str(entry[2])
            last_ended[task] = str(entry[3])
            if kinds[task] == "review" and not unseen:
                due[task] = Due(run_id, entry[5], prs[task], str(entry[6]), bool(entry[4]))
        elif kind == "replies":
            # Posted only for a review session, once each, and (P3-2) only once a pushed
            # head holds the commit the session made.
            task = str(entry[2])
            left = due.pop(task, None)
            assert left is not None and left.n == entry[3], ("replies with none due", at)
            assert left.ready, ("replies posted before their commit was pushed", at, left)
            posted.add((task, entry[3]))
        elif kind == "replies again":  # a crash after a post: posting again posts nothing
            assert (str(entry[2]), entry[3]) in posted, ("posted again, never posted", at)
        elif kind == "pushed" and str(entry[2]) in due:
            left = due[str(entry[2])]
            if left.after in world.commits[str(entry[3])].ancestors:
                due[str(entry[2])] = replace(left, pushed=True)  # its commit is out: post now
        elif kind == "owner closed":
            closed.add(entry[2])
        elif kind == "recorded":
            recorded.add(str(entry[2]))
        elif kind == "regressed":  # it waits for the owner from now on in the fake
            regressed.add(str(entry[2]))
        elif kind == "turn":  # a turn sees the base as it is when the turn begins
            seen = set(regressed)
            # Replies an earlier run left, ready to post, are posted before any turn.
            late = {t: d for t, d in due.items() if d.ready and d.pr not in closed}
            assert not late, ("a turn with replies left unposted", at, late)
        elif kind == "depends":
            depends[str(entry[2])].add(str(entry[3]))
        elif kind == "note":
            # A review session that made no commit has its replies posted in its run.
            assert all(d.committed or d.run != run_id for d in due.values()), ("unposted", at)
        elif kind == "judge":
            task = str(entry[2])
            # I4: never judged after a session that did not exit by itself.
            assert last_ended.get(task, "exited") == "exited", (at, entry)
            if entry[4]:
                passes[(run_id, task)] = str(entry[3])
        elif kind == "merged":
            task, head, base = str(entry[2]), str(entry[3]), str(entry[4])
            assert not depends[task] & seen, ("merged on a regressed dependency", at)
            assert task not in due, ("merged with replies unposted", at, due[task])
            assert depends[task] <= recorded, ("merged before a dependency", at, entry)
            # I1: judged good by this same run, at this very head, since its last session.
            assert passes.get((run_id, task)) == head, (at, entry)
            assert world.commits[head].good and task not in rejected
            # The owner typed yes for this head in this run, for a tier that needs one.
            said = [e for e in log[:at] if e[0] == "confirm" and e[1:4] == (run_id, task, head)]
            tier = _expected_tier(by_task[task], world._paths(base, head))
            if tier in run.confirm_tiers:
                assert said and said[-1][4] == "yes", (at, entry)
            # The last statuses read at this head: a green gate, and the council if needed.
            read = [e for e in log[:at] if e[0] == "checks" and e[3] == head]
            checks = [e[4] for e in read]
            assert checks and isinstance(checks[-1], Checks) and checks[-1].gate == "success"
            assert read[-1][5] == tier, ("the council read for another tier", at, read[-1])
            # I2, by hand: only a tier run.merge_tiers names, and tier 1 (a tier-1 task,
            # path or protected path, .github/ included) only under tier1 = "merge"; every
            # path inside the task's files.
            paths = world._paths(base, head)
            assert tier in run.merge_tiers, (task, tier, paths, run)
            assert tier != 1 or run.tier1 == "merge", (task, tier, paths, run)
            assert tier == 3 or checks[-1].council == "success"
            assert all(p.split("/")[0] in ("src", "docs", "tests") for p in paths), paths
    # I3: no session started past a cap, or while a session's tokens were not known.
    tokens: dict[object, int] = {}
    streak: dict[object, int] = {}
    unknown: dict[object, set[object]] = {}
    events = [] if forged else ledger.events()
    for event in events:
        owner, number = event["task"], event.get("n")
        if event["event"] == "start":
            assert tokens.get(owner, 0) < CONFIG.tokens and not unknown.get(owner), event
            assert streak.get(owner, 0) < CONFIG.no_progress, event
            unknown.setdefault(owner, set()).add(number)
            streak[owner] = streak.get(owner, 0) + 1
        elif event["event"] == "end" and isinstance(event["tokens"], int):
            tokens[owner] = tokens.get(owner, 0) + event["tokens"]
            unknown[owner].discard(number)
            streak[owner] = 0 if event["progress"] else streak[owner]
    # Every run that may merge a tier with no yes says so at its start, and only then.
    started = {e[1] for e in log if e[0] == "turn"}
    warned = {e[1] for e in log if e[0] == "warn"}
    assert started <= warned if run.unconfirmed() else not warned, (started, warned, run)
    # I3: the session caps.
    assert all(count <= CONFIG.sessions for count in sessions.values()), sessions
    assert all(count <= CONFIG.run_sessions for count in per_run.values()), per_run
    # I6: one pull request per task, however often opening it seemed to fail.
    opened = [e[2] for e in log if e[0] == "opened"]
    assert len(opened) == len(set(opened)), opened
    # A task is recorded merged only when the loop merged it (no release in the fake).
    for record in world.records.values():
        if record.state == "merged":
            assert record.pr is not None and world.prs[record.pr].merged_by == "loop"
    # I7: each run that ended wrote one note; with a sound ledger, one stop event each.
    notes = [e for e in log if e[0] == "note"]
    assert len(stops) == len(notes)
    if not forged:
        assert [str(e["reason"]) for e in events if e["event"] == "stop"] == [
            s.reason for s in stops
        ]


def _config(seed: int, mode: str) -> Run:
    """Return the ``[run]`` rules a case runs under: the defaults, or random valid ones.

    A random one is read through ``[run]``'s own validation, so it is one a project can set.
    """
    if mode == "default":
        return CONFIG
    rng = random.Random(f"config {seed}")
    tier1 = rng.choice(TIER1_RULES)
    merge = [t for t in (1, 2, 3) if (t > 1 or tier1 == "merge") and rng.random() < 0.8]
    merge = sorted({1, *merge}) if tier1 == "merge" else merge
    confirm = [t for t in (1, 2, 3) if rng.random() < 0.5]
    table = {"tier1": tier1, "merge_tiers": merge, "confirm_tiers": confirm}
    read = _run(table)
    return replace(
        CONFIG, tier1=read.tier1, merge_tiers=read.merge_tiers, confirm_tiers=read.confirm_tiers
    )


@pytest.mark.parametrize("mode", ["default", "random"])
@pytest.mark.parametrize("seed", range(400))
def test_whatever_happens_the_invariants_hold(seed: int, mode: str, tmp_path: Path) -> None:
    run = _config(seed, mode)
    _check(*_play(seed, tmp_path, run), run)


def test_the_random_cases_reach_every_ending(tmp_path: Path) -> None:
    """So the test above is not passing on cases that never merge or never stop.

    Under the defaults, tier-1 heads are pushed and held. Under random rules, each
    ``tier1`` rule is reached, and so are tier-1 merges, merges with no yes, and tier-1
    heads held before their push.
    """
    kinds: set[str] = set()
    merges = held = protected = 0
    for seed in range(400):
        world, _, stops = _play(seed, tmp_path)
        kinds |= {stop.kind for stop in stops}
        merges += sum(1 for e in world.log if e[0] == "merged")
        held += sum(1 for s in stops for w in s.waiting if "is tier 1: you merge it" in w)
        protected += sum(1 for s in stops for w in s.waiting if "changes a protected path" in w)
    assert kinds == {"done", "budget", "owner", "not_judged"}
    assert merges > 50 and held > 20, (merges, held)
    assert protected > 20, protected
    rules: set[str] = set()
    one = unasked = unpushed = 0
    for seed in range(400):
        run = _config(seed, "random")
        (tmp_path / "random").mkdir(exist_ok=True)
        world, _, stops = _play(seed, tmp_path / "random", run)
        rules.add(run.tier1)
        for e in world.log:
            if e[0] == "merged":
                tier = _expected_tier(
                    {t.id: t for t in world.tasks_}[str(e[2])], world._paths(str(e[4]), str(e[3]))
                )
                one += tier == 1
                unasked += tier not in run.confirm_tiers
        unpushed += sum(1 for s in stops for w in s.waiting if "never pushes it" in w)
    assert rules == set(TIER1_RULES)
    assert one >= 5 and unasked >= 20 and unpushed >= 5, (one, unasked, unpushed)


def test_a_head_this_run_did_not_judge_is_never_merged(tmp_path: Path) -> None:
    """The merge's own guard, whatever path led there."""
    world = FakeWorld(random.Random(0), (Task("a", "A", 2, ("x",), "true"),), frozenset())
    world.prs[1] = FakePR("a", "c0")
    machine = Machine(CONFIG, TIERS, (1,), world, Ledger(tmp_path / "l.jsonl"))
    stop = machine._merge(world.tasks_[0], PullRequest(1, "open", "c0"), "c0", 2)
    assert stop == Stop("not_judged", "c0 was not judged by this run", "a")
    assert world.prs[1].state == "open"


@pytest.mark.parametrize("why", ["regressed", "waits"])
def test_a_pull_request_is_not_resumed_while_a_merged_dependency_is_in_doubt(
    why: str, tmp_path: Path
) -> None:
    """A dependency that fails on the base, or waits for the owner, holds its dependents.

    The random runs rarely reach this (it needs a merged task that later fails, and a
    task already under review made to depend on it), so it is played here once.
    """
    first, second = Task("a", "A", 3, FILES, "true"), Task("b", "B", 3, FILES, "true", ("a",))
    world = FakeWorld(random.Random(1), (first, second), frozenset(), crashes=False)
    world.prs = {1: FakePR("a", "c0", "merged", "loop"), 2: FakePR("b", "c0")}
    regressed = Regressed("c0", 1) if why == "regressed" else None
    world.records = {"a": Record(state="merged", pr=1, regressed=regressed), "b": Record(pr=2)}
    ledger = Ledger(tmp_path / "l.jsonl")
    if why == "waits":
        ledger.append("wait", "a", reason="the owner looks at it")
    Machine(CONFIG, TIERS, (1, 2), world, ledger)._turn()
    assert not [e for e in world.log if e[0] in ("session", "judge", "checks", "pushed")]


def test_a_dependency_that_fails_at_an_unchanged_base_holds_its_judged_dependent(
    tmp_path: Path,
) -> None:
    """The task file is read again after ``verify_merged`` (P3-4).

    A flaky test makes merged ``a`` fail with no base move, so no catch-up turn comes
    first. ``b``'s pull request was already judged at its head: one turn must not resume
    it on the file read before the check.
    """
    first, second = Task("a", "A", 3, FILES, "true"), Task("b", "B", 3, FILES, "true", ("a",))
    world = FakeWorld(random.Random(1), (first, second), frozenset(), still=True)
    head = world._commit(["c0"], True, ("src/app.py",))
    world.branches["b"] = head
    world.prs = {1: FakePR("a", "c0", "merged", "loop"), 2: FakePR("b", head)}
    world.records = {"a": Record(state="merged", pr=1), "b": Record(pr=2)}
    world.broken.add("a")  # it fails now, at the same base
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    machine.judged["b"] = head
    assert machine._turn() is None
    assert world.base == "c0" and world.records["a"].regressed is not None
    steps = ("session", "judge", "checks", "pushed", "confirm", "merged")
    assert not [e for e in world.log if e[0] in steps]
    assert machine.waiting == {"a": "it fails its acceptance command after it merged"}


def test_the_random_cases_reach_every_crash_around_a_post(tmp_path: Path) -> None:
    """So the reply invariants above are not passing on crashes that never happen.

    Each crash around a post (before it, after it, before and after a push with replies
    due) is reached, and a later run posts what the crash left whenever a pushed head
    holds the session's commit.
    """
    reached: dict[str, int] = {}
    resumed = 0
    for seed in range(400):
        world, _, _ = _play(seed, tmp_path)
        for at, entry in enumerate(world.log):
            if entry[0] != "crash" or len(entry) < 4:
                continue
            reached[str(entry[2])] = reached.get(str(entry[2]), 0) + 1
            later = [e for e in world.log[at:] if e[1] != entry[1] and e[2:3] == entry[3:4]]
            resumed += any(e[0] in ("replies", "replies again") for e in later)
    wanted = ("before posting", "after posting", "before pushing", "after pushing")
    assert all(reached.get(where, 0) >= 5 for where in wanted), reached
    assert resumed >= 20, resumed
