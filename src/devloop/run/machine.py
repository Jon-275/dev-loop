"""The loop of ``devloop run``: which task next, when to start a session, merge or stop.

This module decides; it does no I/O of its own. Everything it reads or changes goes
through a :class:`World` (git, the task records, the agent's sessions, GitHub, the
notes) and a :class:`~devloop.run.ledger.Ledger`, so the rules here are tested with
fakes, without a network or an agent.

Each turn reads everything again from the world: nothing but what this process judged
itself, and the tasks it set aside, is carried from one turn to the next. The replies a
review session left are kept in the ledger until they are posted, and a run posts any a
crash left behind before its first turn. A run that is
stopped, by any cause, and started again therefore carries on from the files, the ledger
and GitHub.

A task that waits for the owner is set aside with every task that depends on it, and
the others go on (decision 0017). A wait about its pull request is written to the ledger
and lasts until ``devloop run --release <id>``; a missing design is looked at again by
the next run. Replies a wait holds without naming them are posted once it is released,
and the stop says so. A task the owner blocked in its record is left as it is, with its
pull request and its replies, and holds the tasks that depend on it; its record is read
again after each long wait and each pending status read, before the next step that
cannot be taken back.

``tests/test_run_machine.py`` checks the loop's invariants over random runs.
"""

from __future__ import annotations

import math
import signal
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from types import FrameType
from typing import Literal

from devloop.config import Run
from devloop.git import GitTimeout
from devloop.run.api import (
    EXIT,
    STOPPING,
    Answer,
    Changes,
    Checks,
    Ended,
    PullRequest,
    SessionOutcome,
    Status,
    Stop,
    Stopped,
    Unfinished,
    UnknownCommit,
    World,
    WorldError,
    raise_stopped,
)
from devloop.run.ledger import Ledger, LedgerError
from devloop.run.tiers import effective_tier, protected
from devloop.task_file import Task
from devloop.task_records import Choice, Done, Stuck, TaskFile, UnknownTask, blocked, next_task

__all__ = [
    "Answer",
    "Changes",
    "Checks",
    "EXIT",
    "Ended",
    "PullRequest",
    "SessionOutcome",
    "Status",
    "Stop",
    "World",
    "WorldError",
    "MAX_TURNS",
    "Machine",
]

#: How a review session must end for its replies to be posted.
POSTED = ("exited", "signalled", "timed_out", "stalled")
#: The most turns one run takes; each turn does something, so this is only a backstop.
MAX_TURNS = 1000


