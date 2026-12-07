"""Stopping signals: Ctrl-C, SIGTERM and a hangup, where ``devloop run`` must not be cut.

:func:`holding` holds them while a block runs. :func:`run`, which the loop's git and gh
calls use, holds them only while ``Popen`` starts the child: a stop raised inside
``Popen`` would leave the child just started running and unreaped. A stop held then is
raised as soon as the child is known, and the child is killed and reaped.
"""

from __future__ import annotations

import signal
import subprocess
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import Any, Literal, NoReturn, overload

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
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
        if deliver and noted:
            signal.raise_signal(noted[0])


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

    A stop while ``Popen`` starts the child is raised once the child is known; a stop
    after that is raised at once. On any exception after the start (a stop, or the
    timeout) the child is killed and reaped, as ``subprocess.run`` does. Raises
    ``subprocess.TimeoutExpired`` after ``timeout`` seconds and, when ``check``,
    ``subprocess.CalledProcessError`` for a non-zero exit.
    """
    pipe = subprocess.PIPE if capture_output else None
    noted: list[int] = []
    try:
        with holding(deliver=False) as noted:
            child = subprocess.Popen(
                args,
                stdin=subprocess.PIPE if input is not None else None,
                stdout=pipe,
                stderr=pipe,
                text=text,
                env=env,
                cwd=cwd,
            )
    except BaseException:
        if noted:  # no child to reap: a stop held while it failed to start goes out now
            signal.raise_signal(noted[0])
        raise
    try:
        if noted:  # held while the child started; it is known now, so it can be reaped
            signal.raise_signal(noted[0])
        stdout, stderr = child.communicate(input, timeout=timeout)
    except BaseException:
        child.kill()
        child.wait()
        raise
    finally:
        for stream in (child.stdin, child.stdout, child.stderr):
            if stream is not None:
                stream.close()
    done = subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)
    if check:
        done.check_returncode()
    return done
