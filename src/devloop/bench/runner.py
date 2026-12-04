"""Run a coding agent on the benchmark's tasks and score the result: ``devloop bench``.

Each task gets a fresh copy of the fixture project. The agent runs headless in it with the
task's prompt, under a time limit; its transcript goes to a log file next to the
scorecard and is never printed, since it can hold anything the agent saw. Then the
task's checks judge what the agent left. Runs are local only (decision 0006): the agent
uses the maintainer's own login.

Exit codes: 0 every check passed, 1 a check failed, 2 the benchmark could not run (the
agent CLI is not installed, an unknown task, or hidden tests devloop cannot read), 3 no
check failed but a task was not judged.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

from devloop import session

from . import checks, hidden
from .fixture import materialize
from .scorecard import Run as Run  # runner.Run, as before the scorecard moved
from .scorecard import Slot, as_json, card, markdown, plan
from .tasks import TASKS, Task

AgentCommand = Callable[[str], list[str]]

#: What the agent may do without asking: read and edit files, and run git, Python and
#: devloop. These rules name commands; they are not a sandbox. Python and git can reach
#: the network and any file the maintainer can, so run the benchmark only with an agent
#: and a fixture you trust (docs/benchmark.md).
ALLOWED_TOOLS = (
    "Read",
    "Edit",
    "Write",
    "Glob",
    "Grep",
    "Bash(git *)",
    "Bash(python *)",
    "Bash(python3 *)",
    "Bash(devloop *)",
)
DEFAULT_TIMEOUT = 900
#: The most trials of each task one run may ask for, so spend has a bound (owner, 2026-12-03).
MAX_TRIALS = 10
#: The most agentic turns one task may take.
MAX_TURNS = 50
INSTALL = {"claude": "install Claude Code and sign in: https://code.claude.com/docs"}
#: Why a task is not judged when its killed agent was still there after the wait.
STILL_RUNNING = "the agent was still running after it was killed, so its files could still change"


#: The signals that stop the benchmark besides Ctrl-C (which raises KeyboardInterrupt).
STOPS = (signal.SIGTERM, signal.SIGHUP)


class Stopped(BaseException):
    """SIGTERM or SIGHUP stopped the benchmark: raised so the trial is saved first.

    A BaseException, like KeyboardInterrupt, so no ``except Exception`` takes it for an
    error. ``devloop bench`` ends by the same signal once the scorecard is saved.
    """

    def __init__(self, number: int) -> None:
        """Note the signal ``number`` that stopped the benchmark."""
        super().__init__(f"signal {number} stopped the benchmark")
        self.number = number


@contextmanager
def _stopping() -> Iterator[None]:
    """Make SIGTERM and SIGHUP raise :class:`Stopped` while the benchmark runs.

    Without this their default action ends the process at once, so the stopped trial was
    never saved. A session that is running notes the signal, stops its agent and delivers
    it again here once it is done. A signal the caller ignores stays ignored, and the
    caller's handlers come back on the way out. Off the main thread nothing is installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(number: int, frame: FrameType | None) -> None:
        """Raise :class:`Stopped` for the signal ``number``."""
        raise Stopped(number)

    before = {number: signal.getsignal(number) for number in STOPS}
    for number, handler in before.items():
        if handler != signal.SIG_IGN:
            signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


