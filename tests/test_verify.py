"""Tests for ``devloop verify``: every local gate, its real exit code, one line each."""

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from devloop import verify as verify_module
from devloop.config import ConfigError, VerifyCommand, parse_config
from devloop.task_verify import _noting
from devloop.verify import (
    FAIL,
    NOT_JUDGED,
    PASS,
    Gate,
    Result,
    _reap,
    builtin_gates,
    main,
    run_all,
    run_gate,
)

PY = sys.executable
BASE = '[framework]\nversion = "0.1"\n'


def _exits(code: int) -> list[str]:
    return [PY, "-c", f"raise SystemExit({code})"]


def _toml(*commands: str) -> str:
    return BASE + "\n[verify]\ncommands = [\n" + "".join(f"  {c},\n" for c in commands) + "]\n"


def _project(tmp_path: Path, text: str) -> Path:
    (tmp_path / "devloop.toml").write_text(text, encoding="utf-8")
    return tmp_path


def _own_only(gate: Gate, root: Path) -> Result:
    """Run the project's gates for real; devloop's own pass without running."""
    if gate.builtin:
        return Result(gate.command.name, PASS, 0)
    return run_gate(gate, root)


def _gate(name: str, run: list[str], *, slow: bool = False, timeout: int = 60) -> str:
    args = ", ".join(f'"{a}"' for a in run)
    return f'{{ name = "{name}", run = [{args}], slow = {str(slow).lower()}, timeout = {timeout} }}'


def test_every_gate_passing_exits_zero_with_one_line_each(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, _toml(_gate("lint", _exits(0)), _gate("types", _exits(0))))
    assert main(["--root", str(root)], _own_only) == 0
    out = capsys.readouterr().out
    assert "  PASS  lint (exit 0, " in out
    assert "  PASS  devloop size (exit 0, 0.0s)" in out
    assert "5 gate(s): 5 passed, 0 failed, 0 not judged, 0 skipped, 0 not run." in out


def test_a_failing_gate_gives_its_real_exit_code_and_the_rest_still_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, _toml(_gate("types", _exits(4)), _gate("tests", _exits(0))))
    assert main(["--root", str(root)], _own_only) == 1
    out = capsys.readouterr().out
    assert "  FAIL  types (exit 4, " in out
    assert "  PASS  tests (exit 0, " in out
    assert "1 failed" in out


def test_quick_skips_a_slow_gate_names_it_and_is_not_a_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(
        tmp_path, _toml(_gate("lint", _exits(0)), _gate("pytest", _exits(1), slow=True))
    )
    assert main(["--root", str(root), "--quick"], _own_only) == 3
    out = capsys.readouterr().out
    assert "  SKIP  pytest (--quick)" in out
    assert "Not a full check: --quick skipped pytest." in out


def test_without_commands_the_project_was_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, BASE)
    assert main(["--root", str(root)], _own_only) == 3
    assert "[verify] commands in devloop.toml is empty" in capsys.readouterr().out


def test_a_program_that_cannot_start_is_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, _toml(_gate("lint", [str(tmp_path / "no-such-program")])))
    assert main(["--root", str(root)], _own_only) == 3
    assert "  NOT JUDGED  lint (could not start: " in capsys.readouterr().out


def test_a_gate_past_its_timeout_is_stopped_and_not_judged(tmp_path: Path) -> None:
    gate = Gate(VerifyCommand("slow", (PY, "-c", "import time; time.sleep(30)"), timeout=1))
    result = run_gate(gate, tmp_path)
    assert (result.verdict, result.cause) == (NOT_JUDGED, "timed out after 1s")


