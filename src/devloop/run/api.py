"""What ``devloop run`` decides over: the world it reads and changes, and what it reads.

:class:`World` is every read and write the loop makes (git, the task records, the agent's
sessions, GitHub, the owner, the notes). The rules (``devloop.run.machine``) see only
this, so they are tested with fakes; ``devloop.run.world`` is the real one.
"""

from __future__ import annotations

import signal
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from types import FrameType
from typing import Literal, NoReturn, Protocol

from devloop.task_file import Task
from devloop.task_records import TaskFile

#: How a session ended, as ``devloop.session`` reports it, or ``not_started``.
Ended = Literal["exited", "signalled", "timed_out", "stalled", "interrupted", "not_started"]
#: A status as the loop reads it at one head: a missing status is ``pending``.
Status = Literal["success", "failure", "pending"]


class WorldError(Exception):
    """A read or a write the loop needs failed: what follows is not judged."""


class UnknownCommit(WorldError):
    """A commit asked about is not in this clone (pushed to GitHub outside the loop, say).

    Only git's own "no such commit": any other failed read is a plain WorldError.
    ``missing`` names every commit asked about that the clone lacks.
    """

    def __init__(self, message: str, missing: tuple[str, ...]) -> None:
        """Keep the message and the missing commits."""
        super().__init__(message)
        self.missing = missing


class Unfinished(WorldError):
    """A task's worktree or merge was left unfinished (a stopped git, say).

    The loop sets that task aside for the owner, with the message (what to do), and
    goes on with the others.
    """


#: The signals that stop a run: Ctrl-C, SIGTERM and a hangup.
STOPPING = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Stopped(BaseException):
    """SIGTERM or a hangup stopped the run (Ctrl-C raises KeyboardInterrupt): ``number``.

    A BaseException, never an Exception or a WorldError: no ``except WorldError`` or
    ``except Exception`` on the way can read a stop as a step that failed (or one that
    may have worked), so nothing goes on after it. Only :meth:`Machine.loop
    <devloop.run.machine.Machine.loop>` catches it, and stops the run not judged.
    """

    def __init__(self, number: int) -> None:
        """Keep the signal's number."""
        super().__init__(f"interrupted by {signal.Signals(number).name}")
        self.number = number


def raise_stopped(number: int, frame: FrameType | None) -> NoReturn:
    """Raise :class:`Stopped`: ``devloop run``'s handler for SIGTERM and a hangup."""
    raise Stopped(number)


@contextmanager
def holding(deliver: bool) -> Iterator[None]:
    """Hold Ctrl-C, SIGTERM and a hangup while the block runs, so it is never cut short.

    Only a default handler (SIG_DFL, Python's Ctrl-C handler, or :func:`raise_stopped`)
    is replaced, by one that notes the signal: a signal the caller ignores stays ignored,
    and a caller's own handler keeps it. The handlers are put back after; then, when
    ``deliver``, the first signal noted goes to its handler, as if it came just then.
    Off the main thread nothing is installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    noted: list[int] = []

    def note(number: int, frame: FrameType | None) -> None:
        """Note the signal; it is delivered, or dropped, once the block is done."""
        noted.append(number)

    before = {number: signal.getsignal(number) for number in STOPPING}
    for number, handler in before.items():
        if handler in (signal.SIG_DFL, signal.default_int_handler, raise_stopped):
            signal.signal(number, note)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
        if deliver and noted:
            signal.raise_signal(noted[0])


@dataclass(frozen=True)
class SessionOutcome:
    """How one session ended and the tokens it reported (None: not known)."""

    ended: Ended
    tokens: int | None


@dataclass(frozen=True)
class PullRequest:
    """A pull request as GitHub shows it: only the task's own branch is ever read as one."""

    number: int
    state: Literal["open", "merged", "closed"]
    head: str


@dataclass(frozen=True)
class Checks:
    """The statuses at one head that decide a merge."""

    gate: Status
    council: Status


@dataclass(frozen=True)
class Changes:
    """What a head changes against its merge base with the trusted base."""

    #: Every path, both sides of a rename.
    paths: tuple[str, ...]
    #: Paths that are new.
    added: frozenset[str] = frozenset()
    #: Submodule pointers that changed.
    submodules: frozenset[str] = frozenset()


#: The owner's answer to a merge: typed ``yes``, anything else, or no terminal to ask on.
Answer = Literal["yes", "no", "no terminal"]


@dataclass(frozen=True)
class Stop:
    """Why the run stopped. ``kind`` picks the exit code (:data:`EXIT`)."""

    kind: Literal["done", "budget", "owner", "not_judged"]
    reason: str
    task: str | None = None
    #: Why the stop could not be written to the ledger, or to a note; empty when it was.
    ledger_error: str = ""
    note_error: str = ""
    #: Every task set aside for the owner when the run stopped, with why.
    waiting: tuple[str, ...] = ()


