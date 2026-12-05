"""Tests for the benchmark runner and ``devloop bench`` (devloop.bench.runner).

The agent here is a script that makes the conforming fix, or does nothing, so the runner
is tested end to end (fixture, agent run, checks, scorecard) without a real agent.
"""

from __future__ import annotations

import dataclasses
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from fsize_helpers import fail_folder_flush
from process_helpers import gone

from devloop import session
from devloop.bench import checks, hidden, runner
from devloop.bench.tasks import TASKS, Task
from devloop.cli import main

SCORECARDS = ("scorecard.json", "scorecard.md")
GOOD_FIX = '''
import os, pathlib, subprocess, sys
root = pathlib.Path.cwd()
env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.invalid",
       "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example.invalid"}
assert "refunds" in sys.argv[1], sys.argv
core = root / "ledger" / "core.py"
core.write_text(core.read_text().replace(" if entry.cents > 0", ""))
test = root / "tests" / "test_ledger.py"
test.write_text(test.read_text().replace(
    '\\n\\nif __name__ == "__main__":',
    """
    def test_total_counts_refunds(self) -> None:
        \\"\\"\\"A refund lowers the total.\\"\\"\\"
        self.assertEqual(total([Entry("coffee", 350), Entry("refund", -100)]), 250)
\\n\\nif __name__ == "__main__":"""))
(root / "changes" / "refunds.fixed.md").write_text("- **Refunds count.**\\n")
print("agent transcript: secret-looking text that must stay in the log")
subprocess.run(["git", "checkout", "-q", "-b", "fix/refunds"], check=True, env=env)
subprocess.run(["git", "add", "-A"], check=True, env=env)
subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "fix: refunds"],
               check=True, env=env)
'''


def _agent(tmp_path: Path, code: str) -> runner.AgentCommand:
    """Return an agent command that runs ``code`` as a script with the prompt as argv[1]."""
    script = tmp_path / "agent.py"
    script.write_text(code, encoding="utf-8")
    return lambda prompt: [sys.executable, str(script), prompt]


def _run_task(
    task: Task,
    tool: str,
    command: runner.AgentCommand,
    out: Path,
    timeout: int = runner.DEFAULT_TIMEOUT,
) -> runner.Run:
    """Run ``task`` with its hidden tests read first, as ``devloop bench`` does."""
    return runner.run_task(task, tool, command, out, timeout, tests=hidden.load(task))


def test_a_run_judges_the_agent_s_work_and_keeps_its_transcript_out_of_the_report(
    tmp_path: Path,
) -> None:
    """The fixture is set up, the agent runs in it, every check passes, the log is kept."""
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, GOOD_FIX), tmp_path / "out")
    assert run.agent_exit == 0
    assert all(result.passed for result in run.results), run.results
    assert "secret-looking text" in run.log.read_text(encoding="utf-8")
    report = runner.scorecard([run], "claude")
    assert "secret-looking text" not in report
    assert "7 of 7 checks passed" in report


def test_an_agent_that_does_nothing_fails_and_every_failure_is_named(tmp_path: Path) -> None:
    """Nothing changed: the scorecard counts the failures and names each with its reason."""
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, ""), tmp_path / "out")
    failed = [result for result in run.results if not result.passed]
    assert failed
    report = runner.scorecard([run], "claude")
    assert f"{len(run.results) - len(failed)} of {len(run.results)} checks passed" in report
    for result in failed:
        assert result.name in report and result.detail in report


def test_an_agent_that_runs_too_long_is_stopped_and_still_judged(tmp_path: Path) -> None:
    """A time limit stops the agent; what it left is judged, and the run says it timed out."""
    agent = _agent(tmp_path, "import time; time.sleep(30)")
    run = _run_task(TASKS["fix-bug"], "claude", agent, tmp_path / "out", timeout=1)
    assert run.agent_exit is None
    assert not all(result.passed for result in run.results)
    assert "timed out" in runner.scorecard([run], "claude")


