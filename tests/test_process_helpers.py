"""Tests for the test helpers that wait for a process to stop (process_helpers)."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import process_helpers
import pytest
from process_helpers import gone, group_gone


@pytest.fixture
def zombie() -> Iterator[int]:
    """Yield the id of a child that has ended and is deliberately not reaped yet."""
    child = subprocess.Popen(
        [sys.executable, "-c", "pass"], stdout=subprocess.PIPE, start_new_session=True
    )
    assert child.stdout is not None
    child.stdout.read()  # end of file: the child has exited, and nothing has reaped it
    yield child.pid
    child.wait()


def test_a_zombie_counts_as_gone(zombie: int) -> None:
    """A process that can never run again is gone, though ``os.kill(pid, 0)`` succeeds."""
    assert gone(zombie, seconds=2.0)
    assert group_gone(zombie, seconds=2.0)


def test_a_running_process_and_its_group_are_not_gone() -> None:
    """A sleeping child is still there, and so is its group."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    try:
        assert not gone(child.pid, seconds=0.2)
        assert not group_gone(child.pid, seconds=0.2)
    finally:
        child.kill()
        child.wait()
    assert gone(child.pid, seconds=2.0)


def test_linux_proc_states_are_read_by_pid_and_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Linux the state comes from ``/proc``, a name with spaces and ``)`` included."""
    for pid, stat in {
        "self": "9 (python) R 1 9 9",
        "41": "41 (agent (x) y) Z 1 40 40",
        "42": "42 (sleep) S 41 40 40",
        "50": "50 (other) S 1 50 50",
    }.items():
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "stat").write_text(stat + " 0 0\n", encoding="utf-8")
    monkeypatch.setattr(process_helpers, "PROC", tmp_path)
    assert not process_helpers.running(41)
    assert process_helpers.running(42)
    assert process_helpers.group_running(40)
    assert not process_helpers.running(43)
    assert not process_helpers.group_running(60)