@contextmanager
def _held() -> Iterator[None]:
    """Hold Ctrl-C, SIGTERM and SIGHUP while the scorecard is saved; deliver the first after.

    A stop that comes during a save only notes its signal, so the save finishes, both
    files with it; then the signal goes to the handler that was in place, which stops the
    run as it would have. A signal the caller ignores stays ignored. Off the main thread
    nothing is installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending: list[int] = []

    def note(number: int, frame: FrameType | None) -> None:
        """Remember the signal ``number``; it is delivered once the save is done."""
        pending.append(number)

    numbers = (signal.SIGINT, *STOPS)
    before = {number: signal.getsignal(number) for number in numbers}
    for number, handler in before.items():
        if handler != signal.SIG_IGN:
            signal.signal(number, note)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
        if pending:
            signal.raise_signal(pending[0])


def claude_command(binary: str) -> AgentCommand:
    """Return how to run Claude Code headless on a prompt, allowed only ``ALLOWED_TOOLS``.

    In print mode a tool call that would prompt is denied: ``acceptEdits`` approves file
    edits, and each Bash command needs its allow rule, one argument per rule. The run
    uses the maintainer's own login, so their own settings and CLAUDE.md load too.
    """

    def argv(prompt: str) -> list[str]:
        return session.claude_argv(binary, prompt, ALLOWED_TOOLS, MAX_TURNS)

    return argv


#: The agents the benchmark can run, by tool name: binary -> command.
AGENTS: dict[str, Callable[[str], AgentCommand]] = {"claude": claude_command}


def run_task(
    task: Task,
    tool: str,
    command: AgentCommand,
    out: Path,
    timeout: int = DEFAULT_TIMEOUT,
    version: Sequence[str] = (),
    trial: int = 1,
    *,
    tests: hidden.Hidden,
) -> Run:
    """Run the agent on ``task`` in a fresh fixture under ``out`` and judge the result.

    ``version`` is the command that prints the agent CLI's version, for the session's record.
    ``tests`` is the task's hidden tests, read before any agent started.
    The trial's files go to ``<out>/<task>/trial-<trial>/``.
    A task whose agent was not confirmed stopped is not judged, since its files could
    still change. Raises FileNotFoundError when the agent's binary does not exist.
    """
    folder = out / task.name / f"trial-{trial}"
    work, log = folder / "work", folder / "agent.log"
    folder.mkdir(parents=True, exist_ok=True)
    base = materialize(work, tool)
    request = session.Request(
        tool=tool,
        argv=tuple(command(task.prompt)),
        prompt=task.prompt,
        cwd=work,
        timeout=timeout,
        log=log,
        record=folder / "session.json",
        environment=environment(),
        version_argv=tuple(version),
    )
    ended = session.launch(request)
    if ended.state == "interrupted":
        raise InterruptedError(f"{task.name}: the benchmark was stopped; the trial is not judged")
    # As before the launcher moved: a negative exit is the signal that ended the agent.
    agent_exit = -ended.signal if ended.signal is not None else ended.exit_code
    said = ended.reported
    if not ended.kill_confirmed:
        return Run(task.name, [], ended.seconds, agent_exit, log, STILL_RUNNING, trial, said)
    results = checks.run(task, work, base, tests)
    return Run(task.name, results, ended.seconds, agent_exit, log, None, trial, said)


def environment() -> session.Environment:
    """Return what the agent starts with: the caller's environment (docs/benchmark.md)."""
    return session.inherited_env()


def default_out() -> Path:
    """Return where runs go by default: the user's cache, outside any working tree."""
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Path(cache) / "devloop" / "bench" / stamp


def scorecard(
    runs: Sequence[Run],
    tool: str,
    planned: Sequence[Slot] | None = None,
    interrupted: Sequence[Slot] = (),
    hidden_tests: Mapping[str, str] | None = None,
) -> str:
    """Return the Markdown scorecard of ``runs`` out of ``planned`` (default: those that ran)."""
    scored = card(runs, tool, planned, interrupted, hidden_tests, environment().mode)
    return markdown(scored)


def _save(
    runs: Sequence[Run],
    tool: str,
    out: Path,
    planned: Sequence[Slot],
    interrupted: Sequence[Slot] = (),
    hidden_tests: Mapping[str, str] | None = None,
    errors: Mapping[Slot, str] | None = None,
) -> None:
    """Write the scorecard as Markdown and JSON next to the runs: every save goes here.

    Both name the planned trials that were stopped, ended in an error or not run yet.
    Both files are written in full beside their names first, and only then take them
    (:func:`_part`), so a save that fails never damages an earlier one. A stop during the
    save is held until both have their names (:func:`_held`), so the two always agree;
    only SIGKILL or a crash between the two renames could leave them apart.
    """
    with _held():
        scored = card(runs, tool, planned, interrupted, hidden_tests, environment().mode, errors)
        parts = [
            (_part(out / "scorecard.json", json.dumps(as_json(scored), indent=2) + "\n"), "json"),
            (_part(out / "scorecard.md", markdown(scored)), "md"),
        ]
        for temporary, suffix in parts:
            os.replace(temporary, out / f"scorecard.{suffix}")