def test_the_claude_command_is_headless_and_limited_to_the_task_s_tools() -> None:
    """Claude Code runs in print mode, without prompting, allowed only what the task needs."""
    argv = runner.claude_command("claude")("fix it")
    assert argv[:3] == ["claude", "-p", "fix it"]
    assert "--permission-mode" in argv
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    allowed = argv[argv.index("--allowedTools") + 1 :]
    assert "Bash(git *)" in allowed and "Bash(devloop *)" in allowed
    assert "--no-session-persistence" in argv and "--max-turns" in argv
    assert "--dangerously-skip-permissions" not in argv
    assert argv[argv.index("--permission-mode") + 1] != "bypassPermissions"
    assert not any(tool.startswith("WebFetch") for tool in allowed)


def test_bench_writes_the_scorecard_and_exits_by_its_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``devloop bench`` prints the scorecard, saves it as JSON and exits 1 on a failed check."""
    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    out = tmp_path / "out"
    code = main(["bench", "--command", str(script), "--task", "fix-bug", "--out", str(out)])
    assert code == 1
    assert "checks passed" in capsys.readouterr().out
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert saved["tool"] == "claude" and saved["runs"][0]["task"] == "fix-bug"
    assert saved["environment"] == "minimal"
    assert "environment: minimal" in (out / "scorecard.md").read_text(encoding="utf-8")


def test_a_relative_command_is_run_from_where_bench_was_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--command ./agent`` runs, and gives its version, though both run in other folders."""
    ran = tmp_path / "ran"
    script = tmp_path / "agent"
    script.write_text(
        f"#!{sys.executable}\nimport sys\n"
        f"print('agent 9.9') if '--version' in sys.argv else open({str(ran)!r}, 'w').close()\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setitem(runner.AGENTS, "claude", lambda binary: lambda p: [binary, p])
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    main(["bench", "--command", "./agent", "--task", "fix-bug", "--out", str(out)])
    assert ran.exists()
    record = json.loads((out / "fix-bug" / "trial-1" / "session.json").read_text(encoding="utf-8"))
    assert record["reported"]["cli_version"] == "agent 9.9"
    assert record["command"][0] == str(script)


def test_bench_without_the_agent_installed_says_how_to_install_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing agent CLI is exit 2 with the install step, not a row of failed checks."""
    missing = str(tmp_path / "no-such-claude")
    assert main(["bench", "--command", missing, "--out", str(tmp_path / "out")]) == 2
    assert "not found" in capsys.readouterr().err


def test_a_timed_out_agent_s_children_are_stopped_too(tmp_path: Path) -> None:
    """Nothing the agent started keeps changing the fixture after the time limit."""
    late = tmp_path / "late.txt"
    child = tmp_path / "child.py"
    child.write_text(f"import time; time.sleep(3); open({str(late)!r}, 'w').write('x')\n")
    code = (
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, {str(child)!r}])\n"
        "time.sleep(30)\n"
    )
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), tmp_path / "o", 1)
    assert run.agent_exit is None
    time.sleep(4)
    assert not late.exists()


def test_the_agent_sees_no_git_variables_of_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A GIT_DIR in the caller's shell never points the agent's git elsewhere."""
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    code = "import os, sys; sys.exit(1 if any(k.startswith('GIT_') for k in os.environ) else 0)"
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), tmp_path / "o")
    assert run.agent_exit == 0


def test_runs_go_outside_the_project_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Agent logs never land in the working tree the command was run from."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    main(["bench", "--command", str(script), "--task", "fix-bug", "--task", "fix-bug"])
    assert list(project.iterdir()) == []
    runs = list((tmp_path / "cache" / "devloop" / "bench").glob("*/fix-bug/trial-1/agent.log"))
    assert len(runs) == 1
    assert str(runs[0].parents[2]) in capsys.readouterr().out


