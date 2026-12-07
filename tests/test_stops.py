"""Stopping signals around the loop's own process starts and its handler setup."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import FrameType

import pytest
from conftest import git as plain_git

from devloop import git as gitmod
from devloop import stops, task_store
from devloop.run import github, local
from devloop.run.cli import stops_raise
from devloop.stops import Stopped, holding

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
