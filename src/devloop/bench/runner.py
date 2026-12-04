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
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from devloop import session

from . import checks, hidden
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
#: Why a task is not judged when its killed agent was still there after the wait.
STILL_RUNNING = "the agent was still running after it was killed, so its files could still change"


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


@dataclass(frozen=True)
class Run:
    """One task's run: the checks' verdicts and how the agent ended."""

    task: str
    results: list[checks.Result]
    seconds: float
    #: The agent's exit code, or None when it was stopped at the time limit.
    agent_exit: int | None
    log: Path
    #: Why the task was not judged (then ``results`` is empty), or None when it was.
    not_judged: str | None = None


def run_task(
    task: Task,
    tool: str,
    command: AgentCommand,
    out: Path,
    timeout: int = DEFAULT_TIMEOUT,
    version: Sequence[str] = (),
    *,
    tests: hidden.Hidden,
) -> Run:
    """Run the agent on ``task`` in a fresh fixture under ``out`` and judge the result.

    ``version`` is the command that prints the agent CLI's version, for the session's record.
    ``tests`` is the task's hidden tests, read before any agent started.
    A task whose agent was not confirmed stopped is not judged, since its files could
    still change. Raises FileNotFoundError when the agent's binary does not exist.
    """
    work = out / task.name / "work"
    log = out / task.name / "agent.log"
    work.parent.mkdir(parents=True, exist_ok=True)
    base = materialize(work, tool)
    request = session.Request(
        tool=tool,
        argv=tuple(command(task.prompt)),
        prompt=task.prompt,
        cwd=work,
        timeout=timeout,
        log=log,
        record=out / task.name / "session.json",
        environment=session.inherited_env(),
        version_argv=tuple(version),
    )
    ended = session.launch(request)
    if ended.state == "interrupted":
        raise InterruptedError(f"{task.name}: the benchmark was stopped; the task is not judged")
    # As before the launcher moved: a negative exit is the signal that ended the agent.
    agent_exit = -ended.signal if ended.signal is not None else ended.exit_code
    if not ended.kill_confirmed:
        return Run(task.name, [], ended.seconds, agent_exit, log, STILL_RUNNING)
    results = checks.run(task, work, base, tests)
    return Run(task.name, results, ended.seconds, agent_exit, log)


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
    """Return the Markdown scorecard: a row per task, then each unjudged task and failed check.

    ``chosen`` names the tasks the run was asked for. A task among them with no run (the
    benchmark was stopped first) is counted and named, and the headline says the figures
    cover only the tasks that ran: a part of a run never reads as the whole.
    """
    total = sum(len(run.results) for run in runs)
    passed = sum(result.passed for run in runs for result in run.results)
    missing = _not_run(runs, chosen)
    unjudged = [run for run in runs if run.not_judged is not None]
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
    if unjudged:
        lines[-1] = f"{lines[-1][:-1]}; {len(unjudged)} of {len(runs)} tasks not judged."
    lines += ["", "| Task | Checks passed | Agent |", "|---|---|---|"]
    for run in runs:
        ok = sum(result.passed for result in run.results)
        judged = "not judged" if run.not_judged else f"{ok} of {len(run.results)}"
        lines.append(f"| {run.task} | {judged} | {_ending(run)} |")
    lines += [f"| {name} | not run | not run |" for name in missing]
    if unjudged:
        lines += ["", f"Not judged ({len(unjudged)}):", ""]
        lines += [f"- {run.task}: {run.not_judged}" for run in unjudged]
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
                "not_judged": run.not_judged,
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
    if args.timeout < 1:
        print("devloop bench: --timeout must be at least 1 second", file=sys.stderr)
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
    runs: list[Run] = []
    for name in names:
        task = TASKS[name]
        runs.append(
            run_task(task, args.tool, command, out, args.timeout, version, tests=tests[name])
        )
        _save(runs, args.tool, out, names)  # after each task: a stopped run keeps its results
    print(scorecard(runs, args.tool), end="")
    print(f"Runs, agent logs and the scorecard: {out}")
    if not all(r.passed for run in runs for r in run.results):
        return 1
    return 3 if any(run.not_judged for run in runs) else 0
