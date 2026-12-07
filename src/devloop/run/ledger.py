"""The run ledger: every session ``devloop run`` started, what it cost, and every stop.

The ledger is ``<git common dir>/devloop/run/ledger.jsonl``, outside the work tree like
the task records (decision 0014), one JSON event per line, only ever appended by the
loop. The budget is counted from it, so stopping and starting ``devloop run`` again does
not reset a task's sessions or tokens.

A session's ``start`` is written and flushed to disk before the agent starts, so a
harness that is killed still counts the session; with no ``end`` its tokens are not
known. A review session's ``end`` holds the threads it was handed, with each one's last
comment then, and the head it left, until a ``posted`` event says its replies are on
GitHub, so a crash does not lose them.
Within a run, the file must be exactly the bytes this process read and wrote: any
other byte, appended or changed, stops the run. Between runs, ``ledger.seal`` holds the
length and hash of the last state the loop wrote, and a ledger that matches neither it
nor the write it was about to make stops the next run.

This is detection, not protection: until sessions are isolated (decision 0017), a
session runs as the owner and can rewrite the ledger and its seal together, or delete
both, which starts the budget again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeGuard

from devloop.run.api import holding

VERSION = 1
EVENTS = ("start", "end", "stop", "accept-unknown", "wait", "release", "posted", "dropped", "box")
#: A box's id, its kinds, and the states a ``box`` event records (``devloop.run.box``).
BOX_ID = re.compile(r"[a-z0-9-]{1,80}")
BOX_KINDS = ("build", "review", "judge", "verify", "env")
BOX_STATES = (
    "recorded",
    "prepared",
    "running",
    "ended",
    "exported",
    "reaped",
    "destroyed",
    "failed",
)
#: The most thread ids one review session's replies may name in the ledger.
MAX_THREADS = 1000
#: Cache reads count this much of a token (decision 0017, answer 5).
CACHE_READ_WEIGHT = 0.1


class LedgerError(Exception):
    """The ledger cannot be read, is not valid, or changed outside this loop."""


@dataclass(frozen=True)
class Spent:
    """One task's spend: sessions started, tokens known, and what is not known."""

    sessions: int = 0
    tokens: int = 0
    #: Sessions whose tokens are not known (no ``end``, or the tool reported none),
    #: not yet accepted by the owner: while there is one, the token cap is not judged.
    unknown: tuple[int, ...] = ()
    #: Sessions in a row, the newest last, that made no progress.
    no_progress: int = 0
    #: How the newest session ended; ``unknown`` when it has no end; None: no session yet.
    last: str | None = None


@dataclass(frozen=True)
class Pending:
    """A review session's replies, not yet posted: where to, and after which push."""

    #: The session's number, its pull request and the threads it was handed.
    n: int
    pr: int
    threads: frozenset[str]
    #: The head the session left, and whether it made a commit (then it waits for a push).
    after: str
    committed: bool
    #: Each handed thread's last comment then: the session's reply is looked for only
    #: after it. A thread not here (none was read, or a ledger written before) has none.
    last: Mapping[str, str] = field(default_factory=dict)

    @property
    def handed(self) -> dict[str, str]:
        """Return each handed thread with its last comment then; empty when none is known."""
        return {thread: self.last.get(thread, "") for thread in sorted(self.threads)}


def _text(value: object) -> bool:
    """Return whether ``value`` is a text the ledger keeps as an id: 1 to 200 characters."""
    return isinstance(value, str) and 0 < len(value) <= 200


def _replies_ok(value: object) -> bool:
    """Return whether ``value`` is an ``end`` event's ``replies`` field as the loop writes it."""
    keys = {"pr", "threads", "after", "committed"}
    if not isinstance(value, dict) or set(value) - {"last"} != keys:
        return False
    threads, after, last = value["threads"], value["after"], value.get("last", {})
    return (
        _number(value["pr"])
        and isinstance(threads, list)
        and len(threads) <= MAX_THREADS
        and all(_text(t) for t in threads)
        and isinstance(last, dict)
        and set(last) <= set(threads)
        and all(_text(c) for c in last.values())
        and isinstance(after, str)
        and 0 < len(after) <= 100
        and after.isprintable()
        and isinstance(value["committed"], bool)
    )


