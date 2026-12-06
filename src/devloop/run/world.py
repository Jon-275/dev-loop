"""The real world of ``devloop run``: the clone, GitHub, the agent's sessions and the judge.

It joins :class:`~devloop.run.local.Clone`, :class:`~devloop.run.github.GitHub`,
:func:`~devloop.run.agent.start` and :func:`~devloop.run.judge.judge` into the
:class:`~devloop.run.api.World` the loop decides over. Every session keeps its files
in ``<git common dir>/devloop/run/sessions/<id>/<n>``: the agent's log and record, the
review threads it was given and the replies it left.
"""

from __future__ import annotations

import sys
import termios
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from devloop.config import Run
from devloop.run import agent
from devloop.run.api import (
    Answer,
    Changes,
    Checks,
    PullRequest,
    SessionOutcome,
    Stop,
    WorldError,
)
from devloop.run.github import GitHub
from devloop.run.judge import fresh
from devloop.run.local import Clone
from devloop.task_file import Task
from devloop.task_records import TaskFile

#: The most paths the merge question lists, so a flood of them cannot push it off screen.
SHOWN = 20


def printable(text: str) -> str:
    """Return ``text`` with every character a terminal could act on written as an escape.

    A file name, a stop reason or a task's text can hold ESC, a carriage return or a new
    line that would rewrite what the owner sees; written out, they show as text.
    """
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def ask(question: str) -> Answer:
    """Ask on the controlling terminal; ``yes`` only when ``yes`` is typed there.

    The question goes to ``/dev/tty``, not to standard input, so a pipe or a file cannot
    answer it; with no terminal the answer is ``no terminal``. Whatever was typed before
    the question was asked (during a long session, say) is thrown away first.

    The terminal is opened twice, to read and to write, each unbuffered or line by line:
    a terminal cannot seek, so one stream opened for both (``r+``) cannot be made.
    """
    try:
        with (
            open("/dev/tty", "rb", buffering=0) as keys,
            open("/dev/tty", "w", encoding="utf-8") as screen,
        ):
            termios.tcflush(keys.fileno(), termios.TCIFLUSH)
            screen.write(f"{question}\nType yes to merge: ")
            screen.flush()
            typed = keys.readline().decode("utf-8", errors="replace").strip()
    except (OSError, termios.error):
        return "no terminal"
    return "yes" if typed == "yes" else "no"