def test_a_gate_at_its_timeout_is_killed_with_everything_it_started(tmp_path: Path) -> None:
    """The whole process group goes: the gate returns at once and its child is gone."""
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([{PY!r}, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    gate = Gate(VerifyCommand("slow", (PY, "-c", script), timeout=2))
    start = time.monotonic()
    result = run_gate(gate, tmp_path)
    assert time.monotonic() - start < 20
    assert result.verdict == NOT_JUDGED
    child = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"the gate's child {child} is still running")


@pytest.mark.parametrize("code", [126, 127])
def test_exit_126_and_127_could_not_run_and_are_not_judged(tmp_path: Path, code: int) -> None:
    """A shell's "not executable" and "not found" are not a failing gate."""
    result = run_gate(Gate(VerifyCommand("gate", tuple(_exits(code)))), tmp_path)
    assert (result.verdict, result.exit) == (NOT_JUDGED, code)
    assert result.cause == f"exit {code}: it could not run"


def test_a_gate_killed_by_a_signal_is_not_judged(tmp_path: Path) -> None:
    kill = f"import os; os.kill(os.getpid(), {int(signal.SIGKILL)})"
    result = run_gate(Gate(VerifyCommand("killed", (PY, "-c", kill))), tmp_path)
    assert (result.verdict, result.cause) == (NOT_JUDGED, "killed by signal 9")


def test_a_builtin_gate_that_could_not_run_is_not_judged(tmp_path: Path) -> None:
    """`devloop size` exits 2 with no devloop.toml: it could not run, it did not fail."""
    size = builtin_gates("origin/main")[2]
    result = run_gate(size, tmp_path)
    assert (result.verdict, result.exit) == (NOT_JUDGED, 2)


def test_the_builtin_gates_are_doctor_changelog_and_size_from_the_base() -> None:
    runs = [g.command.run[3:] for g in builtin_gates("main")]
    assert runs == [("doctor", "--check"), ("changelog", "check"), ("size", "--base", "main")]
    assert all(g.builtin for g in builtin_gates("main"))


def test_an_interruption_marks_the_rest_not_run_and_never_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _project(tmp_path, _toml(_gate("lint", _exits(0)), _gate("tests", _exits(0))))

    def interrupted(gate: Gate, where: Path) -> Result:
        if gate.command.name == "tests":
            raise KeyboardInterrupt
        return _own_only(gate, where)

    assert main(["--root", str(root)], interrupted) == 130
    out = capsys.readouterr().out
    assert "  NOT RUN  tests (interrupted)" in out
    assert "  NOT RUN  devloop size (interrupted)" in out
    assert "1 passed, 0 failed, 0 not judged, 0 skipped, 4 not run." in out


def _gone(pid: int) -> bool:
    """Return whether ``pid`` no longer runs: it does not exist, or is a zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip().startswith("Z") or not state.stdout.strip()


def _default_sigint() -> None:
    """In the child, before it runs: take SIGINT the default way, whatever the parent did."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def test_sigint_stops_the_running_gate_and_its_child_and_the_rest_are_not_run(
    tmp_path: Path,
) -> None:
    """A real `devloop verify`, interrupted: exit 130, nothing left running, rest NOT RUN.

    The gate's child shares verify's output pipe, so reading it to the end waits until
    every process that holds it has exited: a child left running would hold it open.
    """
    ready, pids = tmp_path / "ready", tmp_path / "pids"
    script = (
        "import os, subprocess, sys, time\n"
        f"child = subprocess.Popen([{PY!r}, '-c', 'import time; time.sleep(600)'])\n"
        f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        f"open({str(ready)!r}, 'w').close()\n"
        "time.sleep(600)\n"
    )
    script_file = tmp_path / "gate.py"
    script_file.write_text(script, encoding="utf-8")
    root = _project(
        tmp_path, _toml(_gate("slow", [PY, str(script_file)]), _gate("after", _exits(0)))
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    verify = subprocess.Popen(
        [PY, "-m", "devloop.cli", "verify", "--root", str(root)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        preexec_fn=_default_sigint,  # a parent started with nohup or & ignores SIGINT
    )
    while not ready.exists():  # the gate is running and has started its child
        assert verify.poll() is None, verify.communicate()[0]
        time.sleep(0.05)
    gate, child = (int(n) for n in pids.read_text(encoding="utf-8").split())
    sent = time.monotonic()
    verify.send_signal(signal.SIGINT)
    out, _ = verify.communicate(timeout=120)  # to end of output: every holder has exited
    assert verify.returncode == 130, out
    assert time.monotonic() - sent < 10, "the gate was not stopped at once, but waited out"
    assert "  NOT RUN  slow (interrupted)" in out
    assert "  NOT RUN  after (interrupted)" in out
    assert "  NOT RUN  devloop size (interrupted)" in out
    assert "0 passed, 0 failed, 0 not judged, 0 skipped, 5 not run." in out
    deadline = time.monotonic() + 30  # only for the system to reap the orphaned child
    while not (_gone(gate) and _gone(child)) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _gone(gate) and _gone(child)


def test_a_stop_that_lands_while_the_gate_starts_still_kills_its_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SIGTERM before the start has returned: the gate and its child are still killed.

    Under load the signal can land inside ``Popen``; a handler that raised there skipped
    the kill. The gate does not wait for its child, so only the group's kill stops it.
    """
    pids = tmp_path / "pids"
    script = (
        "import os, subprocess, time\n"
        f"child = subprocess.Popen([{PY!r}, '-c', 'import time; time.sleep(300)'])\n"
        f"open({str(pids)!r} + '.new', 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        f"os.rename({str(pids)!r} + '.new', {str(pids)!r})\n"
        "time.sleep(1)\n"
    )
    real = verify_module._start

    def starting(command: VerifyCommand, root: Path) -> subprocess.Popen[bytes]:
        child = real(command, root)
        while not pids.exists():
            time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)  # lands before the start has returned
        return child

    monkeypatch.setattr(verify_module, "_start", starting)
    gates = [Gate(VerifyCommand("slow", (PY, "-c", script))), Gate(VerifyCommand("after", (PY,)))]
    results, stopped = run_all(gates, tmp_path, quick=False)
    assert stopped and [(r.name, r.verdict) for r in results] == [
        ("slow", "NOT RUN"),
        ("after", "NOT RUN"),
    ]
    gate, child = (int(n) for n in pids.read_text(encoding="utf-8").split())
    deadline = time.monotonic() + 30  # only for the system to reap the orphaned child
    while not (_gone(gate) and _gone(child)) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _gone(gate) and _gone(child)


def test_a_gate_that_ends_just_after_a_stop_is_not_judged(tmp_path: Path) -> None:
    """run_gate raises the stop noted while its gate was ending, never a PASS."""
    stop = "import os, signal; os.kill(os.getppid(), signal.SIGTERM)"
    gate = Gate(VerifyCommand("gate", (PY, "-c", stop)))
    with _noting(), pytest.raises(KeyboardInterrupt):
        run_gate(gate, tmp_path)


def test_a_stop_during_the_flush_starts_no_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that lands while this command's output is flushed starts nothing."""
    started: list[str] = []
    monkeypatch.setattr(verify_module, "_start", lambda command, root: started.append("x"))
    monkeypatch.setattr(sys.stdout, "flush", lambda: os.kill(os.getpid(), signal.SIGTERM))
    gate = Gate(VerifyCommand("gate", (PY, "-c", "pass")))
    with _noting(), pytest.raises(KeyboardInterrupt):
        run_gate(gate, tmp_path)
    assert started == []


def test_a_stop_after_a_gate_s_wait_runs_no_more_gates(tmp_path: Path) -> None:
    """A stop noted after a gate's wait ended, before run_all goes on: the run stops there."""
    ran: list[str] = []

    def then_stop(gate: Gate, root: Path) -> Result:
        ran.append(gate.command.name)
        result = run_gate(gate, root)
        os.kill(os.getpid(), signal.SIGTERM)
        return result

    gates = [Gate(VerifyCommand(name, tuple(_exits(0)))) for name in ("first", "second")]
    results, stopped = run_all(gates, tmp_path, quick=False, runner=then_stop)
    assert stopped and ran == ["first"]
    assert [(r.name, r.verdict) for r in results] == [("first", "NOT RUN"), ("second", "NOT RUN")]


def test_a_caller_s_own_ctrl_c_function_gets_the_gate_s_stop_back_once(tmp_path: Path) -> None:
    """A Ctrl-C function the caller set gets a gate's stop from devloop verify once."""
    stop = "import os, signal, time; os.kill(os.getppid(), signal.SIGINT); time.sleep(1)"
    gates = [Gate(VerifyCommand("gate", (PY, "-c", stop)))]
    calls: list[int] = []
    before = signal.signal(signal.SIGINT, lambda number, frame: calls.append(number))
    try:
        results, stopped = run_all(gates, tmp_path, quick=False)
    finally:
        signal.signal(signal.SIGINT, before)
    assert stopped and [r.verdict for r in results] == ["NOT RUN"]
    assert calls == [signal.SIGINT]


def test_a_caller_s_own_handler_gets_the_gate_s_stop_exactly_once(tmp_path: Path) -> None:
    """A caller's handler gets a gate's stop from devloop verify once, never twice."""
    stop = "import os, signal, time; os.kill(os.getppid(), signal.SIGTERM); time.sleep(1)"
    gates = [Gate(VerifyCommand("gate", (PY, "-c", stop)))]
    calls: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, frame: calls.append(number))
    try:
        results, stopped = run_all(gates, tmp_path, quick=False)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert stopped and [r.verdict for r in results] == ["NOT RUN"]
    assert calls == [signal.SIGTERM]


class _LeakyWait(subprocess.Popen[bytes]):
    """A gate whose timed wait is interrupted with Popen's internal lock left held."""

    started: list[int] = []
    _waitpid_lock: threading.Lock  # Popen's own, set in its __init__; typeshed omits it

    def wait(self, timeout: float | None = None) -> int:
        """Leave the lock held and raise, as an interruption inside ``Popen.wait`` can."""
        if timeout is not None:
            _LeakyWait.started.append(self.pid)
            self._waitpid_lock.acquire()
            raise KeyboardInterrupt
        return super().wait(timeout)


def test_an_interruption_that_leaves_popens_lock_held_never_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The killed gate is reaped without Popen's lock, so run_gate still returns."""
    monkeypatch.setattr(subprocess, "Popen", _LeakyWait)
    _LeakyWait.started.clear()
    gate = Gate(VerifyCommand("gate", (PY, "-c", "import time; time.sleep(600)")))
    raised: list[BaseException] = []

    def call() -> None:
        try:
            run_gate(gate, tmp_path)
        except BaseException as error:  # noqa: BLE001 - the interruption is what we expect
            raised.append(error)

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(timeout=120)  # a hang would last forever; this only bounds the test
    assert not worker.is_alive(), "run_gate hung reaping the gate"
    assert [type(e) for e in raised] == [KeyboardInterrupt]
    assert _gone(_LeakyWait.started[0])


def test_a_gate_reaped_already_is_left_as_it_is() -> None:
    """The interrupted wait may have reaped the gate before it could record its code."""
    child = subprocess.Popen([PY, "-c", "pass"])
    os.waitpid(child.pid, 0)  # reaped behind Popen's back: its returncode is still None
    _reap(child)
    assert child.returncode is None


def test_run_all_returns_each_result_in_order(tmp_path: Path) -> None:
    gates = [Gate(VerifyCommand("a", tuple(_exits(0)))), Gate(VerifyCommand("b", tuple(_exits(2))))]
    results, stopped = run_all(gates, tmp_path, quick=False)
    assert [(r.name, r.verdict, r.exit) for r in results] == [("a", PASS, 0), ("b", FAIL, 2)]
    assert not stopped


@pytest.mark.parametrize(
    ("commands", "message"),
    [
        ('"ruff"', "verify.commands must be a list of { name, run } tables"),
        ('[{ name = "a" }]', "verify.commands[0] must have name and run"),
        ('[{ name = "a", run = [] }]', "verify.commands[0].run must be a non-empty list"),
        ('[{ name = "a", run = "ruff check" }]', "verify.commands[0].run must be a non-empty"),
        ('[{ name = "a", run = ["x"], shell = true }]', "verify.commands[0] must have name"),
        ('[{ name = "a", run = ["x"], timeout = 0 }]', "verify.commands[0].timeout must be a"),
        (
            '[{ name = "a", run = ["x"] }, { name = "a", run = ["y"] }]',
            "verify.commands: the name 'a' is used more than once",
        ),
    ],
)
def test_bad_commands_are_refused(commands: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message.replace("[", r"\[").replace("{", r"\{")):
        parse_config(BASE + f"\n[verify]\ncommands = {commands}\n")


def test_a_bad_config_exits_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _project(tmp_path, BASE + "\n[verify]\ncommands = 1\n")
    assert main(["--root", str(root)], _own_only) == 2
    assert "devloop verify: verify.commands must be a list" in capsys.readouterr().err
