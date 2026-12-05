"""Boxes: where an agent session, a judgment or a gate runs, and the states each goes through.

A box is one run of untrusted work (decision 0023; design in ``docs/isolation.md``). The
loop gives it a bundle of the head to work on and data files, runs one command in it,
takes its work back as a bundle under a byte cap, then reaps and destroys it:

    absent -> recorded -> prepared -> running -> ended -> exported -> reaped -> destroyed
    any state but destroyed -> failed -> destroyed

:class:`Box` is what a backend does; :class:`Boxes` is the loop's side, which records
every move in the run ledger and refuses any other. ``recorded`` is on disk before the
backend first sees a box, and every other move is recorded after the backend made it,
so a loop killed at any point leaves the box named, and the next start's sweep
destroys it. A backend error makes a box ``failed``: its work is not judged.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import NoReturn, Protocol, TypeVar

from devloop.run.api import Ended
from devloop.run.ledger import BOX_KINDS, BoxSeen, Ledger

T = TypeVar("T")
_LINE = ("recorded", "prepared", "running", "ended", "exported", "reaped", "destroyed")
#: Every move a box may make. ``destroyed -> recorded`` uses the same slot again, for
#: example a judgment retried after a crash.
MOVES: frozenset[tuple[str, str]] = frozenset(
    {("absent", "recorded"), ("destroyed", "recorded"), ("failed", "destroyed")}
    | set(zip(_LINE, _LINE[1:], strict=False))
    | {(state, "failed") for state in _LINE[:-1]}
)
#: The most bytes of tree status a box may hand back.
MAX_STATUS = 1 << 20


class BoxError(Exception):
    """A backend could not do what it was asked for a box."""


class BoxFailed(Exception):
    """A box failed: its work is not judged, and the run stops (exit 3)."""


@dataclass(frozen=True)
class Ran:
    """How the command in a box ended, and its exit status when it exited."""

    how: Ended
    code: int | None


@dataclass(frozen=True)
class Exported:
    """What a box hands back: its new commits as a bundle (None: none), and its tree status."""

    bundle: bytes | None
    status: str


class Box(Protocol):
    """A box backend: the launcher's verbs. Each raises :class:`BoxError` when it cannot."""

    name: str
    #: Whether the work runs apart from the owner; a backend that is not says so on start.
    isolated: bool

    def prepare(self, box: str, bundle: bytes, given: str, files: Mapping[str, bytes]) -> None:
        """Make ``box``: a clone of ``bundle`` at ``given``, with ``files`` beside it."""

    def run(self, box: str, argv: Sequence[str], seconds: float) -> Ran:
        """Run ``argv`` in the box, stopping it after ``seconds``."""

    def export(self, box: str, cap: int) -> Exported:
        """Return the box's commits since ``given`` and its tree status, refusing over ``cap``."""

    def reap(self, box: str) -> None:
        """Stop every process the box started; raise BoxError if any is left."""

    def destroy(self, box: str) -> None:
        """Remove the box; a box already gone is no error."""

    def present(self) -> list[str]:
        """Return the id of every box the backend holds."""


def box_id(clone: str, task: str | None, n: int, kind: str) -> str:
    """Return the id of the box for ``kind`` of session ``n`` of ``task`` in ``clone``."""
    if kind not in BOX_KINDS:
        raise ValueError(f"unknown box kind {kind!r}")
    key = "\0".join((clone, task or "", str(n), kind)).encode()
    return f"{kind}-{hashlib.sha256(key).hexdigest()[:40]}"


