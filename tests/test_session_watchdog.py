"""The watchdog: a session whose log stops growing is killed by group, as ``stalled``."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_session import child_gone, end_state, request, with_child

from devloop import session


def _watched(tmp_path: Path, then: str, idle: float, timeout: float = 30) -> session.Request:
    """Return a request for an agent that starts a child, prints once, then does ``then``."""
    plain = request(tmp_path, with_child(tmp_path, then), timeout)
    return dataclasses.replace(plain, idle_timeout=idle)


def test_a_silent_session_is_killed_with_its_group_and_recorded_stalled(tmp_path: Path) -> None:
    result = session.launch(_watched(tmp_path, "time.sleep(60)", idle=0.5))
    assert (result.state, result.exit_code, result.signal) == ("stalled", None, None)
    assert not result.timed_out and result.kill_confirmed
    assert result.seconds < 5
    assert child_gone(tmp_path)
    record = end_state(tmp_path, "stalled")
    assert record["idle_seconds"] == 0.5
    assert record["reason"] == "no output for 0.5 seconds: the watchdog"


def test_a_session_that_keeps_writing_runs_to_its_time_limit(tmp_path: Path) -> None:
    """Output resets the watchdog: only the time limit stops it."""
    keep = "while True:\n    print('.', flush=True)\n    time.sleep(0.1)"
    result = session.launch(_watched(tmp_path, keep, idle=0.5, timeout=1.5))
    assert result.state == "timed_out"
    assert result.seconds >= 1.4


def test_a_session_that_ends_in_time_is_not_stalled(tmp_path: Path) -> None:
    result = session.launch(_watched(tmp_path, "time.sleep(0.2)", idle=2))
    assert (result.state, result.exit_code) == ("exited", 0)


def test_without_a_watchdog_a_silent_session_runs_to_its_time_limit(tmp_path: Path) -> None:
    """The benchmark sets no silence limit and keeps its behaviour."""
    result = session.launch(request(tmp_path, with_child(tmp_path, "time.sleep(60)"), 1))
    assert result.state == "timed_out"


@pytest.mark.parametrize("idle", [0, -1, 30, 31, float("inf"), float("nan"), True])
def test_a_silence_limit_outside_the_time_limit_is_refused(tmp_path: Path, idle: float) -> None:
    with pytest.raises(ValueError, match="a silence limit must be above 0 and below"):
        session.launch(_watched(tmp_path, "", idle=idle, timeout=30))


def test_request_passes_the_silence_limit_on(tmp_path: Path) -> None:
    built = session.request(
        "claude",
        "do the task",
        tmp_path / "work",
        60,
        session.Settings(("Read",), 5),
        tmp_path / "out",
        binary="sh",
        idle_timeout=15,
    )
    assert built.idle_timeout == 15


def test_output_with_gaps_shorter_than_the_limit_resets_the_watchdog(tmp_path: Path) -> None:
    """A gap longer than a slice and shorter than the limit: only the time limit stops it."""
    gaps = "while True:\n    print('.', flush=True)\n    time.sleep(0.3)"
    result = session.launch(_watched(tmp_path, gaps, idle=0.5, timeout=2))
    assert result.state == "timed_out"
