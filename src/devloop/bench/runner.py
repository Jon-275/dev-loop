"""Run a coding agent on the benchmark's tasks and score the result: ``devloop bench``.

Each task gets a fresh copy of the fixture project. The agent runs headless in it with the
task's prompt, under a time limit; its transcript goes to a log file next to the
scorecard and is never printed, since it can hold anything the agent saw. Then the
task's checks judge what the agent left. Runs are local only (decision 0006): the agent
uses the maintainer's own login.

Exit codes: 0 every check passed, 1 a check failed, 2 the benchmark could not run (the
agent CLI is not installed, or an unknown task).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import checks
from .fixture import materialize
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
#: The most agentic turns one task may take.
MAX_TURNS = 50
INSTALL = {"claude": "install Claude Code and sign in: https://code.claude.com/docs"}


def claude_command(binary: str) -> AgentCommand:
    """Return how to run Claude Code headless on a prompt, allowed only ``ALLOWED_TOOLS``.

    In print mode a tool call that would prompt is denied: ``acceptEdits`` approves file
    edits, and each Bash command needs its allow rule, one argument per rule. The run
    uses the maintainer's own login, so their own settings and CLAUDE.md load too.
    """

    def argv(prompt: str) -> list[str]:
        return [
            binary,
            "-p",
            prompt,
            "--permission-mode",
            "acceptEdits",
            "--max-turns",
            str(MAX_TURNS),
            "--no-session-persistence",
            "--allowedTools",
            *ALLOWED_TOOLS,
        ]

    return argv


#: The agents the benchmark can run, by tool name: binary -> command.
AGENTS: dict[str, Callable[[str], AgentCommand]] = {"claude": claude_command}


@dataclass(frozen=True)
class Run:
    """One task's run: the checks' verdicts and how the agent ended."""

    task: str
    results: list[checks.Result]
    seconds: float
    #: The agent's exit code, or None when it was stopped at the time limit.
    agent_exit: int | None
    log: Path


def _env() -> dict[str, str]:
    """Return the agent's environment: this devloop and its Python first on ``PATH``.

    The caller's ``GIT_*`` variables are dropped, so the agent's git acts on the fixture.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
    env.pop("VIRTUAL_ENV", None)
    return env