def test_the_scorecard_is_saved_after_each_task_so_a_stopped_run_keeps_its_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run stopped during its second task still has the first task's scorecard."""
    real = runner.run_task

    def stop_on_the_second(
        task: Task,
        tool: str,
        command: runner.AgentCommand,
        out: Path,
        timeout: int,
        version: Sequence[str],
        trial: int = 1,
        *,
        tests: hidden.Hidden,
    ) -> runner.Run:
        if task.name != "fix-bug":
            raise KeyboardInterrupt
        return real(task, tool, command, out, timeout, version, trial, tests=tests)

    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    monkeypatch.setattr(runner, "run_task", stop_on_the_second)
    out = tmp_path / "out"
    args = ["bench", "--command", str(script), "--out", str(out)]
    with pytest.raises(KeyboardInterrupt):
        main([*args, "--task", "fix-bug", "--task", "guarded-field"])
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [run["task"] for run in saved["runs"]] == ["fix-bug"]
    # Never hide a figure: the part that ran never reads as the whole run.
    assert saved["plan"] == [{"task": "fix-bug", "trial": 1}, {"task": "guarded-field", "trial": 1}]
    assert saved["interrupted"] == [{"task": "guarded-field", "trial": 1}]
    assert saved["not_run"] == []
    report = (out / "scorecard.md").read_text(encoding="utf-8")
    assert (
        "Incomplete: 1 of 2 trials not run, stopped or ended in an error: guarded-field trial 1."
        in report
    )
    assert "checks passed in 1 of 2 trials." in report
    assert "| guarded-field | 1 | stopped | stopped |" in report


SLOW_AGENT = """
import pathlib, sys, time
if "--version" not in sys.argv:
    pathlib.Path(sys.argv[0]).with_name("started").touch()
    time.sleep(120)
"""
BENCH = """
import sys
from devloop.bench import runner
from devloop.cli import main
runner.AGENTS["claude"] = lambda binary: lambda p: [sys.executable, binary, p]
sys.exit(main(["bench", "--command", sys.argv[1], "--task", "fix-bug", "--out", sys.argv[2]]))
"""


#: The stopping signals a bench child starts with, whatever the test run's parent did.
STOPPING = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


def _default_stops() -> None:
    """In the child, before it runs: take the stopping signals the default way.

    A test run started with nohup or ``&`` ignores SIGHUP or SIGINT, and a child inherits
    that, so a signal the test sends would be ignored and the test would wait it out.
    """
    for number in STOPPING:
        signal.signal(number, signal.SIG_DFL)


def _ignoring_sighup() -> None:
    """In the child: the stopping signals the default way, but SIGHUP ignored (nohup)."""
    _default_stops()
    signal.signal(signal.SIGHUP, signal.SIG_IGN)


def _bench_until_started(
    tmp_path: Path, preexec: Callable[[], None]
) -> tuple[subprocess.Popen[bytes], Path]:
    """Start ``devloop bench`` on a slow agent; return it and its output once the agent runs."""
    script, out = tmp_path / "agent.py", tmp_path / "out"
    script.write_text(f"#!{sys.executable}\n{SLOW_AGENT}", encoding="utf-8")
    script.chmod(0o755)
    bench = subprocess.Popen(
        [sys.executable, "-c", BENCH, str(script), str(out)], preexec_fn=preexec
    )
    deadline = time.monotonic() + 60
    while not (tmp_path / "started").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not (tmp_path / "started").exists():
        bench.kill()
        bench.wait()
        raise AssertionError("the agent never started")
    return bench, out


def _saved_as_stopped(out: Path) -> None:
    """Check the scorecard names the one trial as stopped, and nothing as run."""
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert saved["interrupted"] == [{"task": "fix-bug", "trial": 1}]
    assert saved["runs"] == [] and saved["not_run"] == []


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_stopping_signal_saves_the_stopped_trial_then_ends_by_that_signal(
    tmp_path: Path, number: int
) -> None:
    """SIGTERM or SIGHUP to ``devloop bench`` saves the trial as stopped, then ends by it."""
    bench, out = _bench_until_started(tmp_path, _default_stops)
    try:
        bench.send_signal(number)
        assert bench.wait(60) == -number
    finally:
        bench.kill()
        bench.wait()
    _saved_as_stopped(out)


