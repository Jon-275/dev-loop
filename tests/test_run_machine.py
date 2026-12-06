"""The loop's end state over random sessions, reviews and faults (design: ``design-run.md``).

A fake world plays git, the records, the agent and GitHub. Each case runs the loop, and
runs it again after every stop or crash, as an owner would, on the same files. Whatever
happened, the invariants of ``devloop.run.machine`` must hold at the end.
"""

from __future__ import annotations

import random
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import pytest
from run_fakes import CONFIG, FILES, TIERS, Crash, FakePR, FakeWorld

from devloop.config import Run
from devloop.config.run import TIER1_RULES, _run
from devloop.run.api import Answer, Checks, PullRequest, Status, Stop, WorldError
from devloop.run.ledger import Ledger
from devloop.run.machine import Machine
from devloop.task_file import Task
from devloop.task_records import Record, Regressed, TaskFile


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


#: What the loop does to a task: none of it while the owner has the task blocked (B1).
STEPS = (
    "judge",
    "session",
    "caught up",
    "pushed",
    "opened",
    "replies",
    "replies again",
    "confirm",
    "merged",
)
#: Where the loop reads a task's record again, after a long wait (``Machine._halted``).
SITES = ("_judge", "_session", "_post", "_build", "_review", "_decide", "_wait", "_merge")


class _Turns(Machine):
    """The machine, with each turn and each re-check that stopped a task in the log.

    A turn's entry counts the tasks blocked in their record with an open pull request.
    """

    def _turn(self) -> Stop | None:
        """Log the turn, then take it."""
        world = self.world
        assert isinstance(world, FakeWorld)
        held = sum(1 for t, r in world.records.items() if r.state == "blocked" and world._open(t))
        world.log.append(("turn", world.run_id, held))
        return super()._turn()

    def _halted(self, task: Task, trusted: str) -> bool:
        """Log which re-check found the task blocked."""
        assert isinstance(self.world, FakeWorld)
        halted = super()._halted(task, trusted)
        if halted:
            site = sys._getframe(1).f_code.co_name
            self.world.log.append(("halted", self.world.run_id, task.id, site))
        return halted