@dataclass
class Real:
    """The world on the owner's machine."""

    clone: Clone
    github: GitHub
    run: Run
    #: The gate's status name (``[gate].context`` at the trusted commit).
    gate: str
    #: Asks the owner one question on the terminal (:func:`ask`).
    ask: Callable[[str], Answer] = field(default_factory=lambda: ask)
    sleep: Callable[[float], None] = field(default=time.sleep)
    #: Says a warning to the owner at once (standard error).
    say: Callable[[str], None] = field(
        default=lambda text: print(f"devloop run: {printable(text)}", file=sys.stderr, flush=True)
    )

    def _sessions(self, task: Task) -> Path:
        """Return the folder of the task's sessions."""
        return self.clone.home / "sessions" / task.id

    def _session_folder(self, task: Task, number: int) -> Path:
        """Return the folder of the task's session ``number``: found again from these alone."""
        return self._sessions(task) / str(number)

    def trusted(self) -> str:
        """Fetch the base and return its commit."""
        return self.clone.trusted()

    def tasks(self, trusted: str) -> TaskFile:
        """Return the tasks at ``trusted`` with their records."""
        return self.clone.tasks(trusted)

    def verify_merged(self, trusted: str, ids: Sequence[str]) -> None:
        """Check the merged tasks at ``trusted``."""
        self.clone.verify_merged(trusted, list(ids))

    def design(self, task: Task, trusted: str) -> str | None:
        """Return why the task's design is missing, or None."""
        return self.clone.design(task, trusted)

    def prepare(self, task: Task, trusted: str) -> str:
        """Make the task's worktree; return its head."""
        return self.clone.prepare(task, trusted)

    def head(self, task: Task) -> str:
        """Return the head of the task's worktree."""
        return self.clone.head(task)

    def ready(self, task: Task) -> None:
        """Refuse a session in a worktree with a merge left in progress (Unfinished)."""
        self.clone.ready(task)

    def progressed(self, before: str, after: str) -> bool:
        """Return whether ``after`` changed the tree."""
        return self.clone.progressed(before, after)

    def fingerprint(self) -> str:
        """Return the fingerprint of the clone's git settings and hooks."""
        return self.clone.fingerprint()

    def session(self, task: Task, kind: str, number: int, pr: int | None) -> SessionOutcome:
        """Start one session in the task's worktree (a review session's threads: :meth:`hand`)."""
        out = self._session_folder(task, number)
        return agent.start(task, kind, number, pr, self.clone.worktree(task.id), out, self.run)

    def hand(self, task: Task, pr: PullRequest, number: int) -> dict[str, str]:
        """Write the open threads of ``pr`` for review session ``number``; return their ids.

        Each with the id of its last comment then. The loop keeps them in its ledger,
        never in a file the session can write, so the replies can be posted after a
        crash, to these threads only, and a reply repeated from an earlier round is told
        from one posted before the crash.
        """
        out = self._session_folder(task, number)
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise WorldError(f"session {number} of {task.id} has no folder: {error}") from error
        return self.github.write_threads(pr, out / "threads.json")

    def judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Judge ``head`` in a fresh checkout of it, never in the session's worktree."""
        home, seconds = self.clone.home, self.run.gate_minutes * 60
        place = home / "judging" / task.id
        return fresh(
            self.clone.root, place, task, trusted, head, self.run.gates, seconds, home / "logs"
        )

    def changes(self, trusted: str, head: str) -> Changes:
        """Return what ``head`` changes."""
        return self.clone.changes(trusted, head)

    def contains(self, head: str, commit: str) -> bool:
        """Return whether ``commit`` is in ``head``'s history."""
        return self.clone.contains(head, commit)

    def catch_up(self, task: Task, trusted: str) -> str | None:
        """Merge the base into the task's branch."""
        return self.clone.catch_up(task, trusted)

    def find_pr(self, task: Task) -> PullRequest | None:
        """Return the task's pull request."""
        return self.github.find_pr(task)

    def push(self, task: Task, head: str) -> None:
        """Push ``head`` to the task's branch."""
        self.clone.push(task, head)

    def open_pr(self, task: Task, head: str) -> None:
        """Open the task's pull request."""
        self.github.open_pr(task, head)

    def checks(self, pr: PullRequest, head: str, tier: int) -> Checks:
        """Return the statuses at ``head``; a council's verdict counts for ``tier`` only."""
        return self.github.checks(pr, head, self.gate, tier)

    def wait(self, seconds: float) -> None:
        """Wait before looking again."""
        self.sleep(seconds)

    def replies(self, task: Task, pr: PullRequest, number: int, threads: Mapping[str, str]) -> bool:
        """Post the replies review session ``number`` left, to ``threads`` only; once.

        The folder is found from the task and the number; ``threads`` (from the ledger) is
        the only list of threads a reply may go to. No ``replies.json`` (the session left
        none, or they were posted already: ``replies.posted.json``) posts nothing and is
        True. The file is renamed ``replies.posted.json`` only after every post returned,
        so a crash between posts posts the rest next time, none twice.

        Raises:
            WorldError: the session's folder is missing or cannot be read, or the replies
                cannot be posted (:meth:`~devloop.run.github.GitHub.replies`).

        """
        folder = self._session_folder(task, number)
        if not folder.is_dir():
            raise WorldError(f"session {number} of {task.id} has no folder at {folder}")
        replies = folder / "replies.json"
        try:
            there = replies.is_file()
        except OSError as error:
            raise WorldError(f"{replies} cannot be read: {error}") from error
        if not there:
            return True
        answered = self.github.replies(pr, replies, threads)
        try:
            replies.replace(folder / "replies.posted.json")
        except OSError as error:
            raise WorldError(f"{replies} was posted but not marked posted: {error}") from error
        return answered

    def warn(self, text: str) -> None:
        """Say ``text`` to the owner at once, plainly (standard error)."""
        self.say(text)

    def rejected(self, pr: PullRequest) -> bool:
        """Return whether an open thread of ``pr`` holds a ``rejected:`` reply."""
        return self.github.rejected(pr)

    def confirm(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str]
    ) -> Answer:
        """Ask the owner on the terminal, showing every changed path; only ``yes`` merges."""
        shown = [f"  {printable(path)}" for path in paths[:SHOWN]]
        if len(paths) > SHOWN:
            shown.append(f"  and {len(paths) - SHOWN} more")
        title = printable(f"Merge #{pr.number} ({task.id}, tier {tier}) at {head[:12]}?")
        listing = "\n".join(shown) or "  (no path)"
        return self.ask(f"{title} It changes {len(paths)} path(s):\n{listing}")

    def merge(self, pr: PullRequest, head: str) -> None:
        """Merge the pull request at ``head``."""
        self.github.merge(pr, head)

    def record(self, task: Task, pr: int, merged: bool) -> None:
        """Record the task's pull request."""
        self.clone.record(task, pr, merged)

    def note(self, task: str | None, stop: Stop) -> None:
        """Note the stop."""
        self.clone.note(task, stop)