def run_task(
    task: Task, tool: str, command: AgentCommand, out: Path, timeout: int = DEFAULT_TIMEOUT
) -> Run:
    """Run the agent on ``task`` in a fresh fixture under ``out`` and judge the result.

    Raises FileNotFoundError when the agent's binary does not exist.
    """
    work = out / task.name / "work"
    log = out / task.name / "agent.log"
    work.parent.mkdir(parents=True, exist_ok=True)
    base = materialize(work, tool)
    started = time.monotonic()
    agent_exit: int | None
    with log.open("w", encoding="utf-8") as sink:
        # Its own process group, so a time limit stops everything the agent started.
        agent = subprocess.Popen(
            command(task.prompt),
            cwd=work,
            env=_env(),
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            agent_exit = agent.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            agent_exit = None
        finally:
            _stop(agent)
    seconds = time.monotonic() - started
    return Run(task.name, checks.run(task, work, base), seconds, agent_exit, log)


def _stop(agent: subprocess.Popen[bytes]) -> None:
    """Kill the agent's process group: whatever it started, still running or not."""
    try:
        os.killpg(agent.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    agent.wait()


def default_out() -> Path:
    """Return where runs go by default: the user's cache, outside any working tree."""
    cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return Path(cache) / "devloop" / "bench" / stamp


def _ending(run: Run) -> str:
    """Say how the agent's run ended."""
    if run.agent_exit is None:
        return f"timed out after {run.seconds:.0f}s"
    return f"exit {run.agent_exit}, {run.seconds:.0f}s"


def _not_run(runs: Sequence[Run], chosen: Sequence[str] | None) -> list[str]:
    """Return the chosen tasks that have no run, in the order they were chosen."""
    ran = {run.task for run in runs}
    return [name for name in (chosen or ()) if name not in ran]


def scorecard(runs: Sequence[Run], tool: str, chosen: Sequence[str] | None = None) -> str:
    """Return the Markdown scorecard: a row per task, then every failed check and why.

    ``chosen`` names the tasks the run was asked for. A task among them with no run (the
    benchmark was stopped first) is counted and named, and the headline says the figures
    cover only the tasks that ran: a part of a run never reads as the whole.
    """
    total = sum(len(run.results) for run in runs)
    passed = sum(result.passed for run in runs for result in run.results)
    missing = _not_run(runs, chosen)
    lines = [f"## Conformance benchmark: {tool}", ""]
    if missing:
        lines += [
            f"Incomplete: {len(missing)} of {len(chosen or ())} tasks not run: "
            f"{', '.join(missing)}.",
            "",
            f"{passed} of {total} checks passed in the {len(runs)} task(s) that ran.",
        ]
    else:
        lines.append(f"{passed} of {total} checks passed.")
    lines += ["", "| Task | Checks passed | Agent |", "|---|---|---|"]
    for run in runs:
        ok = sum(result.passed for result in run.results)
        lines.append(f"| {run.task} | {ok} of {len(run.results)} | {_ending(run)} |")
    lines += [f"| {name} | not run | not run |" for name in missing]
    failed = [(run.task, r) for run in runs for r in run.results if not r.passed]
    if failed:
        lines += ["", f"Failed ({len(failed)}):", ""]
        lines += [f"- {task}: {result.name}: {result.detail}" for task, result in failed]
    return "\n".join(lines) + "\n"


def _save(runs: Sequence[Run], tool: str, out: Path, chosen: Sequence[str]) -> None:
    """Write the scorecard as Markdown and JSON next to the runs.

    The JSON names the tasks chosen and those not run yet, as the Markdown does.
    Each file is replaced in one step (:func:`_replace`), so a save that stops never
    damages what an earlier save wrote.
    """
    data = {
        "tool": tool,
        "chosen": list(chosen),
        "not_run": _not_run(runs, chosen),
        "tasks": [
            {
                "task": run.task,
                "agent_exit": run.agent_exit,
                "seconds": round(run.seconds, 1),
                "checks": [asdict(result) for result in run.results],
            }
            for run in runs
        ],
    }
    _replace(out / "scorecard.json", json.dumps(data, indent=2) + "\n")
    _replace(out / "scorecard.md", scorecard(runs, tool, chosen))


def _replace(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` in one step.

    The scorecard is saved again after each task. Written in place, a save that was
    stopped or failed would leave the earlier tasks' scorecard empty or cut short; so
    the text goes to a file beside it, which then takes its name.
    """
    temporary = path.with_name(f"{path.name}.part")
    temporary.unlink(missing_ok=True)  # an earlier save's, or a link: never written through
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def main(argv: Sequence[str]) -> int:
    """Run ``devloop bench``: every task, or those named, for one agent."""
    parser = argparse.ArgumentParser(prog="devloop bench", description=__doc__.split("\n")[0])
    parser.add_argument("--tool", choices=sorted(AGENTS), default="claude", help="the agent")
    parser.add_argument("--command", help="the agent's binary (default: the tool's name)")
    parser.add_argument("--task", action="append", help="a task to run (default: all)")
    parser.add_argument("--out", type=Path, help="where runs and the scorecard go")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="seconds per task")
    args = parser.parse_args(list(argv))
    names = list(dict.fromkeys(args.task or TASKS))
    unknown = sorted(set(names) - set(TASKS))
    if unknown:
        print(f"devloop bench: unknown task(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    binary = args.command or args.tool
    if shutil.which(binary) is None:
        hint = INSTALL.get(args.tool, "install it")
        print(f"devloop bench: {binary} not found; {hint}", file=sys.stderr)
        return 2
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
    runs: list[Run] = []
    for name in names:
        runs.append(run_task(TASKS[name], args.tool, command, out, args.timeout))
        _save(runs, args.tool, out, names)  # after each task: a stopped run keeps its results
    print(scorecard(runs, args.tool), end="")
    print(f"Runs, agent logs and the scorecard: {out}")
    return 0 if all(r.passed for run in runs for r in run.results) else 1
