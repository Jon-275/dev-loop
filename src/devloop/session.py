"""Start one coding-agent CLI session and report how it ended.

The benchmark (``devloop.bench.runner``) starts its agents here, and a loop of sessions
can: :func:`launch` takes a :class:`Request` and returns a :class:`Result`. A session is
one new process, so it begins with no memory of an earlier one.

What this module does: runs the tool's command line in its own process group under a
time limit, sends its output to a log file, stops the whole group when the session ends,
and keeps a record file (``session.json``) that says how it ended, also when the harness
itself is stopped by Ctrl-C, SIGTERM or SIGHUP.

What it does not do, so that nothing here is read as a safety claim:

- It is not a sandbox, and it enforces nothing. Allow rules are arguments passed to the
  agent CLI; the user's, the project's and managed settings also apply, so the effective
  permissions are not known here. An allowed command such as Python or git can reach the
  network and any file the user can, the log and the record included.
- A process that left the group (its own session) is not stopped and cannot be detected;
  it can still write to the log after the session ended.
- If the harness is killed with SIGKILL, the agent's group keeps running. The record
  then stays ``running``, which :func:`read_record` reports as ``abandoned``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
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
    #: The prompt, so the record can leave its text out of the command line it shows.
    prompt: str
    cwd: Path
    #: Seconds; a session always has a time limit.
    timeout: float
    #: The log and the record must not exist yet and must be outside ``cwd``.
    log: Path
    record: Path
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
    record: Path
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
    the session ends, the whole group is killed before this returns or raises, and the
    record says how it ended. A signal that stopped the harness is delivered again once
    the caller's handlers are back, also when writing the record failed, so the caller
    ends as it would have.

    Raises ValueError for a request that is not allowed, FileExistsError when the log or
    the record is already there, and OSError when the binary cannot be started (the
    record then says ``not_started``) or the record cannot be written.
    """
    _check(request)
    lock = os.open(_lock_path(request.record), _NEW, _PRIVATE)
    pending: list[int] = []
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            sink = os.open(request.log, _NEW | os.O_APPEND, _PRIVATE)
        except OSError:  # no record exists yet, so the lock is nobody's: a retry can start
            _lock_path(request.record).unlink()
            raise
        try:
            os.close(os.open(request.record, _NEW, _PRIVATE))
            with _noting(pending) as handled:
                result = _run(request, sink, pending, _facts(request, handled))
        finally:
            os.close(sink)
            if pending:  # also when the run raised: the caller's own handler still runs
                signal.raise_signal(pending[0])
        return result
    finally:
        os.close(lock)


def read_record(record: Path) -> dict[str, object]:
    """Return a session's record; ``running`` with no live harness reads ``abandoned``.

    An abandoned session was not judged: its harness died without writing how it ended,
    and its agent may still be running. A record that is empty or not JSON (the harness
    was stopped before its first write) reads ``abandoned`` too, with the reason, or
    ``running`` while its harness is still there.
    """
    try:
        parsed: object = json.loads(record.read_bytes())
        unread = "" if isinstance(parsed, dict) else "not a JSON object"
    except (ValueError, RecursionError) as error:  # empty, not UTF-8 or not JSON
        parsed, unread = None, f"empty or not JSON ({type(error).__name__})"
    data: dict[str, object] = {"state": "running", "reason": f"the record is {unread}"}
    if isinstance(parsed, dict):
        data = {str(key): value for key, value in parsed.items()}
    if data.get("state") == "running" and not _live(record):
        data["state"] = "abandoned"
    return data


def _check(request: Request) -> None:
    """Raise for a request with no real time limit, no command or files where they may not be."""
    limit = request.timeout
    if isinstance(limit, bool) or not isinstance(limit, int | float) or not math.isfinite(limit):
        raise ValueError(f"a session needs a time limit in seconds, not {limit!r}")
    if limit <= 0:
        raise ValueError(f"a session needs a time limit above 0 seconds, not {limit!r}")
    if not request.argv:
        raise ValueError("a session needs a command line")
    cwd = request.cwd.resolve()
    for path in (request.log, request.record):
        if path.resolve().is_relative_to(cwd):
            raise ValueError(f"{path} is inside the session's working folder {cwd}")
        for taken in (path, _lock_path(path)):
            if os.path.lexists(taken):
                raise FileExistsError(f"{taken} is already there: an earlier session's")