def _play(seed: int, tmp: Path, run: Run = CONFIG) -> tuple[FakeWorld, Ledger, list[Stop]]:
    """Run the loop on one random world, again after each stop or crash, up to 12 times.

    In odd seeds the owner blocks tasks by hand, between runs and during them; the even
    ones keep the endings that blocks would starve (every task merged, above all).
    """
    rng = random.Random(seed)
    tasks = _tasks(rng)
    designs = frozenset(t.id for t in tasks if rng.random() < 0.9)
    ledger = Ledger(tmp / f"{seed}.jsonl")
    block_rng = random.Random(f"block {seed}")
    blocks = seed % 2 == 1
    world = FakeWorld(rng, tasks, designs, ledger=ledger.path, blocks=blocks, block_rng=block_rng)
    stops: list[Stop] = []
    for run_id in range(12):
        world.run_id = run_id
        if run_id:
            world.depend()
            world.owner_blocks(between=True)
        machine = _Turns(run, TIERS, (1, 2), world, Ledger(ledger.path))
        try:
            stops.append(machine.loop())
        except Crash:
            continue
        if not any(e[0] == "forged" for e in world.log):
            # Every stop names every task that waits for the owner, from the ledger too.
            # A wait that holds replies says so after its reason (Machine._said).
            waits = {f"{t}: {why}" for t, why in Ledger(ledger.path).waiting().items()}
            listed = {w.split("; its session ")[0] for w in stops[-1].waiting}
            assert waits <= listed, (waits, stops[-1])
        if stops[-1].reason.startswith("nothing more can be done"):
            # B5: the stop names every task the owner blocked.
            held = [t for t, r in world.records.items() if r.state == "blocked"]
            assert all(f"{t} is blocked" in stops[-1].reason for t in held), (held, stops[-1])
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
    ending: str | None = None  # a review session just ended, its ``end`` event not yet due
    tampered: set[int] = set()  # runs after a fingerprint change, or a forged ledger
    forged = False
    reads = 0
    confirmed: set[tuple[object, ...]] = set()
    blocked_now: dict[str, object] = {}  # each task blocked now, with its pushes and PRs then
    # Each blocked task, with the status reads of its pull request still allowed: none
    # after a block, but the one look that finds a block made during a poll's wait.
    looks: dict[str, int] = {}
    for at, entry in enumerate(log):
        kind, run_id = entry[0], _int(entry[1])
        # B1: nothing is done to a task while the owner has it blocked.
        assert kind not in STEPS or entry[2] not in blocked_now, ("blocked", at, entry)
        # A crash in the calls between a session's end and its ``end`` event (the
        # fingerprint, then the head), read from the fake's own log, leaves its replies
        # nowhere: none are due. Any other entry means those calls are past.
        if kind == "crash" and ending is not None and entry[2] in ("fingerprint", "head"):
            del due[ending]
        if kind not in ("ended", "base moved", "owner blocked"):
            ending = None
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
                ending = task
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
        elif kind == "owner blocked":
            blocked_now[str(entry[2])] = entry[5]
            looks[str(entry[2])] = 1 if entry[3] == "wait" else 0
            # B2: a pass judged before the block does not carry over.
            passes = {key: head for key, head in passes.items() if key[1] != entry[2]}
        elif kind == "owner unblocked":
            del blocked_now[str(entry[2])]
            looks.pop(str(entry[2]), None)
        elif kind == "checks":
            # A block ends the status wait at the next look: no more reads in this run.
            pr_task = world.prs[_int(entry[2])].task
            assert looks.get(pr_task, 1) > 0, ("statuses read for a blocked task", at, entry)
            if pr_task in looks:
                looks[pr_task] -= 1
        elif kind == "turn":  # a turn sees the base as it is when the turn begins
            looks = dict.fromkeys(looks, 0)
            seen = set(regressed)
            # Replies an earlier run left, ready to post, are posted before any turn, but
            # those of a blocked task wait in the ledger until it is unblocked (B6).
            late = {
                t: d
                for t, d in due.items()
                if d.ready and d.pr not in closed and t not in blocked_now
            }
            assert not late, ("a turn with replies left unposted", at, late)
        elif kind == "depends":
            depends[str(entry[2])].add(str(entry[3]))
        elif kind == "note":
            # A review session that made no commit has its replies posted in its run.
            unposted = [t for t, d in due.items() if not d.committed and d.run == run_id]
            assert set(unposted) <= set(blocked_now), ("unposted", at, unposted)
            # A task blocked while its checks stayed pending is left aside, not a run stop.
            unfinished = "did not finish within" in str(entry[3])
            assert not unfinished or entry[2] not in blocked_now, ("stopped on blocked", at)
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
    # End state: a task still blocked has the push and pull requests it had when blocked;
    # only the owner may have closed or merged one meanwhile.
    for task, then in blocked_now.items():
        assert isinstance(then, tuple)
        remote, prs_then = then
        assert world.remote.get(task) == remote, ("pushed while blocked", task, remote)
        for number, state, head in prs_then:
            fake = world.prs[number]
            assert fake.head == head, ("a blocked task's pull request moved", task, number)
            assert fake.state == state or number in closed, ("changed while blocked", task)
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
    warned = {e[1] for e in log if e[0] == "warn" and "merge with no typed yes" in str(e[2])}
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
    # Every task merged is rare (about one seed in 200): play on past 400 until it ends so.
    for seed in range(400, 2000):
        if "done" in kinds:
            break
        kinds |= {stop.kind for stop in _play(seed, tmp_path / "more")[2]}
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


