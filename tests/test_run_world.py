"""The merge question, asked on a real terminal (``devloop.run.world.ask``)."""

from __future__ import annotations

import fcntl
import os
import pty
import select
import subprocess
import sys
import termios
import time
from collections.abc import Callable

import pytest

#: Ask once on the controlling terminal and print the answer to standard output.
ASK = "from devloop.run.world import ask; print(ask('Merge #1?'))"


def _ask_on_a_terminal(typed: bytes) -> tuple[str, bytes]:
    """Run ``ask`` in a process whose controlling terminal is a new pseudo-terminal.

    Return its answer and what it showed on the terminal, after ``typed`` is typed there
    once the question is shown.
    """
    leader, follower = pty.openpty()

    def controlling() -> None:
        """Start a new session whose controlling terminal is the pseudo-terminal."""
        os.setsid()
        fcntl.ioctl(2, termios.TIOCSCTTY, 0)  # standard error is the terminal, kept open

    process = subprocess.Popen(  # standard input is no terminal: the answer is not read there
        [sys.executable, "-c", ASK],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=follower,
        preexec_fn=controlling,
    )
    os.close(follower)
    shown = b""

    def read(until: Callable[[], bool]) -> None:
        """Read what the terminal shows until ``until`` holds, for at most 30 seconds.

        The terminal must be read: a process cannot end while its terminal holds output
        nobody has read (macOS waits for it to drain).
        """
        nonlocal shown
        deadline = time.monotonic() + 30
        while not until() and time.monotonic() < deadline:
            if select.select([leader], [], [], 0.1)[0]:
                try:
                    shown += os.read(leader, 1024)
                except OSError:  # Linux: the other side is closed
                    return

    try:
        read(lambda: b"Type yes to merge: " in shown)
        assert b"Type yes to merge: " in shown, shown
        os.write(leader, typed)
        read(lambda: process.poll() is not None)
        assert process.stdout is not None
        out = process.stdout.read()
    finally:
        process.kill()
        process.wait()
        os.close(leader)
    return out.decode().strip(), shown


@pytest.mark.parametrize(  # Enter sends a carriage return, as on a real terminal
    ("typed", "answer"), [(b"yes\r", "yes"), (b"y\r", "no"), (b"no\r", "no")]
)
def test_the_question_is_shown_and_answered_on_a_real_terminal(typed: bytes, answer: str) -> None:
    """Only ``yes`` typed after the question merges, and the question is on the terminal."""
    said, shown = _ask_on_a_terminal(typed)
    assert said == answer
    assert b"Merge #1?" in shown


def test_with_no_terminal_there_is_no_answer() -> None:
    done = subprocess.run(
        [sys.executable, "-c", ASK],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        start_new_session=True,  # no controlling terminal
        check=True,
    )
    assert done.stdout.decode().strip() == "no terminal"