def _part(path: Path, text: str) -> Path:
    """Write ``text`` to a new file beside ``path`` and return it.

    Written in place, a save that was stopped or failed would leave the earlier trials'
    scorecard empty or cut short.
    """
    temporary = path.with_name(f"{path.name}.part")
    temporary.unlink(missing_ok=True)  # an earlier save's, or a link: never written through
    temporary.write_text(text, encoding="utf-8")
    return temporary


def main(argv: Sequence[str]) -> int:
    """Run ``devloop bench``: every task, or those named, for one agent."""
    parser = argparse.ArgumentParser(prog="devloop bench", description=__doc__.split("\n")[0])
    parser.add_argument("--tool", choices=sorted(AGENTS), default="claude", help="the agent")
    parser.add_argument("--command", help="the agent's binary (default: the tool's name)")
    parser.add_argument("--task", action="append", help="a task to run (default: all)")
    parser.add_argument("--out", type=Path, help="where runs and the scorecard go")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per task")
    parser.add_argument(
        "--trials", type=int, default=1, help=f"runs of each task (default 1, at most {MAX_TRIALS})"
    )
    args = parser.parse_args(list(argv))
    names = list(dict.fromkeys(args.task or TASKS))
    unknown = sorted(set(names) - set(TASKS))
    if unknown:
        print(f"devloop bench: unknown task(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    if args.timeout < 1:
        print("devloop bench: --timeout must be at least 1 second", file=sys.stderr)
        return 2
    if args.trials < 1:
        print("devloop bench: --trials must be at least 1", file=sys.stderr)
        return 2
    if args.trials > MAX_TRIALS:
        print(f"devloop bench: --trials can be at most {MAX_TRIALS}", file=sys.stderr)
        return 2
    try:  # before any agent starts, which could change devloop's own files
        tests = {name: hidden.load(TASKS[name]) for name in names}
    except (OSError, ValueError, SyntaxError) as error:
        print(f"devloop bench: the hidden tests cannot be read: {error}", file=sys.stderr)
        return 2
    found = shutil.which(args.command or args.tool)
    if found is None:
        hint = INSTALL.get(args.tool, "install it")
        print(f"devloop bench: {args.command or args.tool} not found; {hint}", file=sys.stderr)
        return 2
    # The agent and its version command run in other folders, so ./claude must not be relative.
    binary = str(Path(found).absolute())
    out: Path = (args.out or default_out()).resolve()
    used = [name for name in ("scorecard.json", "scorecard.md", *names) if (out / name).exists()]
    if used:
        print(
            f"devloop bench: {out} already holds an earlier run ({', '.join(used)}); "
            "give --out a new folder",
            file=sys.stderr,
        )
        return 2
    out.mkdir(parents=True, exist_ok=True)
    command = AGENTS[args.tool](binary)
    version = session.TOOLS[args.tool].version(binary)
    planned = plan(names, args.trials)
    digests = {name: tests[name].sha256 for name in names}
    print(
        f"devloop bench: {len(planned)} agent session(s): {len(names)} task(s) x "
        f"{args.trials} trial(s), each up to {args.timeout}s",
        flush=True,
    )
    runs: list[Run] = []
    trying: Slot | None = None  # the trial whose agent runs, or None between trials
    try:
        with _stopping():
            for name, trial in planned:
                trying = (name, trial)
                run = run_task(
                    TASKS[name],
                    args.tool,
                    command,
                    out,
                    args.timeout,
                    version,
                    trial,
                    tests=tests[name],
                )
                runs.append(run)
                trying = None
                _save(runs, args.tool, out, planned, (), digests)  # a stop keeps the results
    except (KeyboardInterrupt, InterruptedError, Stopped) as stop:  # save, naming the trial
        _save(runs, args.tool, out, planned, [trying] if trying else [], digests)
        if not isinstance(stop, Stopped):
            raise
        signal.raise_signal(stop.number)  # end as the signal would have: 128 + its number
        return 128 + stop.number
    except Exception as error:  # not a stop: saved with the error, then raised
        if trying is None:  # a save failed: the one before it stands
            raise
        why = " ".join(f"{type(error).__name__}: {error}".split())[:300].replace("`", "'")
        _save(runs, args.tool, out, planned, (), digests, {trying: why})
        raise
    print(scorecard(runs, args.tool, planned, (), digests), end="")
    print(f"Runs, agent logs and the scorecard: {out}")
    if not all(r.passed for run in runs for r in run.results):
        return 1
    return 3 if any(run.not_judged for run in runs) else 0