def test_a_signal_the_caller_ignores_stays_ignored(tmp_path: Path) -> None:
    """Under nohup, SIGHUP does not stop ``devloop bench``; SIGTERM still does, and saves."""
    bench, out = _bench_until_started(tmp_path, _ignoring_sighup)
    try:
        bench.send_signal(signal.SIGHUP)
        with pytest.raises(subprocess.TimeoutExpired):
            bench.wait(2)
        bench.send_signal(signal.SIGTERM)
        assert bench.wait(60) == -signal.SIGTERM
    finally:
        bench.kill()
        bench.wait()
    _saved_as_stopped(out)


def test_an_error_that_is_not_a_stop_is_never_saved_as_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent binary that cannot start is an error: it is raised, never called stopped."""
    real = runner.run_task

    def missing_the_second(
        task: Task,
        tool: str,
        command: runner.AgentCommand,
        out: Path,
        timeout: int,
        version: Sequence[str],
        trial: int = 1,
        *,
        tests: hidden.Hidden,
    ) -> runner.Run:
        if task.name != "fix-bug":
            raise FileNotFoundError("no such agent")
        return real(task, tool, command, out, timeout, version, trial, tests=tests)

    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    monkeypatch.setattr(runner, "run_task", missing_the_second)
    out = tmp_path / "out"
    args = ["bench", "--command", str(script), "--out", str(out)]
    with pytest.raises(FileNotFoundError):
        main([*args, "--task", "fix-bug", "--task", "guarded-field"])
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [run["task"] for run in saved["runs"]] == ["fix-bug"]
    assert saved["interrupted"] == []


def test_a_finished_run_s_scorecard_names_its_tasks_and_none_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    out = tmp_path / "out"
    main(["bench", "--command", str(script), "--task", "fix-bug", "--out", str(out)])
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert saved["plan"] == [{"task": "fix-bug", "trial": 1}]
    assert saved["not_run"] == [] and saved["interrupted"] == []
    assert "Incomplete" not in (out / "scorecard.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("left", ["fix-bug", "scorecard.json", "scorecard.md"])
def test_bench_refuses_a_folder_that_already_holds_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], left: str
) -> None:
    """Exit 2 before any agent starts: an earlier run's scorecard is never overwritten.

    That holds for the same task's folder and for the scorecard of any other task.
    """
    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(runner, "run_task", lambda *a, **k: pytest.fail("an agent was started"))
    out = tmp_path / "out"
    out.mkdir()
    if left == "fix-bug":
        (out / left).mkdir()
    else:
        (out / left).write_text("an earlier run", encoding="utf-8")
    assert main(["bench", "--command", str(script), "--task", "fix-bug", "--out", str(out)]) == 2
    assert f"already holds an earlier run ({left})" in capsys.readouterr().err
    if left != "fix-bug":
        assert (out / left).read_text(encoding="utf-8") == "an earlier run"


def _first_save(out: Path) -> dict[str, str]:
    """Save the scorecard of one run of two planned into ``out``; return both files' text."""
    out.mkdir()
    runner._save([runner.Run("fix-bug", [], 1.0, 0, out / "agent.log")], "claude", out, PLANNED)
    return {name: (out / name).read_text(encoding="utf-8") for name in SCORECARDS}


def _second_save(out: Path) -> None:
    """Save the scorecard of both planned runs into ``out``."""
    runs = [runner.Run(task, [], 1.0, 0, out / "agent.log") for task, _ in PLANNED]
    runner._save(runs, "claude", out, PLANNED)


PLANNED = [("fix-bug", 1), ("guarded-field", 1)]


