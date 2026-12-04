"""A fake :class:`devloop.run.api.World`: git, the records, the agent and GitHub in memory.

One random source drives it: sessions that end every way, commits that pass or fail,
crashes, GitHub's faults, a base that moves between any two calls, a session that sets
a git hook or forges the run ledger. Everything that happens is kept in ``log``, which
the loop's tests check their invariants against.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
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
from devloop.task_file import Task
from devloop.task_records import Record, TaskFile

TIERS: dict[int, tuple[str, ...]] = {1: ("src/core/*",), 3: ("docs/*",)}
#: What a session changes: mostly ordinary files, now and then a tier-1 one.
PATHS = (
    ("src/app.py",) * 6
    + ("docs/a.md",) * 3
    + ("tests/test_app.py", "src/core/x.py", "devloop.toml", "lib/util.py")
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

    def __post_init__(self) -> None:
        """Start with one base commit."""
        self.commits["c0"] = Commit(frozenset({"c0"}), False, ())

    def _tick(self, name: str) -> None:
        """Count a call; crash now and then; refuse to run for ever."""
        self.calls += 1
        assert self.calls < 20_000, "the loop did not end"
        if self.crashes and self.rng.random() < 0.01:
            self.log.append(("crash", self.run_id, name))
            raise Crash(name)
        if name in ("trusted", "checks", "find_pr") and self.rng.random() < 0.01:
            raise WorldError(f"{name} failed")
        if name != "merge" and self.rng.random() < 0.01:  # somebody else merged to the base
            self.base = self._commit([self.base], False, ("README.md",))
            self.log.append(("base moved", self.run_id, self.base))

    def _commit(self, parents: Sequence[str], good: bool, paths: tuple[str, ...]) -> str:
        """Add a commit with these parents."""
        name = f"c{len(self.commits)}"
        ancestors = frozenset({name}).union(*(self.commits[p].ancestors for p in parents))
        self.commits[name] = Commit(ancestors, good, paths)
        return name

    def trusted(self) -> str:
        """Play ``trusted``: see :class:`devloop.run.machine.World`."""
        self._tick("trusted")
        return self.base

    def tasks(self, trusted: str) -> TaskFile:
        """Play ``tasks``: see :class:`devloop.run.machine.World`."""
        self._tick("tasks")
        return TaskFile(self.tasks_, dict(self.records))

    def verify_merged(self, trusted: str, ids: Sequence[str]) -> None:
        """Play ``verify_merged``: see :class:`devloop.run.machine.World`."""
        self._tick("verify_merged")

    def design(self, task: Task, trusted: str) -> str | None:
        """Play ``design``: see :class:`devloop.run.machine.World`."""
        self._tick("design")
        return None if task.id in self.designs else "no design file"

    def prepare(self, task: Task, trusted: str) -> str:
        """Play ``prepare``: see :class:`devloop.run.machine.World`."""
        self._tick("prepare")
        return self.branches.setdefault(task.id, trusted)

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

    def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """Play ``session``: see :class:`devloop.run.machine.World`."""
        self._tick("session")
        self.log.append(("session", self.run_id, task.id, kind))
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
        self.log.append(("ended", self.run_id, task.id, ended))
        return SessionOutcome(ended, tokens)

    def judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Play ``judge``: see :class:`devloop.run.machine.World`."""
        self._tick("judge")
        verdict = None if self.rng.random() < 0.05 else self.commits[head].good
        self.log.append(("judge", self.run_id, task.id, head, verdict))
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
        self.remote[task.id] = head
        for number in self._mine(task):
            if self.prs[number].state == "open":
                self.prs[number].head = head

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

    def checks(self, pr: PullRequest, head: str) -> Checks:
        """Play ``checks``: see :class:`devloop.run.machine.World`."""
        self._tick("checks")
        if self.rng.random() < 0.03:  # the owner merges or closes it meanwhile
            self.prs[pr.number].state = "merged" if self.rng.random() < 0.5 else "closed"
            self.prs[pr.number].merged_by = "owner"
        good: list[Status] = ["success"] * 5
        gates: list[Status] = [*good, "failure", "pending"]
        councils: list[Status] = [*good[:3], "failure", "pending"]
        checks = Checks(self.rng.choice(gates), self.rng.choice(councils))
        if pr.number in self.stuck:
            checks = Checks("pending", checks.council)
        self.log.append(("checks", self.run_id, pr.number, head, checks))
        return checks

    def wait(self, seconds: float) -> None:
        """Play ``wait``: see :class:`devloop.run.machine.World`."""
        self.log.append(("wait", self.run_id, seconds))

    def replies(self, task: Task, pr: PullRequest) -> bool:
        """Play ``replies``: see :class:`devloop.run.machine.World`."""
        self._tick("replies")
        if self.rng.random() > 0.05:
            return True
        self.rejected_prs.add(pr.number)  # posted on GitHub before the loop hears back
        self.log.append(("rejected", self.run_id, task.id))
        if self.crashes and self.rng.random() < 0.3:
            self.log.append(("crash", self.run_id, "after posting a rejection"))
            raise Crash("after posting a rejection")
        return False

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
        old = self.records.get(task.id, Record())
        self.records[task.id] = replace(old, pr=pr, state="merged" if merged else old.state)

    def note(self, task: str | None, stop: Stop) -> None:
        """Play ``note``: see :class:`devloop.run.machine.World`."""
        self.log.append(("note", self.run_id, task, stop.reason))
