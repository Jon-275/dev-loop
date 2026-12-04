"""Start one coding-agent CLI session and report how it ended.

The benchmark (``devloop.bench.runner``) starts its agents here, and a loop of sessions
can: :func:`request` builds a :class:`Request` for a tool in :data:`TOOLS`, and
:func:`launch` runs it and returns a :class:`Result`. A session is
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
- The CLI version, the model and the tokens are what the tool printed. The agent can
  write the log and replace the binary, so they are a report and nothing checks them.
- The minimal environment only keeps variables from being inherited. With ``HOME`` an
  agent can still read the user's files.
- If the harness is killed with SIGKILL, the agent's group keeps running. The record
  then stays ``running``, which :func:`read_record` reports as ``abandoned``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Literal

State = Literal["exited", "signalled", "timed_out", "stalled", "interrupted"]
#: The variables a session inherits by default; none of them is a login or a token.
MINIMAL = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "TZ",
)
#: The harness's signals that end a session; SIGKILL cannot be handled.
STOPPING = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
#: How often the wait looks for a signal, and how long a killed agent may take to go.
_SLICE = 0.1
_REAP = 5.0
_PRIVATE = 0o600
_VERSION_BYTES = 4096
#: A longer log line is skipped (a report needs short ones); a count this high is not real.
_LINE_BYTES, _CHUNK, _COUNT_LIMIT = 4 * 1024 * 1024, 64 * 1024, 2**63
#: At most this much of the log is read back, so a log the agent grew to any size (a sparse
#: file of 2**50 bytes is one call) cannot hold up the final record.
_LOG_BYTES = 256 * 1024 * 1024
#: The longest model name or CLI version kept, after unprintable characters are dropped.
_TEXT_CHARACTERS = 100
_TRUST = (
    "printed by the tool and its version command, not verified: the agent can write the "
    "log and replace the binary"
)
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
#: The log is also read back, through the same handle, for what the session reported.
_NEW_LOG = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_APPEND


@dataclass(frozen=True)
class Environment:
    """What a session starts with: built by :func:`minimal_env` or :func:`inherited_env`."""

    #: ``minimal`` or ``inherited``.
    mode: str
    values: Mapping[str, str]
    #: How many of the caller's variables were not passed.
    not_passed: int


@dataclass(frozen=True)
class Settings:
    """What a session asks its tool to allow. The tool applies it; devloop enforces nothing."""

    allowed_tools: tuple[str, ...]
    max_turns: int


@dataclass(frozen=True)
class Tokens:
    """The tokens a session reported, by kind.

    A kind the tool does not report is None, with its reason in ``Reported.not_known``
    under ``tokens.<kind>``; never 0. A session that reported no kind has no ``Tokens``.
    """

    input: int | None
    output: int | None
    cache_read: int | None
    cache_write: int | None

    def __post_init__(self) -> None:
        """Refuse tokens with no kind known: that is ``tokens=None``, said one way only."""
        if all(value is None for value in asdict(self).values()):
            raise ValueError("tokens with no kind known are not tokens: use None")


@dataclass(frozen=True)
class Reported:
    """What a session said about itself. None is not known, with the reason in ``not_known``.

    These come from the tool's own output and its ``--version``. The agent can write the
    log and can replace the binary, so they are a report: nothing here is verified, and a
    budget must not rely on them alone.
    """

    cli_version: str | None = None
    model: str | None = None
    tokens: Tokens | None = None
    not_known: Mapping[str, str] = field(default_factory=dict)
    #: Log lines longer than the line limit, which were not read.
    lines_skipped: int = 0
    #: More that the tool reported, shown as it said it and added to no total.
    details: Mapping[str, str] = field(default_factory=dict)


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
    #: The command that prints the CLI's version; empty when there is none to ask.
    version_argv: tuple[str, ...] = ()
    #: The watchdog: seconds the log may go without a new byte before the session is
    #: stopped as ``stalled``. None: no watchdog, only the time limit.
    idle_timeout: float | None = None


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
    reported: Reported = field(default_factory=Reported)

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


@dataclass
class _Reading:
    """What one read of the log found besides its lines."""

    #: Lines over :data:`_LINE_BYTES`, dropped as they were read.
    skipped: int = 0
    #: Bytes read; fewer than asked when the log was cut short or the read was stopped.
    read: int = 0
    #: Whether a stopping signal to the harness ended the read early.
    stopped: bool = False


def claude_argv(
    binary: str, prompt: str, allowed_tools: Sequence[str], max_turns: int
) -> list[str]:
    """Return the command line that runs Claude Code headless on ``prompt``.

    In print mode a tool call that would prompt is denied: ``acceptEdits`` approves file
    edits, and each Bash command needs its allow rule, one argument per rule. The rules
    may be added to whatever the user's own settings allow (Claude Code's docs do not
    say), and ``--no-session-persistence`` keeps the session from being saved or
    resumed. ``stream-json`` makes the log one event per line as it happens, so a
    stopped session's log still names the model, and a finished one's ends with its
    tokens (:func:`claude_report`).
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
        "--output-format",
        "stream-json",
        "--verbose",
        "--allowedTools",
        *allowed_tools,
    ]