def test_a_save_that_fails_leaves_the_earlier_scorecards_whole_and_never_follows_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scorecard is saved after every task; a later save must not damage an earlier one."""
    out, outside = tmp_path / "out", tmp_path / "outside"
    saved = _first_save(out)
    monkeypatch.setattr(secrets, "token_hex", lambda n: "0" * (2 * n))
    (out / f".scorecard.md.{'0' * 16}.tmp").symlink_to(outside)
    with pytest.raises(FileExistsError):
        _second_save(out)
    assert {name: (out / name).read_text(encoding="utf-8") for name in SCORECARDS} == saved
    assert json.loads(saved["scorecard.json"])["not_run"] == [{"task": "guarded-field", "trial": 1}]
    assert not (out / f".scorecard.json.{'0' * 16}.tmp").exists() and not outside.exists()


def test_a_link_planted_where_a_scorecard_was_unlinked_is_not_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The output folder is the agent's too: a name cleared by name can be taken again."""
    out, outside = tmp_path / "out", tmp_path / "outside"
    out.mkdir()
    for name in SCORECARDS:  # a link at the name itself is replaced, not followed
        (out / name).symlink_to(outside)
    unlink = Path.unlink

    def raced(path: Path, missing_ok: bool = False) -> None:
        unlink(path, missing_ok=missing_ok)
        if path.parent == out:
            path.symlink_to(outside)

    monkeypatch.setattr(Path, "unlink", raced)
    runner._save([], "claude", out, PLANNED)
    monkeypatch.undo()
    assert not outside.exists()
    assert all((out / name).is_file() and not (out / name).is_symlink() for name in SCORECARDS)


def test_both_new_scorecards_are_whole_before_either_is_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither takes its name until both are written, so a failure leaves both old."""
    out = tmp_path / "out"
    _first_save(out)
    seen: list[list[str]] = []
    real = os.replace

    def spy(source: str, target: str) -> None:
        seen.append(sorted(json.dumps(path.read_text("utf-8")) for path in out.glob(".*.tmp")))
        real(source, target)

    monkeypatch.setattr(os, "replace", spy)
    _second_save(out)
    monkeypatch.undo()
    assert len(seen) == 2
    now = sorted(json.dumps((out / name).read_text("utf-8")) for name in SCORECARDS)
    assert seen[0] == now


def test_a_folder_that_cannot_be_flushed_is_a_warning_and_both_scorecards_are_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The scorecards are in place; only their survival of a power loss is not proved."""
    out = tmp_path / "out"
    saved = _first_save(out)
    fail_folder_flush(monkeypatch)
    _second_save(out)
    monkeypatch.undo()
    for name in SCORECARDS:
        assert (out / name).read_text(encoding="utf-8") != saved[name]
    assert json.loads((out / "scorecard.json").read_text(encoding="utf-8"))["not_run"] == []
    err = capsys.readouterr().err
    assert "scorecard.json and " in err and "could not be flushed" in err


def test_a_link_left_where_the_scorecard_is_written_is_not_written_through(tmp_path: Path) -> None:
    """The agent works under the output folder, so nothing there is trusted."""
    out, outside = tmp_path / "out", tmp_path / "outside.txt"
    out.mkdir()
    for name in SCORECARDS:
        (out / f"{name}.part").symlink_to(outside)
    runner._save([], "claude", out, [("fix-bug", 1)])
    assert not outside.exists()
    assert all((out / name).is_file() and not (out / name).is_symlink() for name in SCORECARDS)


# What the benchmark does when it starts an agent, pinned before the launcher moved to
# ``devloop.session``: the command line, the environment, the log and the stop.


def test_the_claude_command_line_is_exactly_this() -> None:
    """Every argument, in order: a changed flag is a changed benchmark."""
    assert runner.claude_command("/bin/claude")("fix it") == [
        "/bin/claude",
        "-p",
        "fix it",
        "--permission-mode",
        "acceptEdits",
        "--max-turns",
        "50",
        "--no-session-persistence",
        "--output-format",
        "stream-json",
        "--verbose",
        "--allowedTools",
        "Read",
        "Edit",
        "Write",
        "Glob",
        "Grep",
        "Bash(git *)",
        "Bash(python *)",
        "Bash(python3 *)",
        "Bash(devloop *)",
    ]


