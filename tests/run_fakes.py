"""A fake :class:`devloop.run.api.World`: git, the records, the agent and GitHub in memory.

One random source drives it: sessions that end every way, commits that pass or fail,
crashes, GitHub's faults, a base that moves between any two calls, a session that sets
a git hook or forges the run ledger. A second one plays the owner, who blocks a task by
hand in its record, between runs or at the end of a long wait. Everything that happens
is kept in ``log``, which the loop's tests check their invariants against.
"""

from __future__ import annotations

import random
import signal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from devloop.config import Run
from devloop.run.api import (
    Answer,
    Changes,
    Checks,
    Ended,
    PullRequest,
    SessionOutcome,
    Status,
    Stop,
    WorldError,
)
from devloop.run.judge import Interrupted
from devloop.run.ledger import Ledger
from devloop.task_file import Task
from devloop.task_records import Record, Regressed, TaskFile

TIERS: dict[int, tuple[str, ...]] = {1: ("src/core/*",), 3: ("docs/*",)}
#: What a session changes: mostly ordinary files, now and then a tier-1 one.
PATHS = (
    ("src/app.py",) * 6
    + ("docs/a.md",) * 3
    + ("tests/test_app.py", "src/core/x.py", "devloop.toml", "lib/util.py")
    + (".github/workflows/ci.yml",)
)
CONFIG = Run(sessions=3, tokens=600, no_progress=2, run_sessions=4, review_wait_minutes=3)
FILES = ("src/*", "docs/*", "tests/*")


class Crash(BaseException):
    """The harness died here: nothing after this point of the run happens."""


@dataclass
class Commit:
    """A fake commit: its ancestors (itself included), whether it passes, what it changes."""

    ancestors: frozenset[str]
    good: bool
    paths: tuple[str, ...]


@dataclass
class FakePR:
    """A fake pull request on the fake GitHub."""

    task: str
    head: str
    state: Literal["open", "merged", "closed"] = "open"
    merged_by: str = ""


