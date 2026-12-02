"""Tests for the session launcher (devloop.session), with scripted agents only."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from devloop import session


def script(tmp_path: Path, code: str, name: str = "agent.py") -> list[str]:
    """Return the command line of a scripted agent that runs ``code``."""
    path = tmp_path / name
    path.write_text(code, encoding="utf-8")
    return [sys.executable, str(path)]


def test_the_inherited_environment_drops_git_and_the_virtualenv_only() -> None:
    """Everything else passes, a token included: the docs say so."""
    env = session.inherited_env(
        {"GIT_DIR": "x", "VIRTUAL_ENV": "v", "PATH": "/bin", "A_TOKEN": "t"}
    )
    assert env == {"PATH": f"{Path(sys.executable).parent}{os.pathsep}/bin", "A_TOKEN": "t"}


def test_a_session_reads_nothing_from_the_caller_s_input(tmp_path: Path) -> None:
    """The agent's input is closed, whatever is waiting on the harness's own."""
    read, write = os.pipe()
    os.write(write, b"typed by someone")
    os.close(write)
    saved = os.dup(0)
    os.dup2(read, 0)
    try:
        argv = script(tmp_path, "import sys; sys.exit(7 if sys.stdin.read() else 0)")
        ended = session.run(argv, tmp_path, dict(os.environ), tmp_path / "log", 30)
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read)
    assert ended.exit == 0