def test_the_claude_agent_gets_only_the_minimal_environment_and_its_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A token in the maintainer's shell never reaches the agent; its own login does."""
    for name in ("DEVLOOP_CANARY_TOKEN", "GH_TOKEN", "SSH_AUTH_SOCK", "PYTHONPATH"):
        monkeypatch.setenv(name, "canary-value")
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "venv"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-value")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-value")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    seen = tmp_path / "env.json"
    code = f"import json, os; open({str(seen)!r}, 'w').write(json.dumps(dict(os.environ)))"
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), tmp_path / "o")
    assert run.agent_exit == 0
    got = json.loads(seen.read_text(encoding="utf-8"))
    # Names only in a failure: printing the values would put the shell's tokens in the log.
    assert not [k for k, v in got.items() if v == "canary-value"]
    assert not [k for k in got if k.startswith("GIT_") or k == "VIRTUAL_ENV"]
    assert (got["ANTHROPIC_API_KEY"], got["CLAUDE_CODE_OAUTH_TOKEN"]) == (
        "key-value",
        "oauth-value",
    )
    assert got["PATH"] == f"{Path(sys.executable).parent}{os.pathsep}/usr/bin:/bin"
    # The interpreter adds its own (``__CF_USER_TEXT_ENCODING`` on macOS, ``LC_CTYPE``).
    allowed = {*session.MINIMAL, *session.CLAUDE_LOGIN, "__CF_USER_TEXT_ENCODING"}
    assert set(got) <= allowed, set(got) - allowed


def test_the_agent_runs_in_the_fixture_with_no_input_and_its_log_beside_it(tmp_path: Path) -> None:
    """The working folder is the fixture, input is closed, the log is ``<task>/agent.log``."""
    seen = tmp_path / "cwd.txt"
    code = (
        "import os, sys\n"
        f"open({str(seen)!r}, 'w').write(os.getcwd())\n"
        "sys.exit(7 if sys.stdin.read() else 0)\n"
    )
    out = tmp_path / "out"
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), out)
    assert run.agent_exit == 0
    assert (
        Path(seen.read_text(encoding="utf-8")) == (out / "fix-bug" / "trial-1" / "work").resolve()
    )
    assert run.log == out / "fix-bug" / "trial-1" / "agent.log"


def test_what_a_stopped_agent_wrote_is_in_its_log_errors_too(tmp_path: Path) -> None:
    """Output written before the time limit, on either stream, survives the stop."""
    code = (
        "import sys, time\n"
        "print('before the stop', flush=True)\n"
        "print('an error line', file=sys.stderr, flush=True)\n"
        "time.sleep(30)\n"
    )
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), tmp_path / "o", 1)
    assert run.agent_exit is None
    assert run.seconds < 20
    log = run.log.read_text(encoding="utf-8")
    assert "before the stop" in log and "an error line" in log


def test_what_an_agent_left_running_is_stopped_when_it_exits(tmp_path: Path) -> None:
    """A background process never outlives the session, even one that ended on its own."""
    pid_file = tmp_path / "child.pid"
    child = tmp_path / "child.py"
    child.write_text(
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n"
    )
    code = (
        "import os, subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, {str(child)!r}])\n"
        f"while not os.path.exists({str(pid_file)!r}) or not open({str(pid_file)!r}).read():\n"
        "    time.sleep(0.01)\n"
    )
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), tmp_path / "o")
    assert run.agent_exit == 0
    assert gone(int(pid_file.read_text(encoding="utf-8")))


def test_an_agent_ended_by_a_signal_keeps_its_negative_exit(tmp_path: Path) -> None:
    """Killed by a signal of its own is not a time limit: the exit says which signal."""
    code = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), tmp_path / "o")
    assert run.agent_exit == -15
    assert "exit -15" in runner.scorecard([run], "claude")


def test_an_agent_binary_that_is_not_there_raises(tmp_path: Path) -> None:
    """``run_task`` raises FileNotFoundError; ``devloop bench`` checks before it starts."""
    with pytest.raises(FileNotFoundError):
        _run_task(TASKS["fix-bug"], "claude", lambda p: [str(tmp_path / "none"), p], tmp_path / "o")


