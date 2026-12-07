"""Stopping signals around the loop's own process starts and its handler setup."""

from __future__ import annotations

import inspect
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING

import pytest
from conftest import git as plain_git

from devloop import git as gitmod
from devloop import stops, task_store
from devloop.run import github, local
from devloop.run.cli import stops_raise
from devloop.stops import Stopped, holding

if TYPE_CHECKING:
    from _typeshed import TraceFunction

#: Each way the loop starts git or gh, given the folder of a repository.
CALLS: dict[str, Callable[[Path], object]] = {
    "git": lambda root: gitmod.git(root, "status"),
    "git_raw": lambda root: gitmod.git_raw(root, "status"),
    "git_bytes": lambda root: task_store.git_bytes(root, "status"),
    "bounded": lambda root: local._bounded(["git", "-C", str(root), "status"], dict(os.environ)),
    "gh": lambda root: github.gh(["--version"], cwd=root),
}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a repository, with a ``gh`` on ``PATH`` that answers."""
    plain_git(tmp_path, "init", "-q", "repo")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gh").write_text("#!/bin/sh\necho gh 1\n", encoding="utf-8")
    (tools / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    return tmp_path / "repo"


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
def test_a_stop_while_a_child_starts_comes_after_the_start_and_the_child_is_reaped(
    call: str, number: int, repo: Path, monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """Never a raise inside ``Popen``: the stop comes once the child is known, which is reaped."""
    started: list[int] = []
    original = subprocess.Popen

    start = vars(original)["_execute_child"]

    def execute_child(self: subprocess.Popen[bytes], *args: object, **kwargs: object) -> None:
        """Start the child as Popen does; then the signal arrives, still inside ``__init__``."""
        start(self, *args, **kwargs)
        started.append(self.pid)
        signal.raise_signal(number)

    signalling = type("Signalling", (original,), {"_execute_child": execute_child})
    monkeypatch.setattr(subprocess, "Popen", signalling)
    with stops_raise(), pytest.raises(Stopped):
        CALLS[call](repo)
    assert len(started) == 1
    with pytest.raises(ChildProcessError):  # reaped: no child of ours by that id is left
        os.waitpid(started[0], os.WNOHANG)


class _Failing:
    """``signal`` for :mod:`devloop.stops`, failing on the second handler it sets."""

    def __init__(self) -> None:
        """Count the handlers set."""
        self.set = 0

    def __getattr__(self, name: str) -> object:
        """Be ``signal`` for everything else."""
        return getattr(signal, name)

    def signal(
        self, number: int, handler: signal.Handlers | Callable[[int, FrameType | None], object]
    ) -> object:
        """Set the handler, except the second one, which fails as a bad signal would."""
        self.set += 1
        if self.set == 2:
            raise ValueError("signal number out of range")
        return signal.signal(number, handler)


def _handlers() -> dict[int, object]:
    """Return the stopping signals' handlers now."""
    return {number: signal.getsignal(number) for number in stops.STOPPING}