def _devloop_first(path: str) -> str:
    """Return ``path`` with this devloop's and its Python's folder first."""
    return os.pathsep.join([str(Path(sys.executable).parent), path])


def minimal_env(
    inherit: Sequence[str] = (),
    extra: Mapping[str, str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Environment:
    """Return the environment with only the :data:`MINIMAL` variables and those named.

    ``inherit`` names more variables to copy from the caller (a login variable, a proxy);
    ``extra`` sets values. Nothing else is inherited, so a token in the caller's shell
    is not in the session's starting environment. This devloop is first on ``PATH``.
    """
    source = os.environ if environ is None else environ
    names = {*MINIMAL, *inherit}
    values = {name: source[name] for name in sorted(names) if name in source}
    values.update(extra or {})
    values["PATH"] = _devloop_first(values.get("PATH", ""))
    return Environment("minimal", values, len(set(source) - set(values)))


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


@dataclass(frozen=True)
class Tool:
    """How to start one agent CLI and read what it reported."""

    #: binary, prompt, settings -> the command line.
    command: Callable[[str, str, Settings], list[str]]
    #: binary -> the command line that prints the CLI's version.
    version: Callable[[str], list[str]]
    #: the log's lines -> the model and tokens found in them.
    report: Callable[[Iterable[bytes]], Reported]
    install: str
    #: What the record says the tool was asked to enforce, over the default (none).
    permissions: Mapping[str, str] = field(default_factory=dict)


def claude_report(lines: Iterable[bytes]) -> Reported:
    """Return the model and tokens in a Claude Code ``stream-json`` log.

    The model is the first ``system``/``init`` line's; the tokens are the last ``result``
    line's ``modelUsage``, summed over its models, which covers subagents too. A line
    that is not such an event is skipped: a log in another format gives nothing known.
    """
    model: object = None
    usage: object = None
    results = 0
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):  # not JSON, not UTF-8, or nested too deep
            continue
        if not isinstance(event, dict):
            continue
        if (event.get("type"), event.get("subtype")) == ("system", "init") and model is None:
            model = event.get("model")
        elif event.get("type") == "result":
            results += 1
            usage = event.get("modelUsage")
    not_known: dict[str, str] = {}
    model = _printable(model) if isinstance(model, str) else None
    if model is None:
        not_known["model"] = "the log has no init line that names a model"
    tokens = _claude_tokens(usage)
    if results == 0:
        not_known["tokens"] = "the log has no result line, so the tool reported no tokens"
    elif isinstance(tokens, str):
        not_known["tokens"] = tokens
    return Reported(
        model=model, tokens=tokens if isinstance(tokens, Tokens) else None, not_known=not_known
    )


def _claude_tokens(usage: object) -> Tokens | str:
    """Return the sum of a ``modelUsage`` table, or why not: a count missing or 2**63 up."""
    malformed = "the result line's modelUsage is missing or not token counts"
    if not isinstance(usage, dict) or not usage:
        return malformed
    kinds = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
    totals = [0, 0, 0, 0]
    for model in usage.values():
        if not isinstance(model, dict):
            return malformed
        for index, kind in enumerate(kinds):
            count = model.get(kind)
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                return malformed
            if count >= _COUNT_LIMIT or totals[index] + count >= _COUNT_LIMIT:
                return "the result line's modelUsage has a count or a sum of 2**63 or more"
            totals[index] += count
    return Tokens(*totals)


def _printable(text: str) -> str | None:
    """Return ``text`` with unprintable characters dropped, trimmed and cut to 100, or None."""
    kept = "".join(char for char in text[: _TEXT_CHARACTERS * 10] if char.isprintable())
    return kept.strip()[:_TEXT_CHARACTERS] or None


def gemini_argv(binary: str, prompt: str, policy: Path | None = None) -> list[str]:
    """Return the command line that runs Gemini CLI headless on ``prompt``.

    Checked against ``gemini --help`` and the code of Gemini CLI 0.72.0: ``-p`` runs
    headless, where every call its policy would ask about is denied; ``-o stream-json``
    prints one event per line; ``auto_edit`` approves file edits; ``--skip-trust`` trusts
    the working folder, so its ``.gemini/settings.json`` applies; ``-e none`` and the MCP
    allow list turn off extensions and MCP servers. ``policy`` is a policy
    file of allow and deny rules (the benchmark writes one); without it Gemini's own
    defaults apply. A prompt starting with ``/`` or ``@`` is refused: Gemini reads it as a
    command or a file to include.
    """
    if prompt.startswith(("/", "@")):
        raise ValueError("a prompt for gemini cannot start with '/' or '@': it reads it as more")
    argv = [binary, "-p", prompt, "-o", "stream-json", "--approval-mode", "auto_edit"]
    # ``-e none`` loads no extension; an MCP allow list naming only "none" allows no
    # server (an empty list would allow every one).
    argv += ["--skip-trust", "-e", "none", "--allowed-mcp-server-names", "none"]
    return [*argv, *(["--policy", str(policy)] if policy else [])]


def _gemini_tokens(models: object) -> Tokens | str:
    """Return the sum over ``result.stats.models``, or why not: none, or a bad count."""
    if not isinstance(models, dict) or not models:
        return "the result line names no model's tokens"
    totals = [0, 0, 0]
    for usage in models.values():
        counts = [usage.get(k) if isinstance(usage, dict) else None for k in _GEMINI_KINDS]
        for index, count in enumerate(counts):
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                return f"the result line's {_GEMINI_KINDS[index]} is missing or not a count"
            if totals[index] + count >= _COUNT_LIMIT:
                return "the result line has a count or a sum of 2**63 or more"
            totals[index] += count
    return Tokens(totals[0], totals[1], totals[2], None)


#: The kinds Gemini reports per model in ``result.stats.models``: input not cached,
#: output (its thinking is not in it) and cached input.
_GEMINI_KINDS = ("input", "output_tokens", "cached")


def gemini_report(lines: Iterable[bytes]) -> Reported:
    """Return the model asked for and the tokens in a Gemini CLI ``stream-json`` log.

    The model is the first ``init`` line's: the model asked for, maybe an alias. The
    tokens are the one ``result`` line's ``stats.models``, summed over every model that
    answered (routing and utility calls too): input (not cached), output and cache read.
    Gemini reports no cache write. A log with no ``result`` line or more than one gives no
    tokens. Its total, its status and the models used are kept apart, added to no total.
    """
    model: object = None
    results: list[object] = []
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "init" and model is None:
            model = event.get("model")
        elif event.get("type") == "result":
            results.append(event)
    not_known: dict[str, str] = {}
    model = _printable(model) if isinstance(model, str) else None
    if model is None:
        not_known["model"] = "the log has no init line that names a model"
    if len(results) != 1 or not isinstance(results[0], dict):
        not_known["tokens"] = f"the log has {len(results)} result lines, not one"
        return Reported(model=model, not_known=not_known)
    stats = results[0].get("stats")
    models = stats.get("models") if isinstance(stats, dict) else None
    tokens = _gemini_tokens(models)
    if isinstance(tokens, str):
        not_known["tokens"] = tokens
        return Reported(model=model, not_known=not_known)
    not_known["tokens.cache_write"] = "Gemini CLI reports no cache-write count"
    total = stats.get("total_tokens") if isinstance(stats, dict) else None
    details = {
        "status": _printable(str(results[0].get("status"))) or "none",
        "models used": _printable(", ".join(sorted(str(m) for m in models or {}))) or "none",
        "total_tokens": str(total)
        if isinstance(total, int) and not isinstance(total, bool)
        else "not reported",
    }
    return Reported(model=model, tokens=tokens, not_known=not_known, details=details)


#: The agent CLIs a session can start, by tool name. Nothing else is ever run.
TOOLS: dict[str, Tool] = {
    "claude": Tool(
        command=lambda binary, prompt, settings: claude_argv(
            binary, prompt, settings.allowed_tools, settings.max_turns
        ),
        version=lambda binary: [binary, "--version"],
        report=claude_report,
        install="install Claude Code and sign in: https://code.claude.com/docs",
    ),
    "gemini": Tool(
        command=lambda binary, prompt, settings: gemini_argv(binary, prompt),
        version=lambda binary: [binary, "--version"],
        report=gemini_report,
        install="install Gemini CLI and sign in by running gemini once: "
        "https://geminicli.com/docs/get-started/authentication/",
        permissions={
            "approvals": "asked of gemini: auto_edit, and the policy file on the command "
            "line if any; in headless mode it denies what its policy would ask about",
            "bounds": "no turn limit on the command line: the time limit only",
        },
    ),
}


def request(
    tool: str,
    prompt: str,
    cwd: Path,
    timeout: float,
    settings: Settings,
    out: Path,
    binary: str | None = None,
    environment: Environment | None = None,
    idle_timeout: float | None = None,
) -> Request:
    """Return the request that runs ``tool`` on ``prompt`` in ``cwd``, files under ``out``.

    The binary (the tool's name unless ``binary`` is given) is looked up once, on the
    session's own ``PATH``, and the request holds its full path. Without ``environment``
    the session gets :func:`minimal_env`. Raises ValueError for a tool that is not in
    :data:`TOOLS` or a prompt the tool could read as an option, and FileNotFoundError
    when the binary is not there.
    """
    if tool not in TOOLS:
        raise ValueError(f"unknown tool {tool!r}; the tools are: {', '.join(sorted(TOOLS))}")
    if not prompt.strip() or prompt.startswith("-"):
        raise ValueError(
            "a prompt cannot be empty or start with '-': the tool reads it as an option"
        )
    environment = minimal_env() if environment is None else environment
    found = shutil.which(binary or tool, path=environment.values.get("PATH", ""))
    if found is None:
        raise FileNotFoundError(f"{binary or tool} not found; {TOOLS[tool].install}")
    path = str(Path(found).absolute())
    return Request(
        tool=tool,
        argv=tuple(TOOLS[tool].command(path, prompt, settings)),
        prompt=prompt,
        cwd=cwd,
        timeout=timeout,
        log=out / "agent.log",
        record=out / "session.json",
        environment=environment,
        version_argv=tuple(TOOLS[tool].version(path)),
        idle_timeout=idle_timeout,
    )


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
            sink = os.open(request.log, _NEW_LOG, _PRIVATE)
        except OSError:  # no record exists yet, so the lock is nobody's: a retry can start
            _release(lock, _lock_path(request.record))
            raise
        try:
            os.close(os.open(request.record, _NEW, _PRIVATE))
            with _noting(pending) as ignored:
                result = _run(request, sink, pending, _facts(request, ignored))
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
    ``running`` while its harness is still there. A harness writes its final record before
    it lets go of the lock, so a record read as ``running`` is read again once no harness
    holds the lock: a session that ended between the two reads is not called abandoned.

    Raises FileNotFoundError when there is no record yet: :func:`launch` creates it only
    once it holds the lock and has opened the log.
    """
    data = _parse(record)
    if data.get("state") == "running" and not _live(record):
        data = _parse(record)
        if data.get("state") == "running":
            data["state"] = "abandoned"
    return data


def _parse(record: Path) -> dict[str, object]:
    """Return the record's JSON object, or ``running`` with why it could not be read."""
    try:
        parsed: object = json.loads(record.read_bytes())
        unread = "" if isinstance(parsed, dict) else "not a JSON object"
    except (ValueError, RecursionError) as error:  # empty, not UTF-8 or not JSON
        parsed, unread = None, f"empty or not JSON ({type(error).__name__})"
    if isinstance(parsed, dict):
        return {str(key): value for key, value in parsed.items()}
    return {"state": "running", "reason": f"the record is {unread}"}


def _check(request: Request) -> None:
    """Raise for a request with no real time limit, no command or files where they may not be."""
    limit = request.timeout
    if isinstance(limit, bool) or not isinstance(limit, int | float) or not math.isfinite(limit):
        raise ValueError(f"a session needs a time limit in seconds, not {limit!r}")
    if limit <= 0:
        raise ValueError(f"a session needs a time limit above 0 seconds, not {limit!r}")
    idle = request.idle_timeout
    if idle is not None and (
        isinstance(idle, bool)
        or not isinstance(idle, int | float)
        or not math.isfinite(idle)
        or not 0 < idle < limit
    ):
        raise ValueError(f"a silence limit must be above 0 and below the time limit, not {idle!r}")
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


def _release(lock: int, path: Path) -> None:
    """Remove the lock file at ``path`` only if it is still the file ``lock`` holds.

    Another process may have put its own file there since; that one is not removed.
    """
    try:
        there = os.lstat(path)
    except FileNotFoundError:
        return
    held = os.fstat(lock)
    if (there.st_dev, there.st_ino) == (held.st_dev, held.st_ino):
        path.unlink()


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


def _facts(request: Request, ignored: tuple[int, ...] | None) -> dict[str, object]:
    """Return what the record says about the request: no prompt text, no variable's value.

    ``ignored`` is the stopping signals the caller ignores, or None off the main thread.
    The prompt is replaced wherever it is in an argument (``--prompt=<text>`` too), not
    only when it is a whole argument.
    """
    prompt = request.prompt.encode("utf-8")
    shown = f"<prompt: {len(request.prompt)} characters>"
    signals = "not handled: not on the main thread"
    if ignored is not None:
        names = [signal.Signals(number).name for number in STOPPING if number not in ignored]
        kept = [signal.Signals(number).name for number in ignored]
        signals = "handled" if not kept else f"handled: {', '.join(names) or 'none'}; "
        signals += f"ignored, as the caller had them: {', '.join(kept)}" if kept else ""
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
        "idle_seconds": request.idle_timeout,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "harness_signals": signals,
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
            **(TOOLS[request.tool].permissions if request.tool in TOOLS else {}),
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
def _noting(pending: list[int]) -> Iterator[tuple[int, ...] | None]:
    """Note the harness's stopping signals in ``pending`` instead of dying.

    The handlers only note the signal, so there is no moment when the agent has started
    and an exception keeps it from being stopped. Signals can be handled only on the main
    thread; elsewhere nothing is installed and None is yielded. A signal the caller
    ignores (SIGHUP under ``nohup``, SIGINT for a background job) stays ignored, and the
    ones kept ignored are yielded.
    """
    if threading.current_thread() is not threading.main_thread():
        yield None
        return

    def note(number: int, frame: FrameType | None) -> None:
        """Remember the signal; the wait sees it within a slice."""
        pending.append(number)

    before = {number: signal.getsignal(number) for number in STOPPING}
    for number, handler in before.items():
        if handler != signal.SIG_IGN:
            signal.signal(number, note)
    try:
        yield tuple(number for number, handler in before.items() if handler == signal.SIG_IGN)
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _run(request: Request, sink: int, pending: list[int], facts: dict[str, object]) -> Result:
    """Start the agent, wait, kill its group and write the final record."""
    _write(request.record, {**facts, "state": "running"})
    version: tuple[str | None, str] = (None, "the request names no version command")
    if request.version_argv:
        version = cli_version(request.version_argv, request.environment.values, pending)
    if pending:  # stopped during the version probe: the agent is never started
        return _not_run(request, pending[0], version, facts)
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
    ended: State | Literal["ended"] = "interrupted"
    reason = ""
    try:
        _write(request.record, {**facts, "state": "running", "pgid": agent.pid})
        ended, code = _wait(agent, request.timeout, pending, sink, request.idle_timeout)
        reason = f"signal {pending[0]} to the harness" if pending else ""
    except BaseException as error:
        reason = f"{type(error).__name__} in the harness"
        raise
    finally:
        children_killed, confirmed = _stop(agent)
        size = os.fstat(sink).st_size  # what the session wrote; later writes are not its
        state: State = "timed_out"
        if ended == "interrupted" or ended == "stalled":
            state = ended
        if ended == "stalled":
            reason = reason or f"no output for {request.idle_timeout} seconds: the watchdog"
        if ended == "ended" and code is not None:
            state = "exited" if code >= 0 else "signalled"
        reported = _reported(request, sink, size, version, pending)
        result = Result(
            state=state,
            exit_code=code if state == "exited" else None,
            signal=-code if state == "signalled" and code is not None else None,
            seconds=time.monotonic() - started,
            log=request.log,
            record=request.record,
            children_killed=children_killed,
            kill_confirmed=confirmed,
            reported=reported,
        )
        measured = {
            "exit_code": result.exit_code,
            "signal": result.signal,
            "seconds": round(result.seconds, 1),
            "children_killed": children_killed,
            "kill_confirmed": confirmed,
            "log_bytes": size,
        }
        said = {"trust": _TRUST, **asdict(reported)}
        final = {**facts, "state": state, "pgid": agent.pid, "measured": measured, "reported": said}
        _write(request.record, {**final, "reason": reason} if reason else final)
    return result


def _not_run(
    request: Request, number: int, version: tuple[str | None, str], facts: dict[str, object]
) -> Result:
    """Record and return a session the harness was stopped before it started."""
    why = "the agent was not started"
    gaps = {"model": why, "tokens": why, **({} if version[0] else {"cli_version": version[1]})}
    reported = Reported(version[0], not_known=gaps)
    reason = f"signal {number} to the harness before the agent started"
    said = {"trust": _TRUST, **asdict(reported)}
    _write(request.record, {**facts, "state": "interrupted", "reason": reason, "reported": said})
    return Result("interrupted", None, None, 0.0, request.log, request.record, None, True, reported)


def cli_version(
    argv: Sequence[str], env: Mapping[str, str], pending: Sequence[int] = ()
) -> tuple[str | None, str]:
    """Run the tool's version command; return its first line, or None and why not.

    It runs like a session: no input, its own process group, killed when done. It has
    five seconds and at most 4 KiB is read, so a binary that hangs or floods cannot hold
    up or fill anything; a stopping signal in ``pending`` ends the wait within a slice.
    The line is what the binary printed, which proves nothing.
    """
    read, write = os.pipe()
    try:
        probe = subprocess.Popen(
            list(argv),
            cwd=tempfile.gettempdir(),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=write,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as error:
        os.close(read)
        return None, f"the version command could not be run: {type(error).__name__}"
    finally:
        os.close(write)
    data, deadline = b"", time.monotonic() + _REAP
    try:
        while len(data) < _VERSION_BYTES and b"\n" not in data and not pending:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            # In slices: a select a signal interrupts is retried, so it would not see it.
            ready, _, _ = select.select([read], [], [], min(_SLICE, left))
            if not ready:
                continue
            chunk = os.read(read, _VERSION_BYTES - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        _stop(probe)
        os.close(read)
    line = _printable(data.decode("utf-8", "replace").split("\n")[0])
    if line:
        return line, ""
    if pending:
        return None, f"signal {pending[0]} to the harness stopped the version command"
    return None, "the version command printed nothing in time"


def _reported(
    request: Request,
    sink: int,
    size: int,
    version: tuple[str | None, str],
    pending: Sequence[int] = (),
) -> Reported:
    """Return what the session reported, read from the harness's own handle on the log.

    Reading by path would follow whatever the agent put there since; the handle still
    names the file the session wrote to. At most the first ``size`` bytes, and never more
    than :data:`_LOG_BYTES`, are read at an offset of devloop's own, so a process still
    writing or seeking cannot hold this up. A stopping signal that comes during the read
    ends it. Whenever the read did not cover the whole log, the tokens are not known: the
    last result line may be in the part not read.
    """
    tool = TOOLS.get(request.tool)
    reading, read = _Reading(), False
    if tool is None:
        unknown = f"devloop has no reader for the tool {request.tool!r}"
        found = Reported(not_known={"model": unknown, "tokens": unknown})
    else:
        before = len(pending)
        try:
            lines = _lines(sink, min(size, _LOG_BYTES), reading, lambda: len(pending) > before)
            found, read = tool.report(lines), True
        except OSError as error:  # not known, with the reason: the session's ending is kept
            unread = f"the log could not be read: {type(error).__name__}"
            found = Reported(not_known={"model": unread, "tokens": unread})
    not_known = {**found.not_known, **({} if version[0] else {"cli_version": version[1]})}
    gap = ""  # why the last result line may not have been read; the first that holds
    if reading.stopped:
        gap = f"a signal to the harness stopped the log's read after {reading.read} bytes"
        if found.model is None:
            not_known["model"] = gap
    elif read and size > _LOG_BYTES:
        gap = f"the log is over {_LOG_BYTES // 2**20} MiB ({size} bytes); only its start was read"
    elif reading.skipped:
        over = f"{reading.skipped} log lines over {_LINE_BYTES // 2**20} MiB were not read"
        gap = f"{over}, and the last result line may be one of them"
    elif read and reading.read < size:
        gap = f"the log was cut after the session ended: {reading.read} of {size} bytes were read"
    if gap:
        not_known["tokens"] = gap
    tokens = None if gap else found.tokens
    details = {} if gap else found.details
    return Reported(version[0], found.model, tokens, not_known, reading.skipped, details)


def _lines(
    sink: int, size: int, reading: _Reading, stop: Callable[[], bool] = lambda: False
) -> Iterator[bytes]:
    """Yield the lines in ``sink``'s first ``size`` bytes, read at devloop's own offsets.

    A line over :data:`_LINE_BYTES` is dropped as it is read and counted in ``reading``,
    which also gets the bytes read, and whether ``stop`` ended the read before ``size``.
    """
    line, over = b"", False
    while reading.read < size:
        if stop():
            reading.stopped = True
            return
        chunk = os.pread(sink, min(_CHUNK, size - reading.read), reading.read)
        if not chunk:  # the log was cut short
            break
        reading.read += len(chunk)
        *ends, rest = chunk.split(b"\n")
        for part in ends:
            if over or len(line) + len(part) > _LINE_BYTES:
                reading.skipped += 1
            else:
                yield line + part
            line, over = b"", False
        line += rest
        if over or len(line) > _LINE_BYTES:
            line, over = b"", True
    if over:
        reading.skipped += 1
    elif line:
        yield line


def _wait(
    agent: subprocess.Popen[bytes],
    timeout: float,
    pending: Sequence[int],
    sink: int,
    idle: float | None = None,
) -> tuple[State | Literal["ended"], int | None]:
    """Wait in slices; return ``ended`` and the exit code, or how the wait was cut short.

    With ``idle``, the watchdog: once the log (``sink``) has had no new byte for ``idle``
    seconds, the session is ``stalled``. It looks at the log's size each slice, so a
    session that keeps writing, whatever it writes, is not stalled.
    """
    started = time.monotonic()
    deadline = started + timeout
    size, grew = os.fstat(sink).st_size, started
    while not pending:
        now = time.monotonic()
        left = deadline - now
        if left <= 0:
            return "timed_out", None
        if idle is not None:
            if os.fstat(sink).st_size != size:
                size, grew = os.fstat(sink).st_size, now
            elif now - grew >= idle:
                return "stalled", None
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