@dataclass
class Machine:
    """One ``devloop run``: the configuration, the tiers, the world and the ledger."""

    run: Run
    tiers: Mapping[int, tuple[str, ...]]
    council_tiers: tuple[int, ...]
    world: World
    ledger: Ledger
    #: Sessions this run started, over every task.
    started: int = 0
    #: The head this process judged a pass at, per task, since the task's last session.
    judged: dict[str, str] = field(default_factory=dict)
    #: Tasks this run set aside, with why (those in the ledger's waits are set aside too).
    waiting: dict[str, str] = field(default_factory=dict)
    #: Tasks a re-check found blocked and said so; a re-check that finds one unblocked
    #: takes it out, so a later block is said again.
    told: set[str] = field(default_factory=set)

    def loop(self) -> Stop:
        """Work until a stop rule fires; write the stop to the ledger, then a note.

        A stop that cannot be written is said in the stop itself, never hidden. A git
        that did not answer (GitTimeout) is not judged, as a WorldError is. Ctrl-C,
        SIGTERM or a hangup at any step (KeyboardInterrupt, or :class:`Stopped` under
        ``devloop run``'s handlers) is not judged too: "interrupted by" the signal, as
        when it stops the judge. Any other error still writes a stop and a note, and is
        raised again. While the stop is written, a stopping signal is noted and dropped
        (:func:`_held`), so the stop already decided is written whole.
        """
        failure: BaseException | None = None
        try:
            stop = self._turns()
        except (WorldError, LedgerError, GitTimeout) as error:  # a stall is never an answer
            stop = Stop("not_judged", f"not judged: {error}")
        except (KeyboardInterrupt, Stopped) as error:  # the owner stopped the run: no bug
            by = "interrupted by SIGINT" if isinstance(error, KeyboardInterrupt) else str(error)
            stop = Stop("not_judged", f"not judged: {by}")
        except Exception as error:
            failure = error
            stop = Stop("not_judged", f"not judged: {type(error).__name__}: {error}")
        with _held():
            stop = self._written(stop)
        if failure is not None:
            raise failure
        return stop

    def _written(self, stop: Stop) -> Stop:
        """Write ``stop``, with the tasks that wait, to the ledger and to a note; return it.

        A write that fails is said in the stop returned, never hidden.
        """
        try:
            aside = self._aside()
            waiting = tuple(f"{t}: {self._said(t, why)}" for t, why in sorted(aside.items()))
        except LedgerError:
            waiting = tuple(f"{t}: {why}" for t, why in sorted(self.waiting.items()))
        stop = replace(stop, waiting=waiting)
        try:
            self.ledger.append("stop", stop.task, kind=stop.kind, reason=stop.reason)
        except LedgerError as error:
            stop = replace(stop, ledger_error=str(error))
        try:
            self.world.note(stop.task, stop)
        except WorldError as error:
            stop = replace(stop, note_error=str(error))
        return stop

    def _turns(self) -> Stop:
        """Turn after turn, until one returns a stop: at most :data:`MAX_TURNS` of them.

        Each turn starts a session, changes a record or a pull request, sets a task
        aside, or stops; the bound only keeps a turn that does none of these from
        looping for ever.
        """
        unconfirmed = self.run.unconfirmed()
        if unconfirmed:  # said at every start, never hidden (decision 0024)
            tiers = ", ".join(str(t) for t in unconfirmed)
            self.world.warn(
                f"tier(s) {tiers} merge with no typed yes, and sessions are not isolated: "
                "an agent's change in those tiers can merge with no human check"
            )
        self._resume()
        for _ in range(MAX_TURNS):
            stop = self._turn()
            if stop is not None:
                return stop
        return Stop("not_judged", f"no stop rule fired in {MAX_TURNS} turns: a loop bug")

    def _resume(self) -> None:
        """Post the replies an earlier run left unposted, where their pull request is open.

        A crash between a push and its replies, or before replies with no commit to push,
        leaves them in the ledger; they are posted here, before anything else can start a
        session on the task or merge it. Not for a task that waits for the owner: the wait
        holds them until the owner's ``--release``, which drops them when the wait names
        their session; after any other wait they are posted once it is released, and the
        stop says so.
        """
        trusted = self.world.trusted()
        waits = self.ledger.waiting()
        for task in self.world.tasks(trusted).tasks:
            gone = self.ledger.released_replies(task.id)
            if gone is not None:  # the owner released the task: said, never silent
                self.ledger.append("dropped", task.id, n=gone.n, pr=gone.pr)
                self.world.warn(
                    f"{task.id}: you released it, so the replies its session {gone.n} left "
                    f"for #{gone.pr} are dropped, not posted"
                )
            if task.id in waits or self.ledger.unposted(task.id) is None:
                continue
            pr = self.world.find_pr(task)
            if pr is not None and pr.state == "open":
                self._post(task, pr, trusted)

    def _aside(self) -> dict[str, str]:
        """Return every task set aside: this run's, and the ledger's waits."""
        return {**self.ledger.waiting(), **self.waiting}

    def _said(self, task: str, why: str) -> str:
        """Return ``why`` the task waits, saying the replies the wait holds, if any.

        Raises:
            LedgerError: the ledger cannot be read; never read as "none held".

        """
        held = self.ledger.held(task)
        if held is None:
            return why
        replies = f"its session {held.n}'s replies to #{held.pr}"
        when = f"while #{held.pr} is open and {task} is not blocked"  # as _resume and _post
        return f"{why}; {replies} are held, and posted once you release it, {when}"

    def _hold(self, task: Task, reason: str, durable: bool, replies: int | None = None) -> None:
        """Set ``task`` aside for the owner; a durable wait is written to the ledger.

        ``replies`` names the session whose unposted replies the wait is about: the
        owner's ``--release`` then drops them (:meth:`_resume` records it).
        """
        if durable:
            about = {} if replies is None else {"n": replies}
            self.ledger.append("wait", task.id, reason=reason, **about)
        self.waiting[task.id] = reason

    def _turn(self) -> Stop | None:
        """One turn: regressions checked, then open pull requests, then the next task.

        Merged work is checked on this base first, so an open pull request never goes on
        while a task it depends on fails here, unseen until a later turn.
        """
        trusted = self.world.trusted()
        file = self.world.tasks(trusted)
        # Only merged work is checked on the base: a pass on a task's own branch is not
        # the base's, and running it here would record a false regression.
        merged = [t.id for t in file.tasks if file.record(t.id).state == "merged"]
        if merged:
            self.world.verify_merged(trusted, merged)
            file = self.world.tasks(trusted)
        aside = self._aside()
        for task in file.tasks:
            record = file.record(task.id)
            if blocked(record):  # the owner's: left as it is, and judged again once unblocked
                self.judged.pop(task.id, None)
                continue
            if record.pr is not None and record.state != "merged" and task.id not in aside:
                if not self._unmet(file, task, aside):
                    return self._review(task, trusted)
        records = dict(file.records)
        for task_id in aside:
            if any(task.id == task_id for task in file.tasks):
                records[task_id] = replace(file.record(task_id), state="blocked", regressed=None)
        choice = next_task(TaskFile(file.tasks, records, file.elsewhere))
        if isinstance(choice, Done):
            return Stop("done", "every task is merged")
        if isinstance(choice, Stuck):
            return self._stuck(choice, aside, file)
        return self._build(choice, trusted)

    @staticmethod
    def _unmet(file: TaskFile, task: Task, aside: Mapping[str, str]) -> list[str]:
        """Return the dependencies ``task`` still waits for before its pull request goes on.

        As :func:`next_task`: one not merged, or one that waits for the owner; and one
        that fails on the base, which the owner will be asked about first.
        """
        return [
            d
            for d in task.depends_on
            if d in aside or file.standing(d) != "merged" or file.record(d).regressed
        ]

    def _stuck(self, stuck: Stuck, aside: Mapping[str, str], file: TaskFile) -> Stop:
        """Return the stop when nothing is left to work on, naming what waits and why.

        ``file`` is the task file this turn read, so each task the owner blocked is
        named, with the pull request left as it is: once, with its wait if it has one.
        """
        held: dict[str, str] = {}
        for task in file.tasks:
            record = file.record(task.id)
            if blocked(record):
                pr = "" if record.pr is None else f", and #{record.pr} is left as it is"
                held[task.id] = f"{task.id} is blocked in its record{pr}"
        parts = [
            f"{task} waits for you: {self._said(task, why)}"
            + (f", and {held.pop(task)}" if task in held else "")
            for task, why in sorted(aside.items())
        ]
        parts += held.values()
        parts += [
            f"{task} waits for {', '.join(after)}"
            for task, after in stuck.waiting.items()
            if task not in aside
        ]
        return Stop(
            "owner", f"nothing more can be done: {'; '.join(parts) or 'every task is blocked'}"
        )

    def _halted(self, task: Task, trusted: str) -> bool:
        """Read the task's record again: True, said once per run, when the owner blocked it.

        Called after each long wait (a session, the judge, the wait for checks, the
        owner's yes), and after each pending status read, and before the next step that
        cannot be taken back, so a block made
        meanwhile ends the task's turn there. The task loses this process's pass: once
        unblocked, it is judged again before any merge. A failed read raises
        :class:`WorldError`, so the run stops not judged; so does a base that no longer
        defines the task (it can move while the owner is asked to confirm).
        """
        try:
            record = self.world.tasks(trusted).record(task.id)
        except UnknownTask as error:
            self.judged.pop(task.id, None)
            why = f"{task.id} is not in the task file at {trusted[:12]}: it is not merged"
            raise WorldError(why) from error
        if not blocked(record):
            self.told.discard(task.id)
            return False
        self.judged.pop(task.id, None)
        if task.id not in self.told:
            self.told.add(task.id)
            pr = "" if record.pr is None else f"; #{record.pr} is left as it is"
            self.world.warn(f"{task.id} is blocked in its record: nothing more is done on it{pr}")
        return True

    def _budget(self, task: Task) -> Stop | None:
        """Return the stop a new session for ``task`` would break, or None."""
        spent = self.ledger.spent(task.id)
        run = self.run
        if self.started >= run.run_sessions:
            return Stop("budget", f"this run started its {run.run_sessions} sessions", task.id)
        if spent.sessions >= run.sessions:
            return Stop("budget", f"{task.id} used its {run.sessions} sessions", task.id)
        if spent.unknown:
            numbers = ", ".join(str(n) for n in spent.unknown)
            why = f"the tokens of {task.id}'s session(s) {numbers} are not known"
            return Stop("owner", f"{why}: its token cap cannot be judged", task.id)
        if spent.tokens >= run.tokens:
            return Stop("budget", f"{task.id} used {spent.tokens} of {run.tokens} tokens", task.id)
        if spent.no_progress >= run.no_progress:
            why = f"{task.id}'s last {spent.no_progress} sessions made no progress"
            return Stop("budget", why, task.id)
        return None

    def _session(self, task: Task, kind: str, pr: PullRequest | None, trusted: str) -> Stop | None:
        """Start one session, if the budget allows, and record what it cost.

        A review session (``pr`` given) never starts on a pull request that holds a
        ``rejected:`` reply, read on GitHub, so a crash after posting one cannot start
        another. Its replies are posted once: at once when it made no commit, else when
        its commit is pushed. Until then the threads it was handed and the head it left
        are in the session's ``end`` event, with each thread's last comment when it was handed;
        a later session of the task supersedes them.
        None is returned, and nothing started, for a task the owner blocked, and for one
        whose worktree is not ready (a merge left in progress): that task waits.
        """
        if self._halted(task, trusted):
            return None
        self.ledger.check()
        if pr is not None and self.world.rejected(pr):
            self._hold(task, f"a finding on #{pr.number} was rejected", True)
            return None
        stop = self._budget(task)
        if stop is not None:
            return stop
        try:  # every session, build or review: never on a merge left in progress (I4)
            self.world.ready(task)
        except Unfinished as error:  # this task only: the others go on
            self._hold(task, str(error), True)
            return None
        before_head = self.world.head(task)
        before = self.world.fingerprint()
        number = self.ledger.next_number(task.id)
        threads = None if pr is None else self.world.hand(task, pr, number)
        self.ledger.append("start", task.id, n=number, kind=kind)
        self.started += 1
        self.judged.pop(task.id, None)
        outcome = self.world.session(task, kind, number, None if pr is None else pr.number)
        if self.world.fingerprint() != before:  # before any git command reads them
            self.ledger.append(
                "end", task.id, n=number, ended=outcome.ended, tokens=outcome.tokens, progress=False
            )
            why = "the clone's git configuration or hooks changed during the session"
            return Stop("owner", why, task.id)
        after_head = self.world.head(task)
        progress = outcome.ended == "exited" and self.world.progressed(before_head, after_head)
        due: dict[str, object] = {}
        if pr is not None and threads is not None and outcome.ended in POSTED:
            committed = after_head != before_head
            mine = {"pr": pr.number, "threads": sorted(threads), "after": after_head}
            last = {thread: comment for thread, comment in sorted(threads.items()) if comment}
            due["replies"] = {**mine, "committed": committed, "last": last}
        self.ledger.append(
            "end",
            task.id,
            n=number,
            ended=outcome.ended,
            tokens=outcome.tokens,
            progress=progress,
            **due,
        )
        if outcome.ended == "interrupted":
            return Stop("not_judged", "interrupted", task.id)
        if outcome.ended == "not_started":
            return Stop("not_judged", f"the agent for {task.id} could not be started", task.id)
        if pr is not None and after_head == before_head:  # nothing to push: post them now
            self._post(task, pr, trusted)
        return None

    def _post(self, task: Task, pr: PullRequest, trusted: str) -> bool:
        """Post the replies of the task's newest session, if due, once its commit is pushed.

        ``pr`` is the task's open pull request, with the head GitHub has. Return False,
        the task set aside, when one rejects a finding, or when they were left for
        another pull request. The wait is written before ``posted``, so a crash between
        the two cannot lose the rejection. Return False, the replies kept in the ledger,
        when the owner blocked the task, or when GitHub's head is a commit this clone
        does not have (then the task waits, and the others go on).
        """
        pending = self.ledger.unposted(task.id)
        if pending is None:
            return True
        if self._halted(task, trusted):
            return False
        if pending.pr != pr.number:
            why = f"session {pending.n}'s replies are for #{pending.pr}, not #{pr.number}"
            self._hold(task, why, True, pending.n)
            return False
        try:
            if pending.committed and not self.world.contains(pr.head, pending.after):
                return True  # its commit is not on GitHub yet: posted after the push
        except UnknownCommit as error:
            if error.missing != (pr.head,):  # the loop's own commit is gone: the run stops
                raise
            why = (  # only GitHub's head, pushed outside the loop: only this task waits
                f"#{pr.number}'s head {pr.head[:12]} on GitHub is not in this clone (pushed "
                f"outside the loop): `devloop run --release {task.id}` drops session "
                f"{pending.n}'s replies"
            )
            self._hold(task, why, True, pending.n)
            return False
        answered = self.world.replies(task, pr, pending.n, pending.handed)
        if not answered:
            self._hold(task, f"the agent rejected a finding on #{pr.number}", True)
        self.ledger.append("posted", task.id, n=pending.n)
        return answered

    def _judge(self, task: Task, trusted: str, head: str) -> bool | None:
        """Judge ``head``, and remember a pass as this process's own.

        Not after a session that did not exit by itself (killed by the watchdog, timed
        out, signalled, or never ended): its work is not judged until a session that
        exits has had the branch. A head that changes a path outside the task's
        ``files`` is not judged either: the task is set aside for the owner. Nor is a task
        the owner blocked.
        """
        if self._halted(task, trusted):
            return None
        if head == trusted or self.ledger.spent(task.id).last not in (None, "exited"):
            return None
        changes = self.world.changes(trusted, head)
        outside = [p for p in changes.paths if not any(fnmatchcase(p, g) for g in task.files)]
        if outside:
            shown = ", ".join(outside[:5]) + (
                f" and {len(outside) - 5} more" if outside[5:] else ""
            )
            self._hold(task, f"{head[:12]} changes paths outside its files: {shown}", True)
            return None
        verdict = self.world.judge(task, trusted, head)
        if verdict:
            self.judged[task.id] = head
        return verdict

    def _build(self, choice: Choice, trusted: str) -> Stop | None:
        """Work on the chosen task until it has a judged pass, then go to its review.

        The record is read again between the judge and the review, which writes a wait
        for a pull request merged or closed meanwhile: none for a task the owner blocked.
        """
        task = choice.task
        if choice.reason == "regression" and self.world.tasks(trusted).record(task.id).pr:
            self._hold(task, "it fails its acceptance command after it merged", True)
            return None
        if task.tier <= 2:
            missing = self.world.design(task, trusted)
            if missing:
                self._hold(task, f"it needs a design naming its reviewers: {missing}", False)
                return None
        try:
            head = self.world.prepare(task, trusted)
        except Unfinished as error:  # this task only: the others go on
            self._hold(task, str(error), True)
            return None
        if self._judge(task, trusted, head):
            return None if self._halted(task, trusted) else self._review(task, trusted)
        if task.id in self.waiting:
            return None
        stop = self._session(task, "build", None, trusted)
        if stop is not None or task.id in self.waiting:
            return stop
        if self._judge(task, trusted, self.world.head(task)):
            return None if self._halted(task, trusted) else self._review(task, trusted)
        return None  # the next turn decides: another session, or a stop

    def _review(self, task: Task, trusted: str) -> Stop | None:
        """Open, wait on and merge the task's pull request; a review session per round."""
        pr = self.world.find_pr(task)
        if pr is not None and pr.state == "merged":
            if not self.ledger.released(task.id):
                self._hold(task, f"#{pr.number} was merged outside this loop", True)
                return None
            self.world.record(task, pr.number, merged=True)
            return None
        if pr is not None and pr.state == "closed":
            self._hold(task, f"#{pr.number} was closed", True)
            return None
        try:  # reached without prepare when its pull request is open: no git there before this
            self.world.ready(task)
        except Unfinished as error:  # this task only: the others go on
            self._hold(task, str(error), True)
            return None
        head = self.world.head(task)
        if self.judged.get(task.id) != head and not self._judge(task, trusted, head):
            if task.id in self.waiting:
                return None
            if pr is None:
                return self._session(task, "build", None, trusted)
            return self._session(task, "review", pr, trusted)
        if self._halted(task, trusted):  # the judge can take minutes
            return None
        if not self.world.contains(head, trusted):
            try:
                if self.world.catch_up(task, trusted) is None:
                    self._hold(task, "its branch conflicts with the base", True)
            except Unfinished as error:  # this task only: the others go on
                self._hold(task, str(error), True)
            return None  # judged again, without a session, next turn
        if pr is None or pr.head != head:
            changes = self.world.changes(trusted, head)
            if not self._may_push_protected() and any(protected(p) for p in changes.paths):
                why = (
                    f"{head[:12]} changes a protected path; the loop pushes it only with a "
                    "token that cannot change workflows (decision 0024)"
                )
                self._hold(task, why, True)
                return None
            if self.run.tier1 == "hold" and self._tier(task, trusted, head, changes) == 1:
                why = f"{head[:12]} is tier 1: the loop never pushes it, you push and merge it"
                self._hold(task, why, True)
                return None
            self.world.push(task, head)
            if pr is None:
                opened = self._open(task, head)
                if isinstance(opened, Stop):
                    return opened
                pr = opened
        if not self._post(task, replace(pr, head=head), trusted):  # pushed: now its replies
            return None
        self.world.record(task, pr.number, merged=False)
        return self._decide(task, trusted, pr, head)

    def _decide(self, task: Task, trusted: str, pr: PullRequest, head: str) -> Stop | None:
        """Wait for the reviewers on ``head``, then merge, set aside or start a round."""
        changes = self.world.changes(trusted, head)
        tier = self._tier(task, trusted, head, changes)
        checks = self._wait(task, trusted, pr, head, tier)
        if checks == "blocked":  # blocked during the wait: set aside, not a stop
            why = f"#{pr.number}'s reviewers had not finished: {task.id} is judged again"
            self.world.warn(f"{why} once unblocked")
            return None
        if checks is None:  # the read that found it not blocked decided (no second read)
            minutes = self.run.review_wait_minutes
            why = f"the reviewers of #{pr.number} did not finish within {minutes} minutes"
            return Stop("not_judged", why, task.id)
        if checks.gate != "success":
            return self._session(task, "review", pr, trusted)
        if self._halted(task, trusted):  # nothing asked, held or merged for a blocked task
            return None
        if self.world.rejected(pr):  # read on GitHub: it survives a crash after posting
            self._hold(task, f"a finding on #{pr.number} was rejected", True)
            return None
        if tier not in self.run.merge_tiers:
            self._hold(task, f"#{pr.number} is tier {tier}: you merge it", True)
            return None
        if tier in self.council_tiers and checks.council != "success":
            why = f"#{pr.number} needs a passing Council review (it is {checks.council})"
            self._hold(task, why, True)
            return None
        return self._merge(task, pr, head, tier, changes.paths)

    def _tier(self, task: Task, trusted: str, head: str, changes: Changes | None = None) -> int:
        """Return the tier ``head`` is merged as: the riskiest of the task's and its paths'.

        Tier 1 (a protected path such as ``.github/``, a file a gate or the acceptance
        command names, a tier-1 path, or a tier-1 task) is never merged by the loop, and
        with ``run.tier1 = "hold"`` never pushed: a push runs the pushed tree's workflows
        with the owner's token.
        """
        changes = changes or self.world.changes(trusted, head)
        return effective_tier(
            task, changes.paths, self.tiers, changes.added, self.run.gates, changes.submodules
        )

    @staticmethod
    def _may_push_protected() -> bool:
        """Return whether the loop may push a head that changes a protected path: never yet.

        A pushed workflow (``.github/``) runs with the repository's secrets under the
        owner's token before anyone reviews it, so the owner answered "Never, until
        scoped token" (decision 0024). This is the one place to relax that, once the loop
        pushes with a token that cannot change workflows (decision 0023, answer 9).
        """
        return False

    def _open(self, task: Task, head: str) -> PullRequest | Stop:
        """Open the task's pull request once: read before, and after a failed write."""
        try:
            self.world.open_pr(task, head)
        except WorldError:
            pass  # it may have been opened all the same: the read below says
        found = self.world.find_pr(task)
        if found is None or found.state != "open":
            return Stop("not_judged", f"{task.id}'s pull request could not be opened", task.id)
        return found

    def _wait(
        self, task: Task, trusted: str, pr: PullRequest, head: str, tier: int
    ) -> Checks | Literal["blocked"] | None:
        """Look at the statuses at most ``ceil(wait / poll)`` times; None if still pending.

        After each pending look the task's record is read again: "blocked" when the owner
        blocked it, so the wait ends at once. A failed read raises, as :meth:`_halted` says.
        """
        polls = math.ceil(self.run.review_wait_minutes * 60 / self.run.poll_seconds)
        for poll in range(polls):
            checks = self.world.checks(pr, head, tier)
            if checks.gate != "pending":
                return checks
            if self._halted(task, trusted):
                return "blocked"
            if poll + 1 < polls:
                self.world.wait(self.run.poll_seconds)
        return None

    def _merge(
        self, task: Task, pr: PullRequest, head: str, tier: int, paths: Sequence[str] = ()
    ) -> Stop | None:
        """Ask the owner, read the base again, merge at ``head`` only, then read again.

        A tier in ``run.confirm_tiers`` (all three by default: decision 0017, attended
        until sessions are isolated) merges only on a typed ``yes``; with no terminal to
        ask on, the run stops. A tier not listed merges with no yes (decision 0024). A
        tier outside ``run.merge_tiers``, or tier 1 unless ``run.tier1`` is ``merge``,
        never merges here, whatever path led here. A base that moved while
        the loop waited is not in ``head``'s history: the next turn catches up and
        judges again, so the merge commit's tree is always a judged tree.
        """
        if self.judged.get(task.id) != head:
            return Stop("not_judged", f"{head[:12]} was not judged by this run", task.id)
        if tier not in self.run.merge_tiers or (tier == 1 and self.run.tier1 != "merge"):
            self._hold(task, f"#{pr.number} is tier {tier}: you merge it", True)
            return None
        pending = self.ledger.unposted(task.id)
        if pending is not None:  # never merged with a finding left unanswered
            why = f"the replies of its session {pending.n} are not posted"
            self._hold(task, why, True, pending.n)
            return None
        if tier in self.run.confirm_tiers:
            answer = self.world.confirm(task, pr, head, tier, paths)
            # Read before the answer is handled: a "no" to a task blocked meanwhile must
            # not write a wait that unblocking alone would not lift.
            if self._halted(task, self.world.trusted()):
                return None
            if answer == "no terminal":
                why = f"#{pr.number} is ready to merge, and a run with no terminal never merges"
                return Stop("owner", why, task.id)
            if answer != "yes":
                self._hold(task, f"you did not confirm the merge of #{pr.number}", True)
                return None
        if not self.world.contains(head, self.world.trusted()):
            return None
        try:
            self.world.merge(pr, head)
        except WorldError as error:
            # It may have merged all the same, by this call or by someone else: the
            # loop cannot tell which, so a merged pull request now waits for the owner.
            found = self.world.find_pr(task)
            if found is not None and found.state == "merged":
                why = f"#{pr.number} shows merged, but the merge call failed ({error})"
                self._hold(task, why, True)
                return None
            return Stop("not_judged", f"#{pr.number} could not be merged at {head[:12]}", task.id)
        found = self.world.find_pr(task)
        if found is None or found.state != "merged" or found.head != head:
            return Stop("not_judged", f"#{pr.number} did not merge at {head[:12]}", task.id)
        self.world.record(task, pr.number, merged=True)
        return None


@contextmanager
def _held() -> Iterator[None]:
    """Drop Ctrl-C, SIGTERM and a hangup while the stop is written.

    The run is stopping already: a signal then must not cut the ledger's stop or the
    note in half, so the stop decided is written whole and returned. Only a default
    handler (SIG_DFL, Python's Ctrl-C handler, or ``devloop run``'s that raises) is
    replaced: a signal the caller ignores stays ignored, and a caller's own handler keeps
    it. Everything is put back after. Off the main thread nothing is installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def drop(number: int, frame: FrameType | None) -> None:
        """Drop the signal: the stop being written ends the run."""

    before = {number: signal.getsignal(number) for number in STOPPING}
    for number, handler in before.items():
        if handler in (signal.SIG_DFL, signal.default_int_handler, raise_stopped):
            signal.signal(number, drop)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