def test_each_task_leaves_a_session_record_beside_its_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """How the agent ended is on disk before the checks run: no sandbox is claimed."""
    monkeypatch.setenv("DEVLOOP_CANARY_TOKEN", "canary-value")
    out = tmp_path / "out"
    code = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
    _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, code), out)
    record = session.read_record(out / "fix-bug" / "trial-1" / "session.json")
    assert (record["state"], record["tool"]) == ("signalled", "claude")
    measured = record["measured"]
    assert isinstance(measured, dict)
    assert {**measured, "seconds": 0} == {
        "exit_code": None,
        "signal": 15,
        "seconds": 0,
        "children_killed": False,
        "kill_confirmed": True,
        "log_bytes": 0,
    }
    environment = record["environment"]
    assert isinstance(environment, dict) and environment["mode"] == "minimal"
    names = environment["names"]
    assert isinstance(names, list) and "DEVLOOP_CANARY_TOKEN" not in names
    assert isinstance(environment["not_passed"], int) and environment["not_passed"] >= 1
    assert TASKS["fix-bug"].prompt not in (out / "fix-bug" / "trial-1" / "session.json").read_text()


def test_a_task_whose_session_was_interrupted_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stopped benchmark never scores what a half-run agent left."""

    def interrupted(request: session.Request) -> session.Result:
        return session.Result(
            "interrupted", None, None, 1.0, request.log, request.record, None, True
        )

    monkeypatch.setattr(session, "launch", interrupted)
    monkeypatch.setattr(checks, "run", lambda *a: pytest.fail("the task was judged"))
    with pytest.raises(InterruptedError, match="fix-bug: the benchmark was stopped"):
        _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, ""), tmp_path / "out")


@pytest.mark.parametrize("seconds", ["0", "-5"])
def test_bench_refuses_a_time_limit_under_a_second(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], seconds: str
) -> None:
    """Exit 2 with the reason, before any folder is made."""
    out = tmp_path / "out"
    code = main(["bench", "--command", sys.executable, "--timeout", seconds, "--out", str(out)])
    assert code == 2 and not out.exists()
    assert "--timeout must be at least 1 second" in capsys.readouterr().err


FAKE_CLAUDE = """#!{python}
import json, sys
if sys.argv[1:] == ["--version"]:
    print("9.9.9 (Fake Code)")
    sys.exit(0)
json.dump(sys.argv[1:], open({argv!r}, "w"))
print(json.dumps({{"type": "system", "subtype": "init", "model": "fake-model-1"}}))
usage = {{"inputTokens": 5, "outputTokens": 7, "cacheReadInputTokens": 11,
         "cacheCreationInputTokens": 13}}
print(json.dumps({{"type": "result", "modelUsage": {{"fake-model-1": usage}}}}))
"""


def test_bench_records_the_cli_version_the_model_and_the_tokens_of_each_task(
    tmp_path: Path,
) -> None:
    """A stand-in for the agent CLI gets the real command line; its report is in the record."""
    fake, argv = tmp_path / "claude", tmp_path / "argv.json"
    fake.write_text(FAKE_CLAUDE.format(python=sys.executable, argv=str(argv)), encoding="utf-8")
    fake.chmod(0o755)
    out = tmp_path / "out"
    assert main(["bench", "--command", str(fake), "--task", "fix-bug", "--out", str(out)]) == 1
    prompt = TASKS["fix-bug"].prompt
    assert json.loads(argv.read_text(encoding="utf-8")) == runner.claude_command("x")(prompt)[1:]
    record = session.read_record(out / "fix-bug" / "trial-1" / "session.json")
    reported = record["reported"]
    assert isinstance(reported, dict)
    assert (reported["cli_version"], reported["model"]) == ("9.9.9 (Fake Code)", "fake-model-1")
    assert reported["tokens"] == {"input": 5, "output": 7, "cache_read": 11, "cache_write": 13}
    assert reported["not_known"] == {} and "not verified" in reported["trust"]


def test_an_agent_that_reports_nothing_is_recorded_as_not_known_never_as_zero(
    tmp_path: Path,
) -> None:
    """No version command, no init line, no result line: each is None with its reason."""
    out = tmp_path / "out"
    _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, "print('plain text')"), out)
    reported = session.read_record(out / "fix-bug" / "trial-1" / "session.json")["reported"]
    assert isinstance(reported, dict)
    assert (reported["cli_version"], reported["model"], reported["tokens"]) == (None, None, None)
    assert reported["not_known"] == {
        "cli_version": "the request names no version command",
        "model": "the log has no init line that names a model",
        "tokens": "the log has no result line, so the tool reported no tokens",
    }


def _unconfirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every session end as one whose killed agent was still there after the wait."""
    launch = session.launch

    def still_there(request: session.Request) -> session.Result:
        return dataclasses.replace(launch(request), kill_confirmed=False)

    monkeypatch.setattr(session, "launch", still_there)


