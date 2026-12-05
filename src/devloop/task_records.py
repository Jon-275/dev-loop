"""What devloop records about a task, what a record means, and which task comes next.

A *record* (:class:`Record`) is what devloop saw when it ran a task's acceptance command:
a state, and the commit and text of the last pass. This module holds the rules, with no
file written and no command run: what a record means for the task as it is written now
(:func:`standing`), the only changes a run may make (:func:`move`), and the task to work
on next (:func:`next_task`). Reading and writing records comes with ``devloop tasks verify``.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from devloop.git import FULL_ID
from devloop.task_file import DEFAULT_TIMEOUT, Task, is_int

STATES = ("todo", "in_progress", "passed", "merged", "blocked")


class UnknownTask(KeyError):
    """No task has this id."""


@dataclass(frozen=True)
class PassedAt:
    """The last pass: the commit it ran on and the hash of the definition it ran."""

    commit: str
    definition: str


@dataclass(frozen=True)
class Regressed:
    """A run that contradicted the last pass: its commit and the command's exit code."""

    commit: str
    exit: int


@dataclass(frozen=True)
class Record:
    """What devloop recorded about one task. A task with no record is ``todo``."""

    state: str = "todo"
    pr: int | None = None
    passed_at: PassedAt | None = None
    regressed: Regressed | None = None


@dataclass(frozen=True)
class Passed:
    """The acceptance command exited 0 on a clean tree at ``commit``."""

    commit: str


@dataclass(frozen=True)
class Failed:
    """The acceptance command exited ``exit`` (1 to 125) on a clean tree at ``commit``."""

    commit: str
    exit: int


def definition_hash(task: Task) -> str:
    """Return the identity of ``task``'s text: the one hash a pass is recorded against.

    A field at its default is left out, so writing the default out, or a later version
    adding a field with a default, does not turn every pass stale.
    """
    fields: dict[str, object] = {
        "id": task.id,
        "title": task.title,
        "tier": task.tier,
        "files": list(task.files),
        "acceptance": task.acceptance,
    }
    if task.depends_on:
        fields["depends_on"] = list(task.depends_on)
    if task.timeout != DEFAULT_TIMEOUT:
        fields["timeout"] = task.timeout
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "v1:" + hashlib.sha256(canonical.encode("ascii")).hexdigest()


def record_problems(record: Record) -> list[str]:
    """Return every invariant ``record`` breaks (none: it is a record devloop could write)."""
    found = []
    if record.state not in STATES:
        found.append(f"state {record.state!r} is not one of {', '.join(STATES)}")
    if record.pr is not None and not is_int(record.pr, 1, sys.maxsize):
        found.append(f"pull request {record.pr!r} is not a number, 1 or more")
    if record.state == "passed" and record.passed_at is None:
        found.append("passed without passed_at")
    if record.state == "merged" and record.pr is None:
        found.append("merged without a pull request")
    if record.regressed is not None:
        if record.passed_at is None:
            found.append("regressed without passed_at")
        if record.state not in ("in_progress", "merged"):
            found.append(f"regressed in state {record.state!r}")
        if not is_int(record.regressed.exit, 1, 125):
            found.append(f"regressed with exit {record.regressed.exit!r}, not 1 to 125")
    for run in (record.passed_at, record.regressed):
        if run is not None and not (isinstance(run.commit, str) and FULL_ID.fullmatch(run.commit)):
            found.append(f"commit {run.commit!r} is not a full commit id")
    if record.passed_at is not None and not isinstance(record.passed_at.definition, str):
        found.append("passed_at.definition is not text")
    return found


def standing(task: Task, record: Record, in_history: bool = True) -> str:
    """Return what ``record`` means for ``task`` as it is written now.

    It is the record's state, except that a pass is ``stale`` (an old verdict, not judged
    here) when it was of an older text of the task, or when ``in_history`` is false: its
    commit is not in the history being looked at, as when another worktree recorded it.
    Nobody else compares hashes.
    """
    current = record.passed_at is not None and record.passed_at.definition == definition_hash(task)
    return "stale" if record.state == "passed" and not (current and in_history) else record.state


def blocked(record: Record) -> bool:
    """Return whether the owner set the task aside: never chosen, judged, run or merged."""
    return record.state == "blocked"