#: 0 every task merged; 1 a task spent its budget or made no progress; 3 the run waits
#: for the owner or something could not be judged.
EXIT = {"done": 0, "budget": 1, "owner": 3, "not_judged": 3}


class World(Protocol):
    """Everything the loop reads and changes. Each method raises WorldError on failure."""

    def trusted(self) -> str:
        """Fetch the base branch and return its commit: the text every rule is read from."""
        ...

    def tasks(self, trusted: str) -> TaskFile:
        """Return the tasks defined at ``trusted`` with their records."""
        ...

    def verify_merged(self, trusted: str, ids: Sequence[str]) -> None:
        """Run the acceptance commands of ``ids`` at ``trusted``: regressions first."""
        ...

    def design(self, task: Task, trusted: str) -> str | None:
        """Return why the task's design is missing at ``trusted``, or None when it is there."""
        ...

    def prepare(self, task: Task, trusted: str) -> str:
        """Make the task's branch and worktree (from ``trusted`` when new); return its head.

        An unfinished worktree raises :class:`Unfinished`.
        """
        ...

    def head(self, task: Task) -> str:
        """Return the head of the task's branch."""
        ...

    def ready(self, task: Task) -> None:
        """Raise :class:`Unfinished` when no session may start in the task's worktree.

        A merge left in progress there (by a stopped git or a session) is not finished.
        """
        ...

    def progressed(self, before: str, after: str) -> bool:
        """Return whether ``after`` is a new commit whose tree differs from ``before``'s."""
        ...

    def fingerprint(self) -> str:
        """Return a hash of the clone's git configuration and hooks."""
        ...

    def hand(self, task: Task, pr: PullRequest, number: int) -> Mapping[str, str]:
        """Write the open threads of ``pr`` for the task's review session ``number``.

        Return the ids of the threads handed over, each with the id of its last comment
        then (empty if none was read); the loop keeps them in its ledger, so the replies
        can be posted after a crash, and a reply repeated from an earlier round is still
        posted.
        """
        ...

    def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """Start one agent session (``build`` or ``review``) and wait for it to end."""
        ...

    def judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Run the acceptance command and the local gates at ``head``; None: not judged."""
        ...

    def changes(self, trusted: str, head: str) -> Changes:
        """Return what ``head`` changes against its merge base with ``trusted``."""
        ...

    def contains(self, head: str, commit: str) -> bool:
        """Return whether ``commit`` is in ``head``'s history.

        :class:`UnknownCommit` when this clone lacks either commit.
        """
        ...

    def catch_up(self, task: Task, trusted: str) -> str | None:
        """Merge ``trusted`` into the task's branch; return the new head, None on a conflict.

        A merge already in progress raises :class:`Unfinished`.
        """
        ...

    def find_pr(self, task: Task) -> PullRequest | None:
        """Return the pull request from the task's branch to the base, if there is one."""
        ...

    def push(self, task: Task, head: str) -> None:
        """Push ``head`` to the task's branch on GitHub, never forced."""
        ...

    def open_pr(self, task: Task, head: str) -> None:
        """Open the task's pull request."""
        ...

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Return the gate's and the council's statuses at ``head``, a change of ``tier``.

        A council's verdict counts only for the tier it was judged at.
        """
        ...

    def wait(self, seconds: float) -> None:
        """Wait ``seconds`` before looking again."""
        ...

    def replies(self, task: Task, pr: PullRequest, number: int, threads: Mapping[str, str]) -> bool:
        """Post the replies review session ``number`` left, to ``threads`` only.

        ``threads`` is what :meth:`hand` returned, as the ledger kept it.

        Return False when one rejects a finding. Posting again posts nothing twice. A
        session that left no replies (it timed out, or had nothing to say) posts nothing
        and returns True. Raise WorldError for a session folder that is missing or cannot
        be read, a replies file that is not well formed, or a reply to a thread outside
        ``threads``.
        """
        ...

    def rejected(self, pr: PullRequest) -> bool:
        """Return whether an open review thread of ``pr`` holds a ``rejected:`` reply."""
        ...

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Ask the owner on the terminal whether to merge; only a typed ``yes`` is yes."""
        ...

    def merge(self, pr: PullRequest, head: str) -> None:
        """Merge the pull request, only if its head is still ``head``."""
        ...

    def record(self, task: Task, pr: int, merged: bool) -> None:
        """Record the task's pull request, and ``merged`` once it merged."""
        ...

    def warn(self, text: str) -> None:
        """Say ``text`` to the owner at once, plainly, where the run is watched."""
        ...

    def note(self, task: str | None, stop: Stop) -> None:
        """Write the stop to the hand-off notes of the task's branch (or the checkout's)."""
        ...
