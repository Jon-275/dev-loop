"""Start one coding-agent CLI session and report how it ended.

The benchmark (``devloop.bench.runner``) starts its agents here, and a loop of sessions
can: :func:`launch` takes a :class:`Request` and returns a :class:`Result`. A session is
one new process, so it begins with no memory of an earlier one.

What this module does: runs the tool's command line in its own process group under a
time limit, sends its output to a log file, and stops the whole group when the session
ends, also when the harness itself is stopped by Ctrl-C, SIGTERM or SIGHUP.

What it does not do, so that nothing here is read as a safety claim:

- It is not a sandbox, and it enforces nothing. Allow rules are arguments passed to the
  agent CLI; the user's, the project's and managed settings also apply, so the effective
  permissions are not known here. An allowed command such as Python or git can reach the
  network and any file the user can, the log included.
- A process that left the group (its own session) is not stopped and cannot be detected;
  it can still write to the log after the session ended.
- If the harness is killed with SIGKILL, the agent's group keeps running.
"""

from __future__ import annotations

import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Literal

State = Literal["exited", "signalled", "timed_out", "interrupted"]
#: The harness's signals that end a session; SIGKILL cannot be handled.
STOPPING = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
#: How often the wait looks for a signal, and how long a killed agent may take to go.
_SLICE = 0.1
_REAP = 5.0
_PRIVATE = 0o600
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW


@dataclass(frozen=True)
class Environment:
    """What a session starts with: built by :func:`inherited_env`."""

    #: ``inherited``: the caller's own, less what :func:`inherited_env` drops.
    mode: str
    values: Mapping[str, str]
    #: How many of the caller's variables were not passed.
    not_passed: int


@dataclass(frozen=True)
class Request:
    """One session to start."""

    tool: str
    argv: tuple[str, ...]
    cwd: Path
    #: Seconds; a session always has a time limit.
    timeout: float
    #: The log must not exist yet and must be outside ``cwd``.
    log: Path
    environment: Environment


@dataclass(frozen=True)
class Result:
    """How a session ended. ``state`` alone says which of the other fields are set."""

    state: State
    #: Set only when ``exited``; never negative.
    exit_code: int | None
    #: Set only when ``signalled``: the signal that ended the agent, not sent by devloop.
    signal: int | None
    seconds: float
    log: Path
    #: Whether the agent exited leaving processes in its group, which were then killed.
    #: None when that is not known: the agent had not exited when the group was killed.
    children_killed: bool | None
    #: False when the killed agent was still there after five seconds.
    kill_confirmed: bool

    def __post_init__(self) -> None:
        """Refuse a result that could be read two ways."""
        has = (self.exit_code is not None, self.signal is not None)
        legal = has == (self.state == "exited", self.state == "signalled")
        if not legal or (self.exit_code or 0) < 0 or (self.signal is not None and self.signal <= 0):
            raise ValueError(
                f"a session that {self.state} cannot have exit code {self.exit_code} "
                f"and signal {self.signal}"
            )

    @property
    def timed_out(self) -> bool:
        """Whether the session was stopped at its time limit."""
        return self.state == "timed_out"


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


def _devloop_first(path: str) -> str:
    """Return ``path`` with this devloop's and its Python's folder first."""
    return os.pathsep.join([str(Path(sys.executable).parent), path])


def inherited_env(environ: Mapping[str, str] | None = None) -> Environment:
    """Return the caller's whole environment, with this devloop first on ``PATH``.

    The caller's ``GIT_*`` variables and ``VIRTUAL_ENV`` are dropped, so the agent's git
    acts on its own working folder. Everything else passes, any token included.
    """
    source = os.environ if environ is None else environ
    values = {k: v for k, v in source.items() if not k.startswith("GIT_")}
    values["PATH"] = _devloop_first(values.get("PATH", ""))
    values.pop("VIRTUAL_ENV", None)
    return Environment("inherited", values, len(set(source) - set(values)))