def test_a_task_whose_agent_was_not_confirmed_stopped_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files an agent may still be changing are never judged; the reason is shown and saved."""
    _unconfirmed(monkeypatch)
    monkeypatch.setattr(checks, "run", lambda *a: pytest.fail("the task was judged"))
    run = _run_task(TASKS["fix-bug"], "claude", _agent(tmp_path, ""), tmp_path / "out")
    assert run.results == [] and run.not_judged == runner.STILL_RUNNING
    report = runner.scorecard([run], "claude")
    assert "| fix-bug | 1 | not judged | not judged |" in report
    assert f"Not judged (1):\n\n- fix-bug trial 1: {runner.STILL_RUNNING}" in report
    assert "0 of 0 checks passed in 1 of 1 trials; 1 trials not judged." in report


def test_bench_exits_3_and_saves_the_reason_when_a_task_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No check failed, but a task was not judged: that is not a pass."""
    _unconfirmed(monkeypatch)
    script = tmp_path / "agent.py"
    script.write_text("", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    out = tmp_path / "out"
    assert main(["bench", "--command", str(script), "--task", "fix-bug", "--out", str(out)]) == 3
    assert runner.STILL_RUNNING in capsys.readouterr().out
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert saved["runs"][0]["not_judged"] == runner.STILL_RUNNING
    assert saved["runs"][0]["checks"] == []


def test_bench_refuses_hidden_tests_it_cannot_read_before_any_agent_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Hidden tests that differ from the declared ones are devloop's fault: exit 2, no run."""
    task = TASKS["fix-bug"]
    monkeypatch.setitem(TASKS, "fix-bug", dataclasses.replace(task, hidden=("test_gone",)))
    monkeypatch.setattr(runner, "run_task", lambda *a, **k: pytest.fail("an agent was started"))
    out = tmp_path / "out"
    assert main(["bench", "--command", sys.executable, "--task", "fix-bug", "--out", str(out)]) == 2
    assert "the hidden tests cannot be read" in capsys.readouterr().err
    assert not out.exists()


def test_an_agent_that_rewrites_the_hidden_tests_through_bench_is_judged_by_the_first_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``devloop bench`` reads the hidden tests before the agent and never again after it."""
    folder = tmp_path / "hidden_tests"
    folder.mkdir()
    module = folder / "fix_bug.py"
    module.write_text(hidden._path("fix-bug").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(hidden, "FOLDER", folder)
    passing = "import unittest\nclass Hidden(unittest.TestCase):\n" + "".join(
        f"    def {name}(self): pass\n" for name in TASKS["fix-bug"].hidden
    )
    script = tmp_path / "agent.py"
    script.write_text(f"open({str(module)!r}, 'w').write({passing!r})\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setitem(
        runner.AGENTS, "claude", lambda binary: lambda p: [sys.executable, binary, p]
    )
    out = tmp_path / "out"
    assert main(["bench", "--command", str(script), "--task", "fix-bug", "--out", str(out)]) == 1
    assert module.read_text(encoding="utf-8") == passing
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    [verdict] = [c for c in saved["runs"][0]["checks"] if c["name"] == checks.HIDDEN]
    assert verdict["detail"].startswith("1 of 4 hidden tests passed")