def _lock_path(record: Path) -> Path:
    """Return the lock file the harness holds while the session runs."""
    return record.with_name(f"{record.name}.lock")


def _live(record: Path) -> bool:
    """Return whether a harness still holds the record's lock."""
    try:
        lock = os.open(_lock_path(record), os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(lock)
    return False


def _facts(request: Request, handled: bool) -> dict[str, object]:
    """Return what the record says about the request: no prompt text, no variable's value.

    The prompt is replaced wherever it is in an argument (``--prompt=<text>`` too), not
    only when it is a whole argument.
    """
    prompt = request.prompt.encode("utf-8")
    shown = f"<prompt: {len(request.prompt)} characters>"
    return {
        "version": 1,
        "tool": request.tool,
        "command": [_without(part, request.prompt, shown) for part in request.argv],
        "prompt": {
            "characters": len(request.prompt),
            "sha256": hashlib.sha256(prompt).hexdigest(),
        },
        "cwd": str(request.cwd),
        "log": str(request.log),
        "timeout_seconds": request.timeout,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "harness_signals": "handled" if handled else "not handled: not on the main thread",
        "environment": {
            "mode": request.environment.mode,
            "names": sorted(request.environment.values),
            "not_passed": request.environment.not_passed,
        },
        "permissions": {
            "sandbox": "none",
            "enforced_by_devloop": "nothing",
            "effective": "not known: the command line shows what was asked of the tool; "
            "the user's, the project's and managed settings also apply",
        },
        "left_group": "not detectable: a process in its own session is not stopped",
    }


def _without(part: str, prompt: str, shown: str) -> str:
    """Return ``part`` with each copy of ``prompt`` in it replaced by ``shown``.

    An empty prompt is in every string, so only an argument that is empty too is replaced.
    """
    if not prompt:
        return shown if part == prompt else part
    return part.replace(prompt, shown)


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


def _run(request: Request, sink: int, pending: list[int], facts: dict[str, object]) -> Result:
    """Start the agent, wait, kill its group and write the final record."""
    _write(request.record, {**facts, "state": "running"})
    started = time.monotonic()
    try:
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
    except OSError as error:
        reason = f"{type(error).__name__}: {error.strerror}"
        _write(request.record, {**facts, "state": "not_started", "reason": reason})
        raise
    code: int | None = None
    ended, reason = "interrupted", ""
    try:
        _write(request.record, {**facts, "state": "running", "pgid": agent.pid})
        ended, code = _wait(agent, request.timeout, pending)
        reason = f"signal {pending[0]} to the harness" if pending else ""
    except BaseException as error:
        reason = f"{type(error).__name__} in the harness"
        raise
    finally:
        children_killed, confirmed = _stop(agent)
        state: State = "interrupted" if ended == "interrupted" else "timed_out"
        if ended == "ended" and code is not None:
            state = "exited" if code >= 0 else "signalled"
        result = Result(
            state=state,
            exit_code=code if state == "exited" else None,
            signal=-code if state == "signalled" and code is not None else None,
            seconds=time.monotonic() - started,
            log=request.log,
            record=request.record,
            children_killed=children_killed,
            kill_confirmed=confirmed,
        )
        measured = {
            "exit_code": result.exit_code,
            "signal": result.signal,
            "seconds": round(result.seconds, 1),
            "children_killed": children_killed,
            "kill_confirmed": confirmed,
            "log_bytes": os.fstat(sink).st_size,
        }
        final = {**facts, "state": state, "pgid": agent.pid, "measured": measured}
        _write(request.record, {**final, "reason": reason} if reason else final)
    return result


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


def _write(record: Path, data: Mapping[str, object]) -> None:
    """Replace the record in one step, through a new private file with a random name.

    Written in place, a write that was cut short would leave half a record; and a file
    with a known name could be a link someone left. A failed write leaves no file behind.
    """
    handle, name = tempfile.mkstemp(dir=record.parent, prefix=f"{record.name}.", suffix=".part")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(json.dumps(data, indent=2) + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, record)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
