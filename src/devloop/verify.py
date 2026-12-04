"""``devloop verify``: run every local gate the way CI runs it, and report each one.

The project's own gates come from ``[verify] commands`` in ``devloop.toml`` (lint,
types, tests, the docs build); devloop's are built in and run after them: ``devloop
doctor --check``, ``devloop changelog check`` and ``devloop size --base BASE``. Every
gate runs, even after one fails, and each prints its own output and then one line
with its result and its real exit code.

A gate passes on exit 0 and fails on exit 1 to 125. Anything else is *not judged*: a
program that could not start, exit 126 or 127, a gate killed by a signal or stopped at
its timeout, and a built-in gate's exit 2 (it could not run). The exit is 1 when any
gate failed; 3 when none failed but one was not judged, ``--quick`` skipped one, or
``[verify] commands`` is empty (the project's own gates were never run); 0 only when
every gate ran and passed. An interruption while a gate runs stops it, marks it and the
rest not run, and exits 130. A ``devloop.toml`` that cannot be read exits 2, before any
gate runs. In a stack of branches, pass ``--base`` the branch below, so ``devloop size``
measures this branch alone.

The commands run with the caller's environment (without ``GIT_*``) and files, in the
project root. This is not a sandbox, and it never runs in CI. It is not ``devloop tasks
verify``, which runs a task file's acceptance commands.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from devloop.config import CONFIG_FILE, ConfigError, VerifyCommand, load_config
from devloop.task_verify import _environment, _noting, _stop_if_noted, _wait

PASS, FAIL, NOT_JUDGED, SKIP, NOT_RUN = "PASS", "FAIL", "NOT JUDGED", "SKIP", "NOT RUN"
INTERRUPTED = 130


@dataclass(frozen=True)
class Gate:
    """A gate to run: a project command, or one of devloop's (``builtin``)."""

    command: VerifyCommand
    builtin: bool = False


@dataclass(frozen=True)
class Result:
    """One gate's verdict, its exit code when it had one, and why."""

    name: str
    verdict: str
    exit: int | None = None
    seconds: float = 0.0
    cause: str = ""

    def line(self) -> str:
        """Return the gate's one-line result."""
        if self.verdict in (PASS, FAIL):
            return f"{self.verdict}  {self.name} (exit {self.exit}, {self.seconds:.1f}s)"
        return f"{self.verdict}  {self.name} ({self.cause})"


Runner = Callable[[Gate, Path], Result]


def builtin_gates(base: str) -> list[Gate]:
    """Return devloop's own gates, run by the same Python that runs this command."""
    devloop = (sys.executable, "-m", "devloop.cli")
    return [
        Gate(VerifyCommand("devloop doctor", (*devloop, "doctor", "--check")), builtin=True),
        Gate(VerifyCommand("devloop changelog", (*devloop, "changelog", "check")), builtin=True),
        Gate(VerifyCommand("devloop size", (*devloop, "size", "--base", base)), builtin=True),
    ]


def judge(gate: Gate, code: int, seconds: float) -> Result:
    """Return the verdict on a gate that exited with ``code``."""
    name = gate.command.name
    if code == 0:
        return Result(name, PASS, code, seconds)
    if gate.builtin and code == 2:
        return Result(name, NOT_JUDGED, code, seconds, "exit 2: it could not run")
    if 1 <= code <= 125:
        return Result(name, FAIL, code, seconds)
    if code < 0:
        return Result(name, NOT_JUDGED, code, seconds, f"killed by signal {-code}")
    return Result(name, NOT_JUDGED, code, seconds, f"exit {code}: it could not run")


def run_gate(gate: Gate, root: Path) -> Result:
    """Run ``gate`` in ``root``, its output going straight to this command's own.

    It runs in its own process group, which is killed at the gate's timeout and whenever
    this returns or is interrupted, so nothing it started is left running.
    """
    command, start = gate.command, time.monotonic()
    sys.stdout.flush()
    _stop_if_noted()  # a stop noted already, or during the flush, starts nothing
    try:
        child = _start(command, root)
    except (OSError, ValueError) as error:  # ValueError: a NUL in an argument
        return Result(command.name, NOT_JUDGED, cause=f"could not start: {error}")
    try:
        code = _wait(child, command.timeout)  # a stop noted while it started ends it here
    except subprocess.TimeoutExpired:
        return Result(command.name, NOT_JUDGED, cause=f"timed out after {command.timeout}s")
    finally:  # kill first, then reap: also on an interruption
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        _reap(child)
    return judge(gate, code, time.monotonic() - start)