def test_the_random_cases_reach_every_block(tmp_path: Path) -> None:
    """So B1 above is not passing on blocks that never meet an open pull request.

    Turns begin with a blocked task whose pull request is open, the owner blocks a task
    with an open pull request in the middle of a run, and each re-check finds a block.
    """
    turns = mid = 0
    sites: Counter[str] = Counter()
    for seed in range(400):
        world, _, _ = _play(seed, tmp_path)
        turns += sum(1 for e in world.log if e[0] == "turn" and e[2])
        mid += sum(1 for e in world.log if e[0] == "owner blocked" and e[3] != "between" and e[4])
        sites.update(str(e[3]) for e in world.log if e[0] == "halted")
    assert turns >= 50 and mid >= 30, (turns, mid)
    assert all(sites[site] >= 5 for site in SITES), sites


class _Green(FakeWorld):
    """The fake with no chance in its checks or its confirm: ``gate``, then the owner's yes."""

    gate: Status = "success"
    answer: Answer = "yes"

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Return ``gate`` and a passing council, and block now if told to."""
        self._tick("checks")
        checks = Checks(self.gate, "success")
        self.log.append(("checks", self.run_id, pr.number, head, checks, tier))
        self.owner_blocks(False, self.prs[pr.number].task, "checks")
        return checks

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Answer ``answer``, and block now if told to."""
        self._tick("confirm")
        self.log.append(("confirm", self.run_id, task.id, head, self.answer))
        self.owner_blocks(False, task.id, "confirm")
        return self.answer


def _ready(
    tmp_path: Path, record: Record, pr: bool = True, judged: bool = True
) -> tuple[_Green, Machine, str]:
    """Return a world where task ``a`` has a passing head, and the machine that runs it.

    With ``pr``, its pull request is open at that head; with ``judged``, this process has
    already judged the head a pass. Unblocked, one turn merges it.
    """
    world = _Green(random.Random(1), (Task("a", "A", 3, FILES, "true"),), frozenset(), still=True)
    head = world._commit(["c0"], True, ("docs/a.md",))
    world.branches["a"] = head
    if pr:
        world.remote["a"] = head
        world.prs = {1: FakePR("a", head)}
    world.records = {"a": record}
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    if judged:
        machine.judged["a"] = head
    return world, machine, head


def _steps(world: FakeWorld, task: str = "a") -> list[tuple[object, ...]]:
    """Return what the loop did to ``task``: the B1 steps, and statuses read for its PR."""
    return [e for e in world.log if (e[0] in STEPS and e[2] == task) or e[0] == "checks"]


def test_unblocked_the_ready_world_merges(tmp_path: Path) -> None:
    """So the tests below stop a merge that would happen, not one that never would."""
    world, machine, head = _ready(tmp_path, Record(pr=1))
    assert machine._turn() is None
    assert world.prs[1].state == "merged" and world.records["a"].state == "merged"


@pytest.mark.parametrize("judged", [True, False])
def test_a_blocked_task_with_an_open_pull_request_is_left_as_it_is(
    judged: bool, tmp_path: Path
) -> None:
    """The open-PR loop skips a blocked record (#220 sent it to review, and to a merge).

    Judged by this process before the block, it was merged; not judged, the real judge
    says "not run" and a review session started, turn after turn.
    """
    world, machine, head = _ready(tmp_path, Record(state="blocked", pr=1), judged=judged)
    stop = machine._turn()
    assert _steps(world) == []
    assert world.prs[1] == FakePR("a", head) and "a" not in machine.judged
    assert stop is not None and stop.kind == "owner"
    assert "a is blocked in its record" in stop.reason and "#1" in stop.reason