class Boxes:
    """The loop's boxes: every move checked against :data:`MOVES` and recorded in the ledger."""

    def __init__(
        self, ledger: Ledger, backend: Box, clone: str, warn: Callable[[str], None]
    ) -> None:
        """Run boxes of ``clone`` on ``backend``, recording them in ``ledger``."""
        self.ledger, self.backend, self.clone, self.warn = ledger, backend, clone, warn

    def _seen(self, box: str) -> BoxSeen:
        """Return what the ledger says of ``box``; it must name it."""
        seen = self.ledger.boxes().get(box)
        if seen is None:
            raise BoxFailed(f"box {box} is not in the run ledger")
        return seen

    def _record(self, seen: BoxSeen, box: str, state: str, **fields: object) -> None:
        """Record that ``box`` is now in ``state``, if the move is a legal one."""
        if (seen.state, state) not in MOVES:
            raise BoxFailed(f"box {box} cannot go from {seen.state} to {state}")
        self.ledger.append(
            "box", seen.task, n=seen.n, box=box, kind=seen.kind, state=state, **fields
        )

    def _step(self, box: str, state: str, act: Callable[[], T]) -> T:
        """Have the backend ``act`` on ``box``, then record ``state``; a failure fails the box."""
        seen = self._seen(box)
        if (seen.state, state) not in MOVES:
            raise BoxFailed(f"box {box} cannot go from {seen.state} to {state}")
        try:
            result = act()
        except BoxError as error:
            self._fail(box, seen, str(error))
        self._record(seen, box, state)
        return result

    def _fail(self, box: str, seen: BoxSeen, why: str) -> NoReturn:
        """Mark ``box`` failed, reap and destroy it, and stop: its work is not judged.

        A box that cannot be reaped or destroyed stays ``failed``, for the next sweep.
        """
        self._record(seen, box, "failed")
        try:
            self.backend.reap(box)
            self.backend.destroy(box)
        except BoxError as error:
            raise BoxFailed(f"box {box} failed ({why}) and cannot be removed: {error}") from error
        self._record(self._seen(box), box, "destroyed")
        raise BoxFailed(f"box {box} failed: {why}")

    def start(self) -> None:
        """Begin a run: say if boxes are not isolated, then sweep what a last run left."""
        if not self.backend.isolated:
            self.warn(
                f"Sessions are not isolated: the {self.backend.name} box runs them as you, "
                "and they can change anything you can."
            )
        self.sweep()

    def sweep(self) -> None:
        """Reap and destroy every box not destroyed, named in the ledger or not.

        A box the ledger names becomes ``failed`` first: its work is not judged. One it
        does not name is destroyed and named in a warning. A box that cannot be reaped
        or destroyed stops the run.
        """
        named = self.ledger.boxes()
        try:
            held = set(self.backend.present())
        except BoxError as error:
            raise BoxFailed(f"the boxes left by a run cannot be listed: {error}") from error
        for box in sorted(held | {b for b, s in named.items() if s.state != "destroyed"}):
            seen = named.get(box)
            if seen is None:
                self.warn(f"Box {box} was not named by the run ledger; it is destroyed.")
            elif seen.state == "destroyed":
                self.warn(
                    f"Box {box} was destroyed in the run ledger but is still held; "
                    "it is destroyed again."
                )
            elif seen.state != "failed":
                self._record(seen, box, "failed")
            try:
                self.backend.reap(box)
                self.backend.destroy(box)
            except BoxError as error:
                raise BoxFailed(f"box {box} left by a run cannot be removed: {error}") from error
            if seen is not None and seen.state != "destroyed":
                self._record(self._seen(box), box, "destroyed")

    def open(self, task: str | None, n: int, kind: str) -> str:
        """Record a new box for ``kind`` of session ``n`` of ``task``; return its id."""
        box = box_id(self.clone, task, n, kind)
        was = self.ledger.boxes().get(box)
        self._record(was or BoxSeen(task, n, kind, "absent"), box, "recorded")
        return box

    def prepare(self, box: str, bundle: bytes, given: str, files: Mapping[str, bytes]) -> None:
        """Make the box, with a clone of ``bundle`` at ``given`` and the data ``files``."""
        self._step(box, "prepared", lambda: self.backend.prepare(box, bundle, given, files))

    def run(self, box: str, argv: Sequence[str], seconds: float) -> Ran:
        """Run ``argv`` in the box for at most ``seconds``; return how it ended.

        ``running`` is recorded before the command starts, so a crash while it runs
        leaves the box for the next sweep.
        """
        self._record(self._seen(box), box, "running")
        seen = self._seen(box)
        try:
            ran = self.backend.run(box, argv, seconds)
        except BoxError as error:
            self._fail(box, seen, str(error))
        self._record(seen, box, "ended", how=ran.how)
        return ran

    def finish(self, box: str, cap: int) -> Exported:
        """Take the box's work back, under ``cap`` bytes, and reap it; return the work.

        The work is returned only once the box is reaped, so nothing it started still runs
        when the loop looks at it.
        """
        out = self._step(box, "exported", lambda: _capped(self.backend.export(box, cap), cap))
        self._step(box, "reaped", lambda: self.backend.reap(box))
        return out

    def destroy(self, box: str) -> None:
        """Remove a reaped box."""
        self._step(box, "destroyed", lambda: self.backend.destroy(box))


def _capped(out: Exported, cap: int) -> Exported:
    """Return ``out`` if within ``cap`` and :data:`MAX_STATUS` bytes; raise BoxError if not."""
    if len(out.bundle or b"") > cap:
        raise BoxError(f"the box handed back a bundle over the cap ({cap} bytes)")
    if len(out.status.encode()) > MAX_STATUS:
        raise BoxError(f"the box handed back a tree status over the cap ({MAX_STATUS} bytes)")
    return out