def _start(command: VerifyCommand, root: Path) -> subprocess.Popen[bytes]:
    """Start ``command`` in ``root`` in its own process group, with no input."""
    return subprocess.Popen(
        list(command.run),
        cwd=root,
        env=_environment(),
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )


def _reap(child: subprocess.Popen[bytes]) -> None:
    """Reap the killed gate with ``os.waitpid``, never with ``Popen.wait``.

    An interruption inside ``Popen.wait`` can leave its internal lock held, and a second
    ``Popen.wait`` would then block forever. A gate already reaped is left as it is.
    """
    if child.returncode is not None:
        return
    try:
        os.waitpid(child.pid, 0)
    except ChildProcessError:  # reaped already, by the interrupted wait
        pass


def run_all(
    gates: Sequence[Gate], root: Path, quick: bool, runner: Runner = run_gate
) -> tuple[list[Result], bool]:
    """Run every gate in order; return the results and whether it was interrupted."""
    results: list[Result] = []
    for index, gate in enumerate(gates):
        if quick and gate.command.slow:
            results.append(Result(gate.command.name, SKIP, cause="--quick"))
            print(results[-1].line())
            continue
        try:
            with _noting() as noted:  # a stop is acted on where the gate's group is killed
                result = runner(gate, root)
            if noted:  # noted after the gate's wait: it is not judged
                raise KeyboardInterrupt
            results.append(result)
        except KeyboardInterrupt:
            results += [Result(g.command.name, NOT_RUN, cause="interrupted") for g in gates[index:]]
            return results, True
        print(results[-1].line(), flush=True)
    return results, False


def exit_code(results: Sequence[Result], configured: bool) -> int:
    """Return 1 if any gate failed, 3 if any was not judged or skipped, else 0.

    ``configured`` is whether ``[verify] commands`` names any gate: without one the
    project's own gates were never run, which is never a pass.
    """
    verdicts = {r.verdict for r in results}
    if FAIL in verdicts:
        return 1
    if verdicts - {PASS} or not configured:
        return 3
    return 0


def summary(results: Sequence[Result], configured: bool) -> list[str]:
    """Return every gate's line again, the counts, and what was not a full check."""
    count = {v: sum(r.verdict == v for r in results) for v in (PASS, FAIL, NOT_JUDGED, SKIP)}
    stopped = sum(r.verdict == NOT_RUN for r in results)
    lines = ["", "devloop verify:", *(f"  {r.line()}" for r in results)]
    lines.append(
        f"{len(results)} gate(s): {count[PASS]} passed, {count[FAIL]} failed, "
        f"{count[NOT_JUDGED]} not judged, {count[SKIP]} skipped, {stopped} not run."
    )
    skipped = [r.name for r in results if r.verdict == SKIP]
    if skipped:
        lines.append(
            f"Not a full check: --quick skipped {', '.join(skipped)}. "
            "Run devloop verify without --quick before you push."
        )
    if not configured:
        lines.append(
            f"[verify] commands in {CONFIG_FILE} is empty, so the project's own gates "
            "(lint, types, tests, docs) were not run: not a full check."
        )
    return lines


def main(argv: Sequence[str], runner: Runner = run_gate) -> int:
    """Parse ``devloop verify`` arguments, run the gates and return the exit code."""
    parser = argparse.ArgumentParser(
        prog="devloop verify",
        description="Run every local gate the way CI runs it (not `devloop tasks verify`).",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    parser.add_argument("--quick", action="store_true", help="skip the gates marked slow")
    parser.add_argument(
        "--base", default="origin/main", help="what devloop size measures from (origin/main)"
    )
    args = parser.parse_args(list(argv))
    root: Path = args.root.resolve()
    try:
        config = load_config(root / CONFIG_FILE)
    except (ConfigError, OSError, UnicodeDecodeError) as error:
        print(f"devloop verify: {error}", file=sys.stderr)
        return 2
    commands = config.verify.commands
    gates = [Gate(c) for c in commands] + builtin_gates(args.base)
    results, interrupted = run_all(gates, root, args.quick, runner)
    print("\n".join(summary(results, bool(commands))))
    if interrupted:
        print("devloop verify: interrupted; the gates marked NOT RUN did not finish.")
        return INTERRUPTED
    return exit_code(results, bool(commands))