@dataclass
class FakeWorld:
    """Git, the records, the agent and GitHub, driven by one random source."""

    rng: random.Random
    tasks_: tuple[Task, ...]
    designs: frozenset[str]
    commits: dict[str, Commit] = field(default_factory=dict)
    base: str = "c0"
    branches: dict[str, str] = field(default_factory=dict)
    records: dict[str, Record] = field(default_factory=dict)
    prs: dict[int, FakePR] = field(default_factory=dict)
    remote: dict[str, str] = field(default_factory=dict)
    #: Everything that happened, in order: what the invariants are checked against.
    log: list[tuple[object, ...]] = field(default_factory=list)
    run_id: int = 0
    calls: int = 0
    crashes: bool = True
    #: The ledger file, which a hostile session now and then writes to.
    ledger: Path | None = None
    #: How often a session changed the clone's git settings.
    settings: int = 0
    #: Pull requests with a ``rejected:`` reply on GitHub, and those whose gate never ends.
    rejected_prs: set[int] = field(default_factory=set)
    stuck: set[int] = field(default_factory=set)
    #: Merged tasks that fail on the base since somebody else's merge moved it.
    broken: set[str] = field(default_factory=set)
    #: Per review session (task, number): whether its replies reject a finding.
    verdicts: dict[tuple[str, int], bool] = field(default_factory=dict)
    #: The threads each review session was handed, and the sessions whose replies are posted.
    handed: dict[tuple[str, int], dict[str, str]] = field(default_factory=dict)
    posted: set[tuple[str, int]] = field(default_factory=set)
    #: No chance at all: no crash, no fault, the base never moves unless a test moves it.
    still: bool = False
    #: The owner blocks and unblocks tasks now and then, drawn from ``block_rng`` only.
    blocks: bool = False
    block_rng: random.Random = field(default_factory=lambda: random.Random(0))
    #: A call at whose end the owner blocks the task at hand, once, whatever ``still`` says.
    block_after: str | None = None
    #: Each task the owner blocked, with the state its record had before.
    unblocked: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Start with one base commit, and keep the tasks as they were at the start."""
        self.commits["c0"] = Commit(frozenset({"c0"}), False, ())
        self.initial = self.tasks_

    def _tick(self, name: str) -> None:
        """Count a call; crash now and then; refuse to run for ever."""
        self.calls += 1
        assert self.calls < 20_000, "the loop did not end"
        if self.still:
            return
        if self.crashes and self.rng.random() < 0.01:
            self.log.append(("crash", self.run_id, name))
            raise Crash(name)
        if name in ("trusted", "checks", "find_pr") and self.rng.random() < 0.01:
            raise WorldError(f"{name} failed")
        if name != "merge" and self.rng.random() < 0.01:  # somebody else merged to the base
            self.base = self._commit([self.base], False, ("README.md",))
            self.log.append(("base moved", self.run_id, self.base))

    def _break(self) -> None:
        """Now and then let somebody else's merge make a merged task fail on the base.

        Mostly one that a task with an open pull request depends on, so the loop meets
        the regression in the middle of that task's review.
        """
        if self.still:
            return
        opened = {pr.task for pr in self.prs.values() if pr.state == "open"}
        needed = {d for t in self.tasks_ if t.id in opened for d in t.depends_on}
        merged = {t for t, r in self.records.items() if r.state == "merged"} - self.broken
        candidates = sorted(needed & merged) or (sorted(merged) if self.rng.random() < 0.1 else [])
        if candidates and self.rng.random() < 0.3:
            task = self.rng.choice(candidates)
            self.base = self._commit([self.base], False, ("README.md",))
            self.broken.add(task)
            self.log.append(("regressed", self.run_id, task))

    def _commit(self, parents: Sequence[str], good: bool, paths: tuple[str, ...]) -> str:
        """Add a commit with these parents."""
        name = f"c{len(self.commits)}"
        ancestors = frozenset({name}).union(*(self.commits[p].ancestors for p in parents))
        self.commits[name] = Commit(ancestors, good, paths)
        return name

    def trusted(self) -> str:
        """Play ``trusted``: see :class:`devloop.run.machine.World`."""
        self._tick("trusted")
        self._break()
        return self.base

    def tasks(self, trusted: str) -> TaskFile:
        """Play ``tasks``: see :class:`devloop.run.machine.World`."""
        self._tick("tasks")
        return TaskFile(self.tasks_, dict(self.records))

    def verify_merged(self, trusted: str, ids: Sequence[str]) -> None:
        """Play ``verify_merged``: record each merged task that now fails on the base."""
        self._tick("verify_merged")
        for task in self.broken.intersection(ids):
            if self.records[task].regressed is None:
                self.records[task] = replace(self.records[task], regressed=Regressed(trusted, 1))

    def design(self, task: Task, trusted: str) -> str | None:
        """Play ``design``: see :class:`devloop.run.machine.World`."""
        self._tick("design")
        return None if task.id in self.designs else "no design file"

    def prepare(self, task: Task, trusted: str) -> str:
        """Play ``prepare``: see :class:`devloop.run.machine.World`."""
        self._tick("prepare")
        return self.branches.setdefault(task.id, trusted)

    def ready(self, task: Task) -> None:
        """Play ``ready``: no merge is ever left in progress here."""

    def head(self, task: Task) -> str:
        """Play ``head``: see :class:`devloop.run.machine.World`."""
        self._tick("head")
        return self.branches.get(task.id, self.base)

    def progressed(self, before: str, after: str) -> bool:
        """Play ``progressed``: see :class:`devloop.run.machine.World`."""
        return before != after

    def fingerprint(self) -> str:
        """Play ``fingerprint``: see :class:`devloop.run.machine.World`."""
        self._tick("fingerprint")
        return f"settings {self.settings}"

    def hand(self, task: Task, pr: PullRequest, number: int) -> dict[str, str]:
        """Play ``hand``: one thread per session, named after it, with its last comment."""
        self._tick("hand")
        threads = {f"{pr.number}/{task.id}/{number}": f"comment {number}"}
        self.handed[(task.id, number)] = threads
        return threads

    def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """Play ``session``: see :class:`devloop.run.machine.World`."""
        self._tick("session")
        self.log.append(("session", self.run_id, task.id, kind, pr))
        before = self.branches.get(task.id, self.base)
        if pr is not None:  # the replies it leaves: now and then one rejects a finding
            self.verdicts[(task.id, number)] = self.rng.random() < 0.1
        exited: list[Ended] = ["exited"] * 12
        endings: list[Ended] = [*exited, "timed_out", "stalled", "signalled"]
        ended = self.rng.choice(endings)
        if self.rng.random() < 0.9:
            paths = (self.rng.choice(PATHS),)
            head = self.branches.get(task.id, self.base)
            self.branches[task.id] = self._commit([head], self.rng.random() < 0.8, paths)
        tokens = None if self.rng.random() < 0.03 else self.rng.randint(50, 400)
        if self.rng.random() < 0.01:  # a session that sets a hook
            self.settings += 1
            self.log.append(("fingerprint changed", self.run_id))
        if self.ledger is not None and self.rng.random() < 0.01:  # a hostile session
            with self.ledger.open("ab") as out:
                out.write(b'{"v": 1, "event": "release", "task": "%s"}\n' % task.id.encode())
            self.log.append(("forged", self.run_id, task.id))
        after = self.branches.get(task.id, self.base)
        self.log.append(("ended", self.run_id, task.id, ended, after != before, number, after))
        self.owner_blocks(False, task.id, "session")
        return SessionOutcome(ended, tokens)

    def judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Play ``judge``: see :class:`devloop.run.machine.World`."""
        self._tick("judge")
        if self.records.get(task.id, Record()).state == "blocked":  # verify: "not run"
            self.log.append(("judge", self.run_id, task.id, head, None))
            return None
        if not self.still and self.rng.random() < 0.02:  # the owner stops the run meanwhile
            self.log.append(("interrupted", self.run_id, task.id))
            raise Interrupted(signal.SIGTERM)
        unjudged = not self.still and self.rng.random() < 0.05
        verdict = None if unjudged else self.commits[head].good
        self.log.append(("judge", self.run_id, task.id, head, verdict))
        self.owner_blocks(False, task.id, "judge")
        return verdict

    def changes(self, trusted: str, head: str) -> Changes:
        """Play ``changes``: no path is ever new here, so every named path is tier 1."""
        self._tick("changes")
        return Changes(self._paths(trusted, head))

    def _paths(self, base: str, head: str) -> tuple[str, ...]:
        """Return every path the commits of ``head`` not in ``base`` change."""
        mine = self.commits[head].ancestors - self.commits[base].ancestors
        return tuple(sorted({p for c in mine for p in self.commits[c].paths}))

    def contains(self, head: str, commit: str) -> bool:
        """Play ``contains``: see :class:`devloop.run.machine.World`."""
        found = commit in self.commits[head].ancestors
        self.log.append(("contains", self.run_id, head, commit, found))
        return found

    def catch_up(self, task: Task, trusted: str) -> str | None:
        """Play ``catch_up``: see :class:`devloop.run.machine.World`."""
        self._tick("catch_up")
        if self.rng.random() < 0.1:
            return None
        head = self.branches[task.id]
        merged = self._commit([head, trusted], self.commits[head].good, ())
        self.branches[task.id] = merged
        self.log.append(("caught up", self.run_id, task.id))
        return merged

    def _mine(self, task: Task) -> list[int]:
        """Return the numbers of the task's pull requests."""
        return [n for n, pr in self.prs.items() if pr.task == task.id]

    def find_pr(self, task: Task) -> PullRequest | None:
        """Play ``find_pr``: see :class:`devloop.run.machine.World`."""
        self._tick("find_pr")
        numbers = self._mine(task)
        if not numbers:
            return None
        pr = self.prs[numbers[-1]]
        return PullRequest(numbers[-1], pr.state, pr.head)

    def push(self, task: Task, head: str) -> None:
        """Play ``push``: see :class:`devloop.run.machine.World`."""
        self._tick("push")
        due = self._due(task) is not None
        self._crash(due and self.rng.random() < 0.25, "before pushing", task)
        self.remote[task.id] = head
        self.log.append(("pushed", self.run_id, task.id, head, self.base))
        for number in self._mine(task):
            if self.prs[number].state == "open":
                self.prs[number].head = head
        self._crash(due and self.rng.random() < 0.4, "after pushing", task)

    def _due(self, task: Task) -> object:
        """Return the replies the ledger holds as due for ``task`` (None: none, or no ledger)."""
        forged = any(e[0] == "forged" for e in self.log)
        return None if self.ledger is None or forged else Ledger(self.ledger).unposted(task.id)

    def _crash(self, now: bool, where: str, task: Task) -> None:
        """Crash at ``where`` when ``now`` and this world crashes at all."""
        if now and self.crashes and not self.still:
            self.log.append(("crash", self.run_id, where, task.id))
            raise Crash(where)

    def open_pr(self, task: Task, head: str) -> None:
        """Play ``open_pr``: see :class:`devloop.run.machine.World`."""
        self._tick("open_pr")
        assert self.remote.get(task.id) == head, "a pull request opened before its push"
        self.prs[len(self.prs) + 1] = FakePR(task.id, head)
        if self.rng.random() < 0.1:  # a reviewer that never finishes on this pull request
            self.stuck.add(len(self.prs))
        self.log.append(("opened", self.run_id, task.id))
        if self.rng.random() < 0.1:
            raise WorldError("gh said it failed, after opening it")

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Play ``checks``: see :class:`devloop.run.machine.World`."""
        self._tick("checks")
        if self.rng.random() < 0.03:  # the owner merges or closes it meanwhile
            self.prs[pr.number].state = "merged" if self.rng.random() < 0.5 else "closed"
            self.prs[pr.number].merged_by = "owner"
            self.log.append(("owner closed", self.run_id, pr.number))
        if self.rng.random() < 0.03:  # a rejected: reply posted by a run that then crashed
            self.rejected_prs.add(pr.number)
            self.log.append(("rejected", self.run_id, self.prs[pr.number].task, pr.number))
        good: list[Status] = ["success"] * 5
        gates: list[Status] = [*good, "failure", "pending"]
        councils: list[Status] = [*good[:3], "failure", "pending"]
        checks = Checks(self.rng.choice(gates), self.rng.choice(councils))
        if pr.number in self.stuck:
            checks = Checks("pending", checks.council)
        self.log.append(("checks", self.run_id, pr.number, head, checks, tier))
        self.owner_blocks(False, self.prs[pr.number].task, "checks")
        return checks

    def wait(self, seconds: float) -> None:
        """Play ``wait``: see :class:`devloop.run.machine.World`."""
        self.log.append(("wait", self.run_id, seconds))
        self.owner_blocks(False, None, "wait")

    def replies(self, task: Task, pr: PullRequest, number: int, threads: Mapping[str, str]) -> bool:
        """Play ``replies``: post once, to the threads handed over; again, post nothing.

        The ledger must hold them as due when they are posted: written before the post,
        and ``posted`` only after it. A crash now and then before or after the post.
        """
        self._tick("replies")
        assert threads == self.handed[(task.id, number)], "not the threads handed, as handed"
        due = self._due(task)
        if self.ledger is not None and not any(e[0] == "forged" for e in self.log):
            assert getattr(due, "n", None) == number, ("posted with nothing due", due)
        self._crash(self.rng.random() < 0.25, "before posting", task)
        if (task.id, number) in self.posted:  # as on GitHub: a reply already there is skipped
            self.log.append(("replies again", self.run_id, task.id, number))
            return True
        self.posted.add((task.id, number))
        self.log.append(("replies", self.run_id, task.id, number))
        rejects = self.verdicts.pop((task.id, number), False)
        if rejects:
            self.rejected_prs.add(pr.number)  # posted on GitHub before the loop hears back
            self.log.append(("rejected", self.run_id, task.id, pr.number))
        self._crash(self.rng.random() < 0.35, "after posting", task)
        return not rejects

    def rejected(self, pr: PullRequest) -> bool:
        """Play ``rejected``: read from the fake GitHub."""
        self._tick("rejected")
        return pr.number in self.rejected_prs

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Play ``confirm``: the owner mostly types yes."""
        self._tick("confirm")
        yes: list[Answer] = ["yes"] * 18
        answers: list[Answer] = [*yes, "no", "no terminal"]
        answer = self.rng.choice(answers)
        self.log.append(("confirm", self.run_id, task.id, head, answer))
        self.owner_blocks(False, task.id, "confirm")
        return answer

    def merge(self, pr: PullRequest, head: str) -> None:
        """Play ``merge``: see :class:`devloop.run.machine.World`.

        The base never moves in this call (``_tick`` leaves ``merge`` out): the window
        between the loop's last read of the base and GitHub's merge is not played. It is
        the documented limit that branch protection's "require branches to be up to
        date" closes; the assertion below covers only the loop's own re-read.
        """
        self._tick("merge")
        fault = self.rng.random()
        if fault < 0.05:
            raise WorldError("merge refused before merging")
        fake = self.prs[pr.number]
        assert fake.head == head, "asked to merge a head the pull request does not have"
        if fake.state != "open":
            raise WorldError(f"#{pr.number} is {fake.state}")
        fake.state, fake.merged_by = "merged", "loop"
        self.log.append(("merged", self.run_id, fake.task, head, self.base))
        assert self.base in self.commits[head].ancestors, "merged onto a base never judged"
        self.base = self._commit([self.base, head], False, ())
        if fault < 0.1:
            raise WorldError("merge said it failed, after merging")

    def record(self, task: Task, pr: int, merged: bool) -> None:
        """Play ``record``: see :class:`devloop.run.machine.World`."""
        self._tick("record")
        if merged:
            assert self.prs[pr].state == "merged", "recorded merged, but GitHub did not merge"
        if merged:
            self.log.append(("recorded", self.run_id, task.id))
        old = self.records.get(task.id, Record())
        self.records[task.id] = replace(old, pr=pr, state="merged" if merged else old.state)

    def depend(self) -> None:
        """Between runs, the owner now and then adds a dependency to a task with a pull request.

        It is on an earlier task: one not merged, or one merged that fails on the base.
        """
        opened = {pr.task for pr in self.prs.values() if pr.state == "open"}
        later = [i for i, t in enumerate(self.tasks_) if i and t.id in opened]
        if not later or self.rng.random() > 0.5:
            return
        index = self.rng.choice(later)
        task = self.tasks_[index]
        ready = [t.id for t in self.tasks_[:index] if self._merged_and_sound(t.id)]
        unready = [t.id for t in self.tasks_[:index] if t.id not in ready]
        on = self.rng.choice(unready or ready)
        if on not in task.depends_on:
            tasks = list(self.tasks_)
            tasks[index] = replace(task, depends_on=(*task.depends_on, on))
            self.tasks_ = tuple(tasks)
            self.log.append(("depends", self.run_id, task.id, on))

    def owner_blocks(self, between: bool, task: str | None = None, call: str = "between") -> None:
        """Now and then the owner sets a task aside by hand: its record's state to ``blocked``.

        Between runs (``between``) a block is lifted now and then too, restoring the state
        the record had. In a run, a block comes at the end of ``call``, one of the long
        waits the loop reads the record again after (most often while the owner is asked
        to confirm); mostly on ``task``, the task at hand, else mostly on one with an open
        pull request. Never on a merged task.
        """
        if task is not None and call == self.block_after:
            self.block_after = None
            self._block(task, call)
            return
        if not self.blocks or self.still:
            return
        rng = self.block_rng
        if between:
            for name in sorted(self.unblocked):
                if rng.random() < 0.5:
                    state = self.unblocked.pop(name)
                    self.records[name] = replace(self.records[name], state=state)
                    self.log.append(("owner unblocked", self.run_id, name))
        if rng.random() >= {"between": 0.3, "confirm": 0.3}.get(call, 0.05):
            return
        free = [
            t.id
            for t in self.tasks_
            if self.records.get(t.id, Record()).state not in ("merged", "blocked")
        ]
        opened = [t for t in free if self._open(t)]
        pool = [task] if task is not None and task in free and rng.random() < 0.8 else []
        pool = pool or (opened if rng.random() < 0.8 else []) or free
        if pool:
            self._block(rng.choice(pool), call)

    def _open(self, task: str) -> bool:
        """Return whether ``task`` has an open pull request."""
        return any(pr.task == task and pr.state == "open" for pr in self.prs.values())

    def _block(self, task: str, call: str) -> None:
        """Block ``task`` in its record, and log it with its push and pull requests as they are."""
        old = self.records.get(task, Record())
        self.unblocked[task] = old.state
        self.records[task] = replace(old, state="blocked")
        mine = tuple((n, pr.state, pr.head) for n, pr in self.prs.items() if pr.task == task)
        left = (self.remote.get(task), mine)
        self.log.append(("owner blocked", self.run_id, task, call, self._open(task), left))

    def _merged_and_sound(self, task: str) -> bool:
        """Return whether ``task`` is recorded merged and passes on the base."""
        record = self.records.get(task, Record())
        return record.state == "merged" and record.regressed is None

    def warn(self, text: str) -> None:
        """Play ``warn``: see :class:`devloop.run.machine.World`."""
        self.log.append(("warn", self.run_id, text))

    def note(self, task: str | None, stop: Stop) -> None:
        """Play ``note``: see :class:`devloop.run.machine.World`."""
        self.log.append(("note", self.run_id, task, stop.reason))
