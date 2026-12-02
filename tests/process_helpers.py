"""Wait for a process, or a process group, to stop, counting a zombie as stopped.

A killed child whose parent is gone is reparented to PID 1. In a container whose PID 1
does not reap, it stays a zombie: ``os.kill(pid, 0)`` still succeeds, though the
process can never run again. So these helpers read each process's state: from
``/proc`` on Linux (a slim container may have no ``ps``), from ``ps`` elsewhere.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

PROC = Path("/proc")


def _states(pgid: int | None, pid: int | None) -> list[str]:
    """Return the state letter of each process with process group ``pgid`` or id ``pid``."""
    if (PROC / "self" / "stat").is_file():
        found = []
        for stat in PROC.glob("[0-9]*/stat"):
            try:
                text = stat.read_text(encoding="utf-8")
            except (FileNotFoundError, ProcessLookupError):  # it ended while we looked
                continue
            fields = text[text.rindex(")") + 2 :].split()  # state, ppid, pgrp, ...
            if int(stat.parent.name) == pid or int(fields[2]) == pgid:
                found.append(fields[0])
        return found
    listed = subprocess.run(
        ["ps", "-A", "-o", "pid=,pgid=,stat="], capture_output=True, text=True, check=True
    ).stdout
    rows = [line.split() for line in listed.splitlines()]
    return [row[2][0] for row in rows if int(row[0]) == pid or int(row[1]) == pgid]


def running(pid: int) -> bool:
    """Return whether process ``pid`` exists and is not a zombie."""
    return any(state != "Z" for state in _states(None, pid))


def group_running(pgid: int) -> bool:
    """Return whether any process in group ``pgid`` exists and is not a zombie."""
    return any(state != "Z" for state in _states(pgid, None))


def _within(seconds: float, stopped: Callable[[], bool]) -> bool:
    """Return whether ``stopped()`` turned true within ``seconds``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if stopped():
            return True
        time.sleep(0.01)
    return False


def gone(pid: int, seconds: float = 5.0) -> bool:
    """Return whether process ``pid`` stopped (ended, or a zombie) within ``seconds``."""
    return _within(seconds, lambda: not running(pid))


def group_gone(pgid: int, seconds: float = 5.0) -> bool:
    """Return whether no process in group ``pgid`` can run any more within ``seconds``."""
    return _within(seconds, lambda: not group_running(pgid))