def launch(request: Request) -> Result:
    """Run the session until it exits, its time is up or the harness is stopped.

    The agent gets no input, its own process group and ``request.environment``. However
    the session ends, the whole group is killed before this returns or raises. A signal
    that stopped the harness is delivered again after that, so the caller ends as it
    would have.

    Raises ValueError for a request that is not allowed, FileExistsError when the log is
    already there, and OSError when the binary cannot be started.
    """
    _check(request)
    pending: list[int] = []
    sink = os.open(request.log, _NEW | os.O_APPEND, _PRIVATE)
    try:
        with _noting(pending):
            result = _run(request, sink, pending)
    finally:
        os.close(sink)
    if pending:
        signal.raise_signal(pending[0])
    return result


def _check(request: Request) -> None:
    """Raise for a request with no real time limit, no command or a log where it may not be."""
    limit = request.timeout
    if isinstance(limit, bool) or not isinstance(limit, int | float) or not math.isfinite(limit):
        raise ValueError(f"a session needs a time limit in seconds, not {limit!r}")
    if limit <= 0:
        raise ValueError(f"a session needs a time limit above 0 seconds, not {limit!r}")
    if not request.argv:
        raise ValueError("a session needs a command line")
    if request.log.resolve().is_relative_to(request.cwd.resolve()):
        raise ValueError(f"{request.log} is inside the session's working folder {request.cwd}")


@contextmanager
def _noting(pending: list[int]) -> Iterator[bool]:
    """Note the harness's stopping signals in ``pending`` instead of dying; yield whether it can.

    The handlers only note the signal, so there is no moment when the agent has started
    and an exception keeps it from being stopped. Signals can be handled only on the main
    thread; elsewhere nothing is installed and False is yielded. A signal the caller
    ignores (SIGHUP under ``nohup``, SIGINT for a background job) stays ignored.
    """
    if threading.current_thread() is not threading.main_thread():
        yield False
        return

    def note(number: int, frame: FrameType | None) -> None:
        """Remember the signal; the wait sees it within a slice."""
        pending.append(number)

    before = {number: signal.getsignal(number) for number in STOPPING}
    for number, handler in before.items():
        if handler != signal.SIG_IGN:
            signal.signal(number, note)
    try:
        yield True
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _run(request: Request, sink: int, pending: list[int]) -> Result:
    """Start the agent, wait, and kill its group."""
    started = time.monotonic()
    # Its own process group, so a stop reaches everything the agent started.
    agent = subprocess.Popen(
        list(request.argv),
        cwd=request.cwd,
        env=dict(request.environment.values),
        stdin=subprocess.DEVNULL,
        stdout=sink,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    code: int | None = None
    ended = "interrupted"
    try:
        ended, code = _wait(agent, request.timeout, pending)
    finally:
        children_killed, confirmed = _stop(agent)
    state: State = "interrupted" if ended == "interrupted" else "timed_out"
    if ended == "ended" and code is not None:
        state = "exited" if code >= 0 else "signalled"
    return Result(
        state=state,
        exit_code=code if state == "exited" else None,
        signal=-code if state == "signalled" and code is not None else None,
        seconds=time.monotonic() - started,
        log=request.log,
        children_killed=children_killed,
        kill_confirmed=confirmed,
    )


def _wait(
    agent: subprocess.Popen[bytes], timeout: float, pending: Sequence[int]
) -> tuple[str, int | None]:
    """Wait in slices; return ``ended`` and the exit code, ``timed_out`` or ``interrupted``."""
    deadline = time.monotonic() + timeout
    while not pending:
        left = deadline - time.monotonic()
        if left <= 0:
            return "timed_out", None
        try:
            return "ended", agent.wait(timeout=min(_SLICE, left))
        except subprocess.TimeoutExpired:
            continue
    return "interrupted", None


def _stop(agent: subprocess.Popen[bytes]) -> tuple[bool | None, bool]:
    """Kill the agent's process group; return whether it had left children, and whether it went.

    Once the agent itself has exited, the kill succeeds only if something else in its
    group was still running. A group whose only member is the unreaped agent refuses the
    signal on macOS (PermissionError): then nothing is known about children.
    """
    exited = agent.poll() is not None
    killed: bool | None
    try:
        os.killpg(agent.pid, signal.SIGKILL)
        killed = True
    except ProcessLookupError:
        killed = False
    except PermissionError:
        killed = None
    try:
        agent.wait(timeout=_REAP)
    except subprocess.TimeoutExpired:
        return (killed if exited else None), False
    return (killed if exited else None), True