def move(task: Task, record: Record, event: Passed | Failed) -> Record:
    """Return ``record`` after a judged run of ``task``: the only changes a run may make.

    A pass is recorded against the task's current text and clears a regression; a merged
    task stays merged. A fail is recorded only as a regression: against a pass of the
    current text, against any pass of a merged task (merged work that fails its
    acceptance command now), or against a regression already recorded. Otherwise
    ``record`` itself is returned, and there is nothing to write.

    Raises:
        ValueError: the task is blocked, so no run of it is recorded.

    """
    if blocked(record):
        raise ValueError(f"{task.id} is blocked: a run of it is not recorded")
    if isinstance(event, Passed):
        state = "merged" if record.state == "merged" else "passed"
        at = PassedAt(event.commit, definition_hash(task))
        return replace(record, state=state, passed_at=at, regressed=None)
    stood = standing(task, record) == "passed" or (
        record.state == "merged" and record.passed_at is not None
    )
    if record.regressed is None and not stood:
        return record
    state = "in_progress" if record.state == "passed" else record.state
    return replace(record, state=state, regressed=Regressed(event.commit, event.exit))


@dataclass(frozen=True)
class TaskFile:
    """The definitions joined with their records: what ``run`` and ``status`` read."""

    tasks: tuple[Task, ...]
    records: Mapping[str, Record] = field(default_factory=dict)
    #: Ids whose recorded pass is on a commit outside the history looked at: ``stale``.
    elsewhere: frozenset[str] = frozenset()

    def task(self, task_id: str) -> Task:
        """Return the task with exactly this id: the one place an id is resolved."""
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise UnknownTask(f"no task has the id {task_id!r}")

    def record(self, task_id: str) -> Record:
        """Return the record of the task with this id (``todo`` when nothing was recorded)."""
        return self.records.get(self.task(task_id).id, Record())

    def standing(self, task_id: str) -> str:
        """Return the standing of the task with this id (:func:`standing`)."""
        task = self.task(task_id)
        return standing(task, self.record(task_id), task.id not in self.elsewhere)


@dataclass(frozen=True)
class Choice:
    """The task to work on, and why: ``regression``, ``reverify``, ``resume`` or ``next``."""

    task: Task
    reason: str


@dataclass(frozen=True)
class Done:
    """Every task is merged."""


@dataclass(frozen=True)
class Stuck:
    """Nothing can be worked on: each task that could be waits for its dependencies.

    ``waiting`` maps each such task to the dependencies that are not merged.

    It is empty when the remaining tasks are only waiting to merge, or are blocked.
    """

    waiting: Mapping[str, tuple[str, ...]]


def next_task(file: TaskFile) -> Choice | Done | Stuck:
    """Return the task to work on next, in file order within each kind.

    A regressed task comes first, then a stale pass to verify again, then a task in
    progress, then the first ``todo`` task. Whatever the kind, a task is chosen only when
    every task it depends on is merged: work on a task whose dependency has not landed
    would be judged on a base without it. A blocked task is never chosen.
    """
    standings = {task.id: file.standing(task.id) for task in file.tasks}

    def unmerged(task: Task) -> tuple[str, ...]:
        """Return the dependencies of ``task`` that are not merged."""
        return tuple(d for d in task.depends_on if standings[d] != "merged")

    kinds: tuple[tuple[str, Callable[[Task], bool]], ...] = (
        ("regression", lambda task: file.record(task.id).regressed is not None),
        ("reverify", lambda task: standings[task.id] == "stale"),
        ("resume", lambda task: standings[task.id] == "in_progress"),
        ("next", lambda task: standings[task.id] == "todo"),
    )
    for reason, kind in kinds:
        for task in file.tasks:
            if kind(task) and not blocked(file.record(task.id)) and not unmerged(task):
                return Choice(task, reason)
    if all(state == "merged" for state in standings.values()):
        return Done()
    workable = [t for t in file.tasks if any(kind(t) for _, kind in kinds)]
    return Stuck({t.id: unmerged(t) for t in workable if not blocked(file.record(t.id))})


@dataclass(frozen=True)
class Summary:
    """The figures of a task file: every task counted once, and nothing left out."""

    total: int
    by_standing: Mapping[str, int]
    regressed: tuple[str, ...]
    stale: tuple[str, ...]
    #: Records whose id no task has: kept, counted and named, never dropped.
    orphans: tuple[str, ...]


def summary(file: TaskFile) -> Summary:
    """Return the counts ``status`` shows: tasks by standing, and those needing attention."""
    standings = {task.id: file.standing(task.id) for task in file.tasks}
    known = set(standings)
    return Summary(
        len(file.tasks),
        Counter(standings.values()),
        tuple(t.id for t in file.tasks if file.record(t.id).regressed is not None),
        tuple(task_id for task_id, state in standings.items() if state == "stale"),
        tuple(sorted(key for key in file.records if key not in known)),
    )
