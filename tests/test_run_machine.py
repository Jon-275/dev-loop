"""The loop's end state over random sessions, reviews and faults (design: ``design-run.md``).

A fake world plays git, the records, the agent and GitHub. Each case runs the loop, and
runs it again after every stop or crash, as an owner would, on the same files. Whatever
happened, the invariants of ``devloop.run.machine`` must hold at the end.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from pathlib import Path

import pytest
from run_fakes import CONFIG, FILES, TIERS, Crash, FakePR, FakeWorld

from devloop.run.api import Checks, PullRequest, Stop
from devloop.run.ledger import Ledger
from devloop.run.machine import Machine
from devloop.task_file import Task
from devloop.task_records import Record, Regressed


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
        tasks.append(Task(f"t{index}", "T", tier, FILES, accept, depends))
    return tuple(tasks)


class _Turns(Machine):
    """The machine, with the start of each turn written to the fake world's log."""

    def _turn(self) -> Stop | None:
        """Log the turn, then take it."""
        assert isinstance(self.world, FakeWorld)
        self.world.log.append(("turn", self.world.run_id))
        return super()._turn()


def _play(seed: int, tmp: Path) -> tuple[FakeWorld, Ledger, list[Stop]]:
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
        machine = _Turns(CONFIG, TIERS, (1, 2), world, Ledger(ledger.path))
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


def _expected_tier(task: Task, paths: Sequence[str]) -> int:
    """Return the tier the fake's change must merge as, worked out by hand for its paths."""
    tier = task.tier
    for path in paths:
        named = path == "tests/test_app.py" and path in task.acceptance
        protected = path.startswith(".github/") or path == "devloop.toml"
        if path.startswith("src/core/") or protected or named:
            tier = 1
        elif not path.startswith("docs/"):
            tier = min(tier, 2)
    return tier


def _check(world: FakeWorld, ledger: Ledger, stops: list[Stop]) -> None:
    """Assert every invariant against what happened."""
    log = world.log
    by_task = {t.id: t for t in world.tasks_}
    polls = -(-CONFIG.review_wait_minutes * 60 // CONFIG.poll_seconds)
    sessions: dict[str, int] = {}
    per_run: dict[int, int] = {}
    last_ended: dict[str, str] = {}
    passes: dict[tuple[int, str], str] = {}  # (run, task) -> the head this run judged good
    rejected: set[str] = set()
    rejected_prs: set[object] = set()
    depends = {t.id: set(t.depends_on) for t in world.initial}
    recorded: set[str] = set()  # tasks recorded merged
    regressed: set[str] = set()  # merged tasks that fail on the base (never cleared here)
    seen: set[str] = set()  # those that already failed when the current turn began
    kinds: dict[str, object] = {}  # the kind of each task's last session
    due: dict[str, tuple[int, bool]] = {}  # replies to post: (run, a commit still unpushed)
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
            # I13: nothing tier 1 leaves the machine, a protected path included.
            pushed = world._paths(str(entry[4]), str(entry[3]))
            assert _expected_tier(by_task[str(entry[2])], pushed) != 1, ("pushed", at, pushed)
        if kind == "session":
            task = str(entry[2])
            kinds[task], unseen = entry[3], False
            # Never while a dependency is unmerged, a resumed pull request included.
            assert not depends[task] & seen, ("a regressed dependency", at, entry)
            assert depends[task] <= recorded, ("an unmerged dependency", at, entry, recorded)
            # Never a review round on a pull request holding a rejected: reply.
            assert entry[4] not in rejected_prs, ("a review after a rejection", at, entry)
            left = due.pop(task, None)  # an unpushed commit's replies may be dropped
            assert not left or left[1] or left[0] != run_id, ("replies never posted", at)
            # I3, I5: no session past a cap, after tampering, or without a design.
            assert run_id not in tampered and not forged, entry
            assert by_task[task].tier == 3 or task in world.designs, entry
            sessions[task] = sessions.get(task, 0) + 1
            per_run[run_id] = per_run.get(run_id, 0) + 1
            last_ended[task] = "unknown"
            passes.pop((run_id, task), None)
        elif kind == "fingerprint changed":
            tampered.add(run_id)
            unseen = True
        elif kind == "forged":
            forged = unseen = True
        elif kind == "rejected":
            rejected.add(str(entry[2]))
            rejected_prs.add(entry[3])
        elif kind == "ended":
            last_ended[str(entry[2])] = str(entry[3])
            if kinds[str(entry[2])] == "review" and not unseen:
                due[str(entry[2])] = (run_id, bool(entry[4]))
        elif kind == "replies":
            # Posted only for a review session, once each.
            assert due.pop(str(entry[2]), None) is not None, ("replies with none due", at)
        elif kind == "pushed" and str(entry[2]) in due:
            due[str(entry[2])] = (due[str(entry[2])][0], False)  # its commit is out: post now
        elif kind == "recorded":
            recorded.add(str(entry[2]))
        elif kind == "regressed":  # it waits for the owner from now on in the fake
            regressed.add(str(entry[2]))
        elif kind == "turn":  # a turn sees the base as it is when the turn begins
            seen = set(regressed)
        elif kind == "depends":
            depends[str(entry[2])].add(str(entry[3]))
        elif kind == "crash":
            due = {task: left for task, left in due.items() if left[0] != run_id}
        elif kind == "note":
            # A review session that made no commit has its replies posted in its run.
            assert all(made or ran != run_id for ran, made in due.values()), ("unposted", at, due)
        elif kind == "judge":
            task = str(entry[2])
            # I4: never judged after a session that did not exit by itself.
            assert last_ended.get(task, "exited") == "exited", (at, entry)
            if entry[4]:
                passes[(run_id, task)] = str(entry[3])
        elif kind == "merged":
            task, head, base = str(entry[2]), str(entry[3]), str(entry[4])
            assert not depends[task] & seen, ("merged on a regressed dependency", at)
            assert depends[task] <= recorded, ("merged before a dependency", at, entry)
            # I1: judged good by this same run, at this very head, since its last session.
            assert passes.get((run_id, task)) == head, (at, entry)
            assert world.commits[head].good and task not in rejected
            # The owner typed yes for this head in this run.
            said = [e for e in log[:at] if e[0] == "confirm" and e[1:4] == (run_id, task, head)]
            assert said and said[-1][4] == "yes", (at, entry)
            # The last statuses read at this head: a green gate, and the council if needed.
            checks = [e[4] for e in log[:at] if e[0] == "checks" and e[3] == head]
            assert checks and isinstance(checks[-1], Checks) and checks[-1].gate == "success"
            # I2, by hand: never a tier-1 change; every path inside the task's files.
            paths = world._paths(base, head)
            tier = _expected_tier(by_task[task], paths)
            assert tier in (2, 3), (task, tier, paths)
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


@pytest.mark.parametrize("seed", range(400))
def test_whatever_happens_the_invariants_hold(seed: int, tmp_path: Path) -> None:
    _check(*_play(seed, tmp_path))


def test_the_random_cases_reach_every_ending(tmp_path: Path) -> None:
    """So the test above is not passing on cases that never merge or never stop."""
    kinds: set[str] = set()
    merges = 0
    for seed in range(400):
        world, _, stops = _play(seed, tmp_path)
        kinds |= {stop.kind for stop in stops}
        merges += sum(1 for e in world.log if e[0] == "merged")
    assert kinds == {"done", "budget", "owner", "not_judged"}
    assert merges > 50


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