@dataclass(frozen=True)
class BoxSeen:
    """A box the ledger names: its task and session number, its kind and its newest state."""

    task: str | None
    n: int
    kind: str
    state: str


def _box_ok(event: dict[str, object]) -> bool:
    """Return whether a ``box`` event names a box id, a kind, a state and a session number."""
    box = event.get("box")
    return (
        isinstance(box, str)
        and BOX_ID.fullmatch(box) is not None
        and event.get("kind") in BOX_KINDS
        and event.get("state") in BOX_STATES
        and _number(event.get("n"))
    )


def _state(data: bytes) -> dict[str, object]:
    """Return what the seal says about ``data``: its length and hash."""
    return {"length": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _number(value: object) -> TypeGuard[int]:
    """Return whether ``value`` is a whole number of zero or more (a bool is not)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _replies_at_end(event: dict[str, object]) -> bool:
    """Return whether an event's ``replies`` field is on an ``end`` and well formed."""
    return event["event"] == "end" and _replies_ok(event["replies"])


def _valid(event: object) -> bool:
    """Return whether ``event`` is a run event as the loop writes it, read or about to be."""
    return (
        isinstance(event, dict)
        and event.get("v") == VERSION
        and event.get("event") in EVENTS
        and isinstance(event.get("task"), str | None)
        and ("n" not in event or _number(event["n"]))
        and (event["event"] not in ("posted", "dropped") or _number(event.get("n")))
        and ("replies" not in event or _replies_at_end(event))
        and (event["event"] != "box" or _box_ok(event))
    )


class Ledger:
    """The append-only ledger at ``path``, with its seal beside it."""

    def __init__(self, path: Path) -> None:
        """Use the ledger at ``path``; nothing is read until asked."""
        self.path = path
        self.seal = path.with_name(path.name + ".seal")
        #: The bytes this process read (once, checked against the seal) and wrote.
        self._seen: bytes | None = None

    def _bytes(self) -> bytes:
        """Return the file's bytes; none when it does not exist."""
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return b""
        except OSError as error:
            raise LedgerError(f"the run ledger {self.path} cannot be read: {error}") from error

    def _sealed(self, data: bytes) -> bytes:
        """Return ``data`` if it is a state the loop wrote; raise LedgerError if not.

        A write the seal announced and a crash cut short (the state before, then the
        start of the announced bytes, no more) is undone: the file is cut back to the
        state before it, so the next append starts on a line of its own.
        """
        try:
            seal = json.loads(self.seal.read_text(encoding="ascii"))
        except FileNotFoundError:
            if data:
                raise LedgerError(
                    f"{self.path} has no seal: it was not written by the loop"
                ) from None
            return data
        except (OSError, ValueError) as error:
            raise LedgerError(f"the ledger's seal {self.seal} cannot be read") from error
        if not isinstance(seal, dict):
            raise LedgerError(f"the ledger's seal {self.seal} is not a seal")
        now, upcoming, pending = seal.get("now"), seal.get("next"), seal.get("pending")
        if _state(data) in (now, upcoming):
            return data
        cut = now.get("length") if isinstance(now, dict) else None
        if (  # a crash in the middle of the write the seal announced
            isinstance(cut, int)
            and isinstance(pending, str)
            and cut < len(data) < cut + len(pending)
            and _state(data[:cut]) == now
            and pending.encode("ascii").startswith(data[cut:])
        ):
            try:
                with open(self.path, "r+b") as out:
                    out.truncate(cut)
                    os.fsync(out.fileno())
            except OSError as error:
                raise LedgerError(f"{self.path}: a cut-short write cannot be undone") from error
            return data[:cut]
        raise LedgerError(
            f"{self.path} is not what the loop last wrote (its seal says otherwise): "
            "it was changed between runs"
        )

    def _current(self) -> bytes:
        """Return the ledger, which must be exactly what this run has seen."""
        data = self._bytes()
        if self._seen is None:
            data = self._sealed(data)
            self._seen = data
        elif data != self._seen:
            raise LedgerError(f"{self.path} changed under this run: a byte the loop did not write")
        return data

    def check(self) -> None:
        """Raise LedgerError unless the ledger is exactly what this run read and wrote."""
        self._current()

    def events(self) -> list[dict[str, object]]:
        """Return every event, oldest first.

        A last line with no line end was cut short by a crash and is left out: every
        ``start`` is complete on disk before its agent runs, so nothing that cost
        anything is lost. Any other line that is not a valid event makes the ledger
        unreadable, never empty.
        """
        events = []
        for number, line in enumerate(self._current().split(b"\n")[:-1], start=1):
            try:
                event = json.loads(line)
            except ValueError as error:
                raise LedgerError(f"{self.path} line {number} is not JSON") from error
            if not _valid(event):
                raise LedgerError(f"{self.path} line {number} is not a run event")
            events.append(event)
        return events

    def _seal_as(self, now: bytes, pending: bytes | None) -> None:
        """Replace the seal in one step: the state now, and the bytes about to be appended."""
        text = json.dumps(
            {
                "now": _state(now),
                "next": pending and _state(now + pending),
                "pending": pending and pending.decode("ascii"),
            }
        )
        temporary = self.seal.with_name(self.seal.name + ".part")
        with open(temporary, "w", encoding="ascii") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, self.seal)
        self._sync_folder()  # the seal's new name is durable only once its folder is

    def _sync_folder(self) -> None:
        """Flush the ledger's folder to disk, so a name just made or replaced there stays."""
        folder = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    def append(self, event: str, task: str | None, **fields: object) -> None:
        """Append one event and flush it, and its seal, to disk before returning.

        Ctrl-C, SIGTERM or a hangup during the write is delivered once it is done.
        """
        if event not in EVENTS:
            raise ValueError(f"unknown run event {event!r}")
        record = {"v": VERSION, "event": event, "task": task, **fields}
        if not _valid(record):  # never write what the next read would refuse
            raise LedgerError(f"{self.path}: the {event} event to append is not a run event")
        line = json.dumps(record, sort_keys=True)
        data = line.encode("ascii") + b"\n"
        before = self._current()
        try:
            # A stop between the write and ``_seen`` would make the next append read
            # this event as a byte the loop did not write: it is held until both agree.
            with holding(deliver=True):
                self.path.parent.mkdir(parents=True, exist_ok=True)
                created = not self.path.exists()
                self._seal_as(before, data)
                handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with open(handle, "ab", buffering=0) as out:  # one unbuffered write
                    if out.write(data) != len(data):
                        raise LedgerError(f"{self.path}: an event was cut short")
                    os.fsync(out.fileno())
                if created:  # the new file's name is durable only once its folder is
                    self._sync_folder()
                self._seen = before + data
                self._seal_as(self._seen, None)
        except OSError as error:
            raise LedgerError(f"the run ledger {self.path} cannot be written: {error}") from error

    def spent(self, task: str) -> Spent:
        """Return ``task``'s spend, counted from every event so far.

        Tokens are weighted as the ``end`` event recorded them. A second ``end`` for one
        session makes the ledger unreadable: the first is the one that counts.
        """
        started: list[int] = []
        ended: dict[int, dict[str, object]] = {}
        accepted: set[int] = set()
        for event in self.events():
            number = event.get("n")
            if event["task"] != task or not isinstance(number, int):
                continue
            if event["event"] == "start":
                started.append(number)
            elif event["event"] == "end":
                if number in ended:
                    raise LedgerError(f"{self.path}: session {number} of {task} ends twice")
                ended[number] = event
            elif event["event"] == "accept-unknown":
                accepted.add(number)
        tokens, unknown = 0, []
        for number in started:
            count = ended.get(number, {}).get("tokens")
            if _number(count):
                tokens += count
            elif number not in accepted:
                unknown.append(number)
        streak = 0
        for number in reversed(started):
            if ended.get(number, {}).get("progress") is True:
                break
            streak += 1
        last = None
        if started:
            ended_as = ended.get(started[-1], {}).get("ended")
            last = ended_as if isinstance(ended_as, str) else "unknown"
        return Spent(len(started), tokens, tuple(unknown), streak, last)

    def waiting(self) -> dict[str, str]:
        """Return each task that waits for the owner, with why: a ``wait`` not released."""
        waits: dict[str, str] = {}
        for event in self.events():
            task = event["task"]
            if isinstance(task, str) and event["event"] == "wait":
                waits[task] = str(event.get("reason", ""))
            elif isinstance(task, str) and event["event"] == "release":
                waits.pop(task, None)
        return waits

    def released(self, task: str) -> bool:
        """Return whether the owner's newest word on ``task`` is a ``release``."""
        last = None
        for event in self.events():
            if event["task"] == task and event["event"] in ("wait", "release"):
                last = event["event"]
        return last == "release"

    def _replies(self, task: str) -> tuple[Pending | None, Pending | None, Pending | None]:
        """Return the task's newest session's replies: due, released but not dropped, held.

        Only the newest session counts: a later session supersedes an earlier one's
        replies. A ``wait`` naming a session (``n``) is about its replies; a ``release``
        after it lets the owner go on without them, and they stay due until a
        ``dropped`` event records it. Due replies are also held when the task has an open
        wait (a ``wait`` with no ``release`` since) that does not name their session:
        they are posted once the owner releases it. A ``posted`` or ``dropped`` event for
        a session whose ``end`` holds no replies makes the ledger unreadable, never
        "nothing due".
        """
        newest: int | None = None
        replies: dict[int, Pending] = {}
        done: set[int] = set()  # posted or dropped
        released: set[int] = set()
        waiting_on: int | None = None
        open_wait = False
        for event in self.events():
            number, found, kind = event.get("n"), event.get("replies"), event["event"]
            if event["task"] != task:
                continue
            if kind == "release":
                open_wait = False
                if waiting_on is not None:
                    released.add(waiting_on)
                    waiting_on = None
            elif kind == "wait":
                open_wait = True
            if not isinstance(number, int):
                continue
            if kind == "start":
                newest = number
            elif kind == "end" and isinstance(found, dict):  # checked by events()
                threads = frozenset(str(t) for t in found["threads"])
                after, committed = str(found["after"]), found["committed"] is True
                last = {str(t): str(c) for t, c in found.get("last", {}).items()}
                pr = int(found["pr"])
                replies[number] = Pending(number, pr, threads, after, committed, last)
            elif kind in ("posted", "dropped"):
                if number not in replies:
                    raise LedgerError(f"{self.path}: {task}'s session {number} left no replies")
                done.add(number)
            elif kind == "wait":
                waiting_on = number
        if newest is None or newest not in replies or newest in done:
            return None, None, None
        if newest in released:
            return None, replies[newest], None
        held = open_wait and waiting_on != newest
        return replies[newest], None, replies[newest] if held else None

    def unposted(self, task: str) -> Pending | None:
        """Return the replies of the task's newest session, if they are due and not posted."""
        return self._replies(task)[0]

    def released_replies(self, task: str) -> Pending | None:
        """Return the replies the owner released the task from, not yet recorded dropped."""
        return self._replies(task)[1]

    def held(self, task: str) -> Pending | None:
        """Return replies due that the task's open wait holds without naming them.

        They are posted once the owner releases it. A wait that names their session is
        about them: its release drops them, so they are not held.
        """
        return self._replies(task)[2]

    def boxes(self) -> dict[str, BoxSeen]:
        """Return each box the ledger names, with its newest state.

        A box keeps its task, session number and kind: an event that names it with
        another makes the ledger unreadable.
        """
        found: dict[str, BoxSeen] = {}
        for event in self.events():
            if event["event"] != "box":
                continue
            box, task = str(event["box"]), event["task"]
            seen = BoxSeen(
                task if isinstance(task, str) else None,
                int(str(event["n"])),
                str(event["kind"]),
                str(event["state"]),
            )
            was = found.get(box)
            if was is not None and (was.task, was.n, was.kind) != (seen.task, seen.n, seen.kind):
                raise LedgerError(f"{self.path}: box {box} changes its task, number or kind")
            found[box] = seen
        return found

    def next_number(self, task: str) -> int:
        """Return the number the task's next session gets: one more than any so far."""
        numbers = [0]
        for event in self.events():
            number = event.get("n")
            if event["task"] == task and isinstance(number, int):
                numbers.append(number)
        return max(numbers) + 1


def weighted(input_: int, output: int, cache_read: int, cache_write: int) -> int:
    """Return a session's tokens as the budget counts them (decision 0017, answer 5)."""
    return input_ + output + cache_write + round(CACHE_READ_WEIGHT * cache_read)