def test_a_hold_whose_setup_fails_partway_puts_back_every_handler(
    monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """A handler set before the failure is put back too: none of the hold's is left."""
    before = _handlers()
    monkeypatch.setattr(stops, "signal", _Failing())
    with pytest.raises(ValueError, match="out of range"), holding(deliver=True):
        pass
    monkeypatch.undo()
    assert _handlers() == before


@pytest.mark.parametrize("call", CALLS)
def test_a_stop_during_a_long_call_comes_at_once_and_kills_the_child(
    call: str, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """Only the start is held: a SIGTERM while git or gh runs stops it now, child killed."""
    pid = tmp_path / "pid"
    tools = tmp_path / "bin"
    for name in ("git", "gh"):  # it signals this process, then waits to be killed
        (tools / name).write_text(
            f"#!/bin/sh\necho $$ > {pid}\nkill -TERM {os.getpid()}\nexec sleep 30\n",
            encoding="utf-8",
        )
        (tools / name).chmod(0o755)
    started = time.monotonic()
    with stops_raise(), pytest.raises(Stopped):
        CALLS[call](repo)
    assert time.monotonic() - started < 20  # stopped at once, not when the call ended
    child = int(pid.read_text())
    with pytest.raises(ChildProcessError):  # killed and reaped: no child of ours is left
        os.waitpid(child, os.WNOHANG)


class _Restoring:
    """``signal`` for :mod:`devloop.stops`: ``number`` comes just as its handler is put back."""

    def __init__(self, number: int) -> None:
        """Send ``number`` once, right after the hold puts back the run's handler for it."""
        self.number, self.sent = number, False

    def __getattr__(self, name: str) -> object:
        """Be ``signal`` for everything else."""
        return getattr(signal, name)

    def signal(
        self, number: int, handler: signal.Handlers | Callable[[int, FrameType | None], object]
    ) -> object:
        """Set the handler; when it is put back for ``number``, the signal comes, once."""
        before = signal.signal(number, handler)
        restoring = handler in (stops.raise_stopped, signal.default_int_handler, signal.SIG_DFL)
        if number == self.number and restoring and not self.sent:
            self.sent = True
            signal.raise_signal(number)
        return before


def _sleeper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put first on ``PATH`` a git that runs for 30 s; return where its pid is written."""
    pid = tmp_path / "pid"
    tools = tmp_path / "sleeper"
    tools.mkdir()
    (tools / "git").write_text(f"#!/bin/sh\necho $$ > {pid}\nexec sleep 30\n", encoding="utf-8")
    (tools / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    return pid


ALL = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]


@pytest.mark.parametrize("number", ALL, ids=["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_stop_while_the_hold_puts_its_handlers_back_still_kills_the_child(
    number: int, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """After ``Popen`` returned and before the call waits: the child is still reaped.

    Every handler is back too: the stop comes only once all of them are, never with the
    hold's own handler left on a signal not yet put back.
    """
    started: list[int] = []
    original = subprocess.Popen
    start = vars(original)["_execute_child"]

    def execute_child(self: subprocess.Popen[bytes], *args: object, **kwargs: object) -> None:
        """Start the child as Popen does, and note its id."""
        start(self, *args, **kwargs)
        started.append(self.pid)

    monkeypatch.setattr(
        subprocess, "Popen", type("Noting", (original,), {"_execute_child": execute_child})
    )
    _sleeper(tmp_path, monkeypatch)
    restoring = _Restoring(number)
    with stops_raise():
        before = _handlers()
        monkeypatch.setattr(stops, "signal", restoring)
        with pytest.raises((Stopped, KeyboardInterrupt)):
            gitmod.git(repo, "status")
        monkeypatch.setattr(stops, "signal", signal)
        assert _handlers() == before
    assert restoring.sent and len(started) == 1
    with pytest.raises(ChildProcessError):  # killed and reaped
        os.waitpid(started[0], os.WNOHANG)


@pytest.mark.parametrize("at", ["kill", "wait"])
def test_another_stop_during_the_cleanup_still_kills_and_reaps_the_child(
    at: str, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """A second SIGTERM while a stopped call kills or waits for its child: no child is left."""
    pid = tmp_path / "pid"
    tools = tmp_path / "bin"
    (tools / "git").write_text(  # it signals this process, then waits to be killed
        f"#!/bin/sh\necho $$ > {pid}\nkill -TERM {os.getpid()}\nexec sleep 30\n",
        encoding="utf-8",
    )
    (tools / "git").chmod(0o755)
    killed: list[bool] = []
    sent: list[bool] = []
    original = subprocess.Popen

    def again() -> None:
        """Send the second SIGTERM, once."""
        if not sent:
            sent.append(True)
            signal.raise_signal(signal.SIGTERM)

    def kill(self: subprocess.Popen[bytes]) -> None:
        """Get the second stop first when it comes at ``kill``, then kill."""
        if at == "kill":
            again()
        killed.append(True)
        original.kill(self)

    def wait(self: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        """Get the second stop first when it comes at the wait after the kill, then wait."""
        if at == "wait" and killed:
            again()
        return original.wait(self, timeout)

    monkeypatch.setattr(
        subprocess, "Popen", type("Reaping", (original,), {"kill": kill, "wait": wait})
    )
    with stops_raise(), pytest.raises(Stopped):
        gitmod.git(repo, "status")
    assert sent and killed
    with pytest.raises(ChildProcessError):  # killed and reaped: no child of ours is left
        os.waitpid(int(pid.read_text()), os.WNOHANG)


def test_a_stop_held_while_a_child_fails_to_start_is_raised_not_lost(
    monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """A start that fails while a stop is held: the stop comes out, never only the error."""

    def execute_child(self: subprocess.Popen[bytes], *args: object, **kwargs: object) -> None:
        """Get the stop, then fail to start, as a missing git would."""
        signal.raise_signal(signal.SIGTERM)
        raise FileNotFoundError("git")

    original = subprocess.Popen
    monkeypatch.setattr(
        subprocess, "Popen", type("Failing", (original,), {"_execute_child": execute_child})
    )
    with stops_raise(), pytest.raises(Stopped):
        stops.run(["git", "status"], capture_output=True)


#: In a process of its own, SIGTERM at its default: a stop held during the start kills it.
AT_DEFAULT = """
import signal, subprocess, sys
from devloop import stops
original = subprocess.Popen
start = vars(original)["_execute_child"]
def execute_child(self, *args, **kwargs):
    start(self, *args, **kwargs)
    open(sys.argv[1], "w").write(str(self.pid))
    signal.raise_signal(signal.SIGTERM)
subprocess.Popen = type("Signalling", (original,), {"_execute_child": execute_child})
signal.signal(signal.SIGTERM, signal.SIG_DFL)
stops.run(["sleep", "30"], capture_output=True)
"""


def test_a_stop_held_at_its_default_kills_the_child_before_it_ends_the_process(
    tmp_path: Path,
) -> None:
    """Outside ``devloop run`` SIGTERM ends the process: its child is not left behind."""
    pid = tmp_path / "pid"
    done = subprocess.run([sys.executable, "-c", AT_DEFAULT, str(pid)], timeout=20, check=False)
    assert done.returncode == -signal.SIGTERM
    with pytest.raises(ProcessLookupError):  # killed and reaped before the process ended
        os.kill(int(pid.read_text()), 0)


class _Pending:
    """``signal`` for :mod:`devloop.stops`: a pending Ctrl-C runs at the first handler put back.

    CPython runs a pending signal's handler at the start of ``signal.signal``, before it
    sets anything, as a stop sent to another thread would reach the main thread.
    """

    def __init__(self) -> None:
        """Raise once, at the first restore."""
        self.sent = False

    def __getattr__(self, name: str) -> object:
        """Be ``signal`` for everything else."""
        return getattr(signal, name)

    def signal(
        self, number: int, handler: signal.Handlers | Callable[[int, FrameType | None], object]
    ) -> object:
        """Raise ``KeyboardInterrupt`` before setting the first handler put back."""
        restoring = handler in (stops.raise_stopped, signal.default_int_handler, signal.SIG_DFL)
        if restoring and not self.sent:
            self.sent = True
            raise KeyboardInterrupt
        return signal.signal(number, handler)


def test_a_stop_that_runs_while_the_handlers_are_put_back_still_leaves_every_one_back(
    monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """Even a stop that gets past the mask: the stop comes out, and every handler is back."""
    with stops_raise():
        before = _handlers()
        pending = _Pending()
        monkeypatch.setattr(stops, "signal", pending)
        with pytest.raises(KeyboardInterrupt), holding(deliver=False):
            pass
        monkeypatch.setattr(stops, "signal", signal)
        assert pending.sent and _handlers() == before
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == set()


class _FailingBack(_Failing):
    """``signal`` for :mod:`devloop.stops`, failing on the first handler put back."""

    def signal(
        self, number: int, handler: signal.Handlers | Callable[[int, FrameType | None], object]
    ) -> object:
        """Set the handler, except the fourth one (the first put back), which fails."""
        self.set += 1
        if self.set == 4:
            raise ValueError("signal number out of range")
        return signal.signal(number, handler)


def test_a_handler_that_cannot_be_put_back_leaves_no_signal_blocked(
    monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """The mask is put back even when putting a handler back fails: no child inherits it."""
    monkeypatch.setattr(stops, "signal", _FailingBack())
    with pytest.raises(ValueError, match="out of range"), holding(deliver=False):
        pass
    monkeypatch.undo()
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == set()


def test_a_stop_during_the_cleanup_after_a_timeout_is_raised_not_lost(
    monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """A call that timed out and is stopped while its child is killed: the stop comes out."""
    original = subprocess.Popen

    def kill(self: subprocess.Popen[bytes]) -> None:
        """Get a SIGTERM as the child is killed after the timeout."""
        signal.raise_signal(signal.SIGTERM)
        original.kill(self)

    monkeypatch.setattr(subprocess, "Popen", type("Stopping", (original,), {"kill": kill}))
    with stops_raise(), pytest.raises(Stopped):
        stops.run(["sleep", "30"], capture_output=True, timeout=0.2)


class _Twice(_Pending):
    """``signal`` for :mod:`devloop.stops`: two stops run at the first handler put back."""

    def __init__(self) -> None:
        """Raise twice, at the first restore and at its retry."""
        super().__init__()
        self.left = 2

    def signal(
        self, number: int, handler: signal.Handlers | Callable[[int, FrameType | None], object]
    ) -> object:
        """Raise ``KeyboardInterrupt`` before setting, twice."""
        restoring = handler in (stops.raise_stopped, signal.default_int_handler, signal.SIG_DFL)
        if restoring and self.left:
            self.left -= 1
            self.sent = True
            raise KeyboardInterrupt
        return signal.signal(number, handler)


def test_two_stops_at_one_handler_put_back_still_leave_it_back(
    monkeypatch: pytest.MonkeyPatch, stops_at_default: None
) -> None:
    """The handler is set again until it takes: one stop comes out, every handler is back."""
    with stops_raise():
        before = _handlers()
        twice = _Twice()
        monkeypatch.setattr(stops, "signal", twice)
        with pytest.raises(KeyboardInterrupt), holding(deliver=False):
            pass
        monkeypatch.setattr(stops, "signal", signal)
        assert twice.left == 0 and _handlers() == before


def test_a_stop_between_two_handlers_put_back_leaves_no_signal_blocked(
    stops_at_default: None,
) -> None:
    """A stop's handler run between two calls cuts the loop short: the mask is still back."""
    lines, start = inspect.getsourcelines(stops._put_back)
    line = start + next(i for i, text in enumerate(lines) if "put = " in text)
    seen: list[int] = []

    def local(frame: FrameType, event: str, arg: object) -> TraceFunction:
        """Raise ``KeyboardInterrupt`` at the second handler, as a stop's handler would."""
        if event == "line" and frame.f_lineno == line:
            seen.append(line)
            if len(seen) == 2:
                raise KeyboardInterrupt
        return local

    def calls(frame: FrameType, event: str, arg: object) -> TraceFunction | None:
        """Trace only ``_put_back``."""
        return local if frame.f_code is stops._put_back.__code__ else None

    sys.settrace(calls)
    try:
        with pytest.raises(KeyboardInterrupt), holding(deliver=False):
            pass
    finally:
        sys.settrace(None)
    assert len(seen) == 2
    assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == set()