def test_a_blocked_task_holds_its_dependents_and_the_others_go_on(tmp_path: Path) -> None:
    """B3 and B4: ``b`` waits for blocked ``a``; independent ``c`` gets its session."""
    tasks = (
        Task("a", "A", 3, FILES, "true"),
        Task("b", "B", 3, FILES, "true", ("a",)),
        Task("c", "C", 3, FILES, "true"),
    )
    world = FakeWorld(random.Random(1), tasks, frozenset(), still=True)
    head = world._commit(["c0"], True, ("docs/a.md",))
    world.branches = {"a": head, "b": head}
    world.remote = {"a": head, "b": head}
    world.prs = {1: FakePR("a", head), 2: FakePR("b", head)}
    world.records = {"a": Record(state="blocked", pr=1), "b": Record(pr=2)}
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    machine.judged["b"] = head
    assert machine._turn() is None
    assert _steps(world, "a") == [] and _steps(world, "b") == []
    assert [e[:4] for e in world.log if e[0] == "session"] == [("session", 0, "c", "build")]


def test_a_task_blocked_during_the_confirm_is_not_merged(tmp_path: Path) -> None:
    """The owner types yes, then blocks it: the ``_merge`` re-check stops the merge."""
    world, machine, head = _ready(tmp_path, Record(pr=1))
    world.block_after = "confirm"
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == ["checks", "confirm"]
    assert world.prs[1] == FakePR("a", head) and "a" not in machine.judged
    warned = [str(e[2]) for e in world.log if e[0] == "warn"]
    assert warned == ["a is blocked in its record: nothing more is done on it; #1 is left as it is"]


@pytest.mark.parametrize("answer", ["no", "no terminal"])
def test_a_task_blocked_during_the_confirm_then_refused_gets_no_wait(
    answer: Answer, tmp_path: Path
) -> None:
    """The record is read before the answer: a "no" writes no wait, a stop asks nothing.

    A wait in the ledger would outlast the block: unblocking alone would not resume it.
    """
    world, machine, head = _ready(tmp_path, Record(pr=1))
    world.block_after, world.answer = "confirm", answer
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == ["checks", "confirm"]
    assert machine.ledger.events() == [] and machine.waiting == {}
    assert world.prs[1] == FakePR("a", head)


