"""Start one coding-agent CLI session and report how it ended.

The benchmark (``devloop.bench.runner``) starts its agents here. A session is one new
process, so it begins with no memory of an earlier one.

What this module does: builds the tool's command line, runs it in its own process group
under a time limit, sends its output to a log file, and stops the whole group when the
session ends.

What it does not do: it is not a sandbox. The allow rules are arguments passed to the
agent CLI; devloop does not check or enforce them, and the user's own settings can allow
more. An allowed command such as Python or git can reach the network and any file the
user can. A process that leaves the group (its own session) is not stopped.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Ended:
    """How a session ended."""

    #: The agent's exit code (negative: ended by that signal), or None when it was
    #: stopped at the time limit.
    exit: int | None
    seconds: float


def claude_argv(
    binary: str, prompt: str, allowed_tools: Sequence[str], max_turns: int
) -> list[str]:
    """Return the command line that runs Claude Code headless on ``prompt``.

    In print mode a tool call that would prompt is denied: ``acceptEdits`` approves file
    edits, and each Bash command needs its allow rule, one argument per rule. The rules
    may be added to whatever the user's own settings allow (Claude Code's docs do not
    say), and ``--no-session-persistence``
    keeps the session from being saved or resumed.
    """
    return [
        binary,
        "-p",
        prompt,
        "--permission-mode",
        "acceptEdits",
        "--max-turns",
        str(max_turns),
        "--no-session-persistence",
        "--allowedTools",
        *allowed_tools,
    ]


def inherited_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return the caller's whole environment, with this devloop and its Python first on ``PATH``.

    The caller's ``GIT_*`` variables and ``VIRTUAL_ENV`` are dropped, so the agent's git
    acts on its own working folder. Everything else passes, any token included.
    """
    source = os.environ if environ is None else environ
    env = {k: v for k, v in source.items() if not k.startswith("GIT_")}
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
    env.pop("VIRTUAL_ENV", None)
    return env


def run(argv: Sequence[str], cwd: Path, env: Mapping[str, str], log: Path, timeout: float) -> Ended:
    """Run ``argv`` in ``cwd`` until it exits or ``timeout`` seconds pass, output to ``log``.

    The process gets no input and its own process group. When it has exited or the time
    is up, the whole group is killed, so nothing it started keeps running. What it wrote
    before that is in the log. Raises FileNotFoundError when the binary does not exist.
    """
    started = time.monotonic()
    exit_code: int | None
    with log.open("w", encoding="utf-8") as sink:
        agent = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            exit_code = agent.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            exit_code = None
        finally:
            _stop(agent)
    return Ended(exit_code, time.monotonic() - started)


def _stop(agent: subprocess.Popen[bytes]) -> None:
    """Kill the agent's process group: whatever it started, still running or not."""
    try:
        os.killpg(agent.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    agent.wait()
