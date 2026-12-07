"""Stopping signals: Ctrl-C, SIGTERM and a hangup, where ``devloop run`` must not be cut.

:func:`holding` holds them while a block runs. :func:`run`, which the loop's git and gh
calls use, holds them only while ``Popen`` starts the child: a stop raised inside
``Popen`` would leave the child just started running and unreaped. Once the child is
known, a stop kills and reaps it before it goes on, and another stop meanwhile waits
until the child is reaped.
"""

from __future__ import annotations

import signal
import subprocess
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Any, Literal, NoReturn, overload

#: A signal's handler, as ``signal.getsignal`` returns it.
_Handler = Callable[[int, FrameType | None], Any] | int | None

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
def holding(deliver: bool) -> Iterator[list[int]]:
    """Hold Ctrl-C, SIGTERM and a hangup while the block runs, so it is never cut short.

    Only a default handler (SIG_DFL, Python's Ctrl-C handler, or :func:`raise_stopped`)
    is replaced, by one that notes the signal: a signal the caller ignores stays ignored,
    and a caller's own handler keeps it. The handlers are put back after, also when
    setting them failed partway; then, when ``deliver``, the first signal noted goes to
    its handler, as if it came just then. Yields the signals noted so far, as a list
    that fills as they come. Off the main thread nothing is installed.
    """
    noted: list[int] = []
    if threading.current_thread() is not threading.main_thread():
        yield noted
        return

    def note(number: int, frame: FrameType | None) -> None:
        """Note the signal; it is delivered, or dropped, once the block is done."""
        noted.append(number)

    before = {number: signal.getsignal(number) for number in STOPPING}
    try:
        for number, handler in before.items():
            if handler in (signal.SIG_DFL, signal.default_int_handler, raise_stopped):
                signal.signal(number, note)
        yield noted
    finally:
        _put_back(before)
        if deliver and noted:
            signal.raise_signal(noted[0])


def _put_back(before: Mapping[signal.Signals, _Handler]) -> None:
    """Put back every handler in ``before``, with the stopping signals blocked meanwhile.

    A stop that comes while they are put back waits until all of them are, then goes to
    its own handler. The mask holds for the main thread only, so a stop sent to another
    thread can still run its handler here. When it runs at a ``signal.signal`` call,
    before that call sets anything, the handler is set again until it takes (each stop
    runs once, so this ends) and the rest are put back too. Between two calls it cuts
    the loop short, a gap no loop can close. The mask is put back in every case, and the
    first error is raised last.
    """
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
    first: BaseException | None = None
    try:
        for number, handler in before.items():
            put = signal.SIG_DFL if handler is None else handler
            while True:
                try:
                    signal.signal(number, put)
                except (KeyboardInterrupt, Stopped) as error:  # a stop ran first: again
                    first = error if first is None else first
                    continue
                except BaseException as error:  # it cannot be set: go on with the rest
                    first = error if first is None else first
                break
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
    if first is not None:
        raise first


@overload
def run(
    args: Sequence[str],
    *,
    text: Literal[True],
    capture_output: bool = False,
    check: bool = False,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]: ...


@overload
def run(
    args: Sequence[str],
    *,
    text: Literal[False] = False,
    input: bytes | None = None,
    capture_output: bool = False,
    check: bool = False,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[bytes]: ...


def run(
    args: Sequence[str],
    *,
    text: bool = False,
    input: bytes | None = None,
    capture_output: bool = False,
    check: bool = False,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[Any]:
    """Run ``args`` as ``subprocess.run`` does, with stopping signals held only at the start.

    A stop while ``Popen`` starts the child is held; once the child is known it is
    killed and reaped, then the stop goes to its handler (so even a SIGTERM at its
    default, which ends the process, leaves no child behind). A stop after that is
    raised at once. On any exception once the child is known (a stop, also one while the
    hold puts its handlers back, or the timeout) the child is killed and reaped. A stop
    held while the start fails is raised, not lost. Raises ``subprocess.TimeoutExpired``
    after ``timeout`` seconds and, when ``check``, ``subprocess.CalledProcessError`` for a
    non-zero exit.
    """
    pipe = subprocess.PIPE if capture_output else None
    child: subprocess.Popen[Any] | None = None
    held: list[int] = []
    try:
        with holding(deliver=False) as held:
            child = subprocess.Popen(
                args,
                stdin=subprocess.PIPE if input is not None else None,
                stdout=pipe,
                stderr=pipe,
                text=text,
                env=env,
                cwd=cwd,
            )
        if held:  # the stop held while the child started: the child goes first
            _reap(child)
            signal.raise_signal(held.pop(0))
        stdout, stderr = child.communicate(input, timeout=timeout)
    except BaseException:
        if child is not None:
            _reap(child)
        if held:  # held while the start failed: the stop goes out, not only the error
            signal.raise_signal(held.pop(0))
        raise
    finally:
        if child is not None:
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()
    done = subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)
    if check:
        done.check_returncode()
    return done


def _reap(child: subprocess.Popen[Any]) -> None:
    """Kill ``child`` and wait for it, so it is neither left running nor a zombie.

    Stopping signals are held meanwhile, and the first one comes once the child is
    reaped: another stop never cuts the kill or the wait short.
    """
    with holding(deliver=True):
        child.kill()
        child.wait()