POLLS = -(-CONFIG.review_wait_minutes * 60 // CONFIG.poll_seconds)


@pytest.mark.parametrize("gate", ["failure", "success", "pending"])
def test_a_task_blocked_during_the_wait_for_checks_goes_no_further(
    gate: Status, tmp_path: Path
) -> None:
    """A failing gate starts no review session (``_session``); a green one asks nothing.

    The green gate is the ``_decide`` re-check: without it the owner was asked to
    confirm, and a tier or council hold was written to the ledger for a blocked task.
    A pending gate is followed by a read of the record, so the task is left aside at
    once, saying so: it used to be polled for all of ``run.review_wait_minutes``.
    """
    world, machine, head = _ready(tmp_path, Record(pr=1))
    world.block_after, world.gate = "checks", gate
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == ["checks"]
    assert not [e for e in world.log if e[0] == "wait"]
    assert world.prs[1] == FakePR("a", head) and "a" not in machine.judged
    assert [e["event"] for e in machine.ledger.events()] == []
    warned = [str(e[2]) for e in world.log if e[0] == "warn"]
    blocked = "a is blocked in its record: nothing more is done on it; #1 is left as it is"
    unfinished = "#1's reviewers had not finished: a is judged again once unblocked"
    assert warned == ([blocked, unfinished] if gate == "pending" else [blocked])


def test_checks_that_stay_pending_on_a_task_not_blocked_stop_the_run_not_judged(
    tmp_path: Path,
) -> None:
    """Not judged is never fine: unblocked, a wait that runs out still stops the run."""
    world, machine, head = _ready(tmp_path, Record(pr=1))
    world.gate = "pending"
    stop = machine._turn()
    assert stop == Stop("not_judged", "the reviewers of #1 did not finish within 3 minutes", "a")
    assert [e[0] for e in _steps(world)] == ["checks"] * POLLS
    assert world.prs[1] == FakePR("a", head)


def test_a_task_blocked_during_a_poll_wait_is_set_aside_at_the_next_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner blocks it while the loop waits between two looks: one more look, no more."""
    world, machine, head = _ready(tmp_path, Record(pr=1))
    world.gate = "pending"
    real = world.wait

    def wait(seconds: float) -> None:
        """Wait as the fake does; the owner blocks ``a`` during the first wait."""
        real(seconds)
        if world.records["a"].state != "blocked":
            world._block("a", "wait")

    monkeypatch.setattr(world, "wait", wait)
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == ["checks", "checks"]
    assert len([e for e in world.log if e[0] == "wait"]) == 1
    warned = [str(e[2]) for e in world.log if e[0] == "warn"]
    assert warned == [
        "a is blocked in its record: nothing more is done on it; #1 is left as it is",
        "#1's reviewers had not finished: a is judged again once unblocked",
    ]
    assert machine.ledger.events() == [] and world.prs[1] == FakePR("a", head)


class _BlockedOnce(_Green):
    """Statuses stay pending; the first record read after them says blocked, later ones not."""

    gate: Status = "pending"
    armed: bool = False
    fired: bool = False

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Return pending, and arm the next record read."""
        self.armed = True
        return super().checks(pr, head, tier)

    def tasks(self, trusted: str) -> TaskFile:
        """Return ``a`` blocked at the first read after the statuses; unblocked after."""
        file = super().tasks(trusted)
        if self.armed and not self.fired:
            self.fired = True
            records = {**file.records, "a": replace(file.record("a"), state="blocked")}
            return TaskFile(file.tasks, records, file.elsewhere)
        return file


def test_one_record_read_decides_a_blocked_wait(tmp_path: Path) -> None:
    """The read that found the block is the one acted on (invariant 2).

    A second read, seeing the task unblocked, would report a wait that ran out, which
    did not happen.
    """
    world = _BlockedOnce(
        random.Random(1), (Task("a", "A", 3, FILES, "true"),), frozenset(), still=True
    )
    head = world._commit(["c0"], True, ("docs/a.md",))
    world.branches["a"] = world.remote["a"] = head
    world.prs = {1: FakePR("a", head)}
    world.records = {"a": Record(pr=1)}
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    machine.judged["a"] = head
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == ["checks"]
    unfinished = "#1's reviewers had not finished: a is judged again once unblocked"
    assert [str(e[2]) for e in world.log if e[0] == "warn"][-1] == unfinished


class _Unreadable(_Green):
    """Statuses stay pending; the first read of the task records after them fails."""

    gate: Status = "pending"
    unreadable: bool = False

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Return pending, and break the next record read."""
        self.unreadable = True
        return super().checks(pr, head, tier)

    def tasks(self, trusted: str) -> TaskFile:
        """Raise WorldError once, at the first read after the statuses; then read again."""
        if self.unreadable:
            self.unreadable = False
            raise WorldError("the task records cannot be read")
        return super().tasks(trusted)


def test_a_record_that_cannot_be_read_after_a_pending_wait_stops_the_run_not_judged(
    tmp_path: Path,
) -> None:
    """A failed read after a pending poll is never "not blocked" nor "left aside"."""
    world = _Unreadable(
        random.Random(1), (Task("a", "A", 3, FILES, "true"),), frozenset(), still=True
    )
    head = world._commit(["c0"], True, ("docs/a.md",))
    world.branches["a"] = world.remote["a"] = head
    world.prs = {1: FakePR("a", head)}
    world.records = {"a": Record(pr=1)}
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    machine.judged["a"] = head
    stop = machine.loop()
    assert stop.kind == "not_judged"
    assert stop.reason == "not judged: the task records cannot be read", stop
    assert [e[0] for e in _steps(world)] == ["checks"]  # the read after the first poll
    assert world.prs[1] == FakePR("a", head)


def test_a_task_blocked_during_the_judge_is_not_pushed(tmp_path: Path) -> None:
    """The judge passes its new head, then the owner blocks it: nothing is pushed or opened.

    Chosen by ``_build``, it is the re-check between the judge and ``_review``.
    """
    world, machine, head = _ready(tmp_path, Record(), pr=False, judged=False)
    world.block_after = "judge"
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == ["judge"]
    assert "a" not in world.remote and world.prs == {} and "a" not in machine.judged


def test_a_task_blocked_during_its_review_judge_is_not_pushed(tmp_path: Path) -> None:
    """Its open PR is at an older head: ``_review`` judges the new one, then pushes nothing."""
    world, machine, old = _ready(tmp_path, Record(pr=1), judged=False)
    head = world.branches["a"] = world._commit([old], True, ("docs/a.md",))
    world.block_after = "judge"
    assert machine._turn() is None
    assert [e[:4] for e in _steps(world)] == [("judge", 0, "a", head)]
    assert world.remote["a"] == old and world.prs[1] == FakePR("a", old)


def test_the_replies_of_a_blocked_task_wait_until_it_is_unblocked(tmp_path: Path) -> None:
    """B6: ``_resume`` posts nothing for a blocked task and keeps the replies; then once."""
    world, machine, head = _ready(tmp_path, Record(state="blocked", pr=1), judged=False)
    threads = {"1/a/1": ""}  # a ledger with no last comment: none is known
    world.handed[("a", 1)] = threads
    machine.ledger.append("start", "a", n=1, kind="review")
    replies = {"pr": 1, "threads": sorted(threads), "after": head, "committed": False}
    end = {"ended": "exited", "tokens": 100, "progress": False, "replies": replies}
    machine.ledger.append("end", "a", n=1, **end)
    machine._resume()
    assert [e for e in world.log if str(e[0]).startswith("replies")] == []
    assert machine.ledger.unposted("a") is not None
    world.records["a"] = Record(pr=1)  # the owner unblocks it
    Machine(CONFIG, TIERS, (1, 2), world, Ledger(machine.ledger.path))._resume()
    assert [e for e in world.log if str(e[0]).startswith("replies")] == [("replies", 0, "a", 1)]
    assert Ledger(machine.ledger.path).unposted("a") is None


def test_a_task_blocked_after_its_build_session_is_not_judged(tmp_path: Path) -> None:
    """The session commits and exits, then the owner blocks it: ``_judge`` judges nothing."""
    world, machine, _ = _ready(tmp_path, Record(), pr=False, judged=False)
    world.branches.clear()
    world.rng = random.Random(3)  # a session that exits with a commit inside its files
    world.block_after = "session"
    assert machine._turn() is None
    ended = [e for e in world.log if e[0] == "ended"]
    assert len(ended) == 1 and ended[0][3:5] == ("exited", True), ended  # a head to judge
    assert world.commits[str(ended[0][6])].paths == ("src/app.py",)
    assert [e[0] for e in _steps(world)] == ["session"]


class _Moved(_Green):
    """During the confirm the base moves to one whose task file no longer has task ``a``."""

    dropped: str = ""

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Answer yes; meanwhile somebody else's merge removes the task from the base."""
        answer = super().confirm(task, pr, head, tier, paths)
        self.base = self.dropped = self._commit([self.base], False, ("tasks.toml",))
        return answer

    def tasks(self, trusted: str) -> TaskFile:
        """Return the task file at ``trusted``: empty at the base that dropped the task."""
        file = super().tasks(trusted)
        return TaskFile((), {}) if trusted == self.dropped else file


def test_a_task_gone_from_the_base_during_the_confirm_stops_the_run_not_judged(
    tmp_path: Path,
) -> None:
    """The ``_merge`` re-check reads the new base: a task it lacks is not merged, said plainly."""
    world = _Moved(random.Random(1), (Task("a", "A", 3, FILES, "true"),), frozenset(), still=True)
    head = world._commit(["c0"], True, ("docs/a.md",))
    world.branches["a"] = world.remote["a"] = head
    world.prs = {1: FakePR("a", head)}
    world.records = {"a": Record(pr=1)}
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    machine.judged["a"] = head
    stop = machine.loop()
    assert stop.kind == "not_judged", stop
    assert (
        stop.reason == f"not judged: a is not in the task file at {world.dropped}: it is not merged"
    )
    assert world.prs[1] == FakePR("a", head) and "a" not in machine.judged


class _Gone(FakeWorld):
    """At the end of the judge the owner blocks the task, and its PR is merged or closed."""

    ends: Literal["open", "merged", "closed"] = "merged"

    def judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Judge, then block the task and end its pull request elsewhere."""
        verdict = super().judge(task, trusted, head)
        self.records[task.id] = replace(self.records.get(task.id, Record()), state="blocked")
        self.prs[1].state = self.ends
        return verdict


@pytest.mark.parametrize("session", [False, True])
@pytest.mark.parametrize("ends", ["merged", "closed"])
def test_a_task_blocked_during_its_first_judge_gets_no_wait(
    ends: Literal["merged", "closed"], session: bool, tmp_path: Path
) -> None:
    """``_build`` reads the record before ``_review`` looks at the PR: no wait for a blocked task.

    The PR was opened but never recorded (a crash), so ``_build`` chooses the task. The
    judge comes at once, on the head it has, or after a build session made one.
    """
    world = _Gone(random.Random(1), (Task("a", "A", 3, FILES, "true"),), frozenset(), still=True)
    world.ends = ends
    head = world._commit(["c0"], True, ("docs/a.md",))
    world.remote["a"] = head
    world.prs = {1: FakePR("a", head)}
    if session:
        world.rng = random.Random(3)  # a session that exits with a commit inside its files
    else:
        world.branches["a"] = head
    machine = Machine(CONFIG, TIERS, (1, 2), world, Ledger(tmp_path / "l.jsonl"))
    assert machine._turn() is None
    assert [e[0] for e in _steps(world)] == (["session", "judge"] if session else ["judge"])
    assert [e["event"] for e in machine.ledger.events()] == (["start", "end"] if session else [])
    assert machine.waiting == {}


def test_a_task_blocked_again_after_an_unblock_is_said_again(tmp_path: Path) -> None:
    """``told`` is cleared when a re-check finds the task unblocked, so no yes is lost unsaid."""
    world, machine, head = _ready(tmp_path, Record(state="blocked", pr=1))
    world.handed[("a", 1)] = {"1/a/1": ""}  # a ledger with no last comment: none is known
    machine.ledger.append("start", "a", n=1, kind="review")
    replies = {"pr": 1, "threads": ["1/a/1"], "after": head, "committed": False}
    end = {"ended": "exited", "tokens": 100, "progress": False, "replies": replies}
    machine.ledger.append("end", "a", n=1, **end)
    machine._resume()
    world.records["a"] = Record(pr=1)  # the owner unblocks it, and blocks it at the confirm
    world.block_after = "confirm"
    assert machine._turn() is None
    said = "a is blocked in its record: nothing more is done on it; #1 is left as it is"
    assert [e[0] for e in world.log if e[0] in ("warn", "replies", "confirm")] == [
        "warn",
        "replies",
        "confirm",
        "warn",
    ]
    assert [e[2] for e in world.log if e[0] == "warn"] == [said, said]
    assert world.prs[1].state == "open"


def test_a_blocked_task_that_also_waits_is_named_once(tmp_path: Path) -> None:
    """The stop names it once, with its wait and its block."""
    world, machine, _ = _ready(tmp_path, Record(state="blocked", pr=1), judged=False)
    machine.ledger.append("wait", "a", reason="#1 was closed")
    stop = machine._turn()
    assert stop is not None and stop.reason == (
        "nothing more can be done: a waits for you: #1 was closed, "
        "and a is blocked in its record, and #1 is left as it is"
    )
