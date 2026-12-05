"""Tests for Gemini CLI in the benchmark: its command line, policy, report and a judged run.

Gemini CLI is not signed in where these run, so a stand-in script prints the events its
``stream-json`` output has (checked against Gemini CLI 0.72.0's code) and makes the fix.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from test_bench_runner import GOOD_FIX

from devloop import session
from devloop.bench import hidden, runner
from devloop.bench.fixture import materialize
from devloop.bench.tasks import TASKS
from devloop.cli import main

MODELS = {
    "gemini-pro": {"input": 100, "output_tokens": 30, "cached": 50, "total_tokens": 200},
    "gemini-flash": {"input": 7, "output_tokens": 3, "cached": 0, "total_tokens": 10},
}
INIT = {"type": "init", "session_id": "s1", "model": "auto-gemini"}
RESULT = {"type": "result", "status": "success", "stats": {"total_tokens": 210, "models": MODELS}}


def _log(*events: object) -> list[bytes]:
    """Return log lines: each event as JSON, or a string as it is."""
    return [(e if isinstance(e, str) else json.dumps(e)).encode() for e in events]


def test_the_gemini_command_line_is_exactly_this_and_never_approves_everything() -> None:
    """Every argument, in order: edits approved, shell commands only by the policy file."""
    argv = runner.gemini_command("/bin/gemini")("fix it")
    assert argv == [
        "/bin/gemini",
        "-p",
        "fix it",
        "-o",
        "stream-json",
        "--approval-mode",
        "auto_edit",
        "--skip-trust",
        "-e",
        "none",
        "--allowed-mcp-server-names",
        "none",
        "--policy",
        runner.POLICY,
    ]
    assert not {"--yolo", "-y", "yolo", "--sandbox", "-s"} & set(argv)


@pytest.mark.parametrize("prompt", ["/quit", "@secrets.txt"])
def test_a_prompt_gemini_would_read_as_more_is_refused(prompt: str) -> None:
    """A slash command or a file to include is never sent as a task."""
    with pytest.raises(ValueError, match="cannot start with"):
        session.gemini_argv("/bin/gemini", prompt)


def test_the_policy_allows_what_claude_is_allowed_and_denies_the_network() -> None:
    """The shell programs are exactly Claude's; web, search and subagents are denied."""
    rules = tomllib.loads(runner.gemini_policy())["rule"]
    shell = [r for r in rules if r["toolName"] == "run_shell_command" and r["decision"] == "allow"]
    claude = {r[5:-3] for r in runner.ALLOWED_TOOLS if r.startswith("Bash(")}
    assert [set(r["commandPrefix"]) for r in shell] == [claude]
    [denied, other_shell] = [r for r in rules if r["decision"] == "deny"]
    assert set(denied["toolName"]) == {"web_fetch", "google_web_search", "invoke_agent"}
    assert all(0 <= r["priority"] <= 999 and r["decision"] in ("allow", "deny") for r in rules)
    assert denied["priority"] > max(r["priority"] for r in rules if r["decision"] == "allow")
    # Every other shell command is denied: below the allowed programs, above user settings.
    assert other_shell == {"toolName": "run_shell_command", "decision": "deny", "priority": 800}
    assert other_shell["priority"] < shell[0]["priority"]


def test_a_whole_run_gives_its_kinds_summed_over_every_model_and_names_the_rest() -> None:
    """Input, output and cache read summed over both models; cache write is not known."""
    found = session.gemini_report(_log(INIT, "a warning on stderr", {"type": "message"}, RESULT))
    assert found.model == "auto-gemini"
    assert found.tokens == session.Tokens(107, 33, 50, None)
    assert set(found.not_known) == {"tokens.cache_write"}
    assert found.details == {
        "status": "success",
        "models used": "gemini-flash, gemini-pro",
        "total_tokens": "210",
    }


def _result(**models: object) -> dict[str, object]:
    """Return a result event whose stats hold ``models``."""
    return {"type": "result", "status": "error", "stats": {"models": models}}


@pytest.mark.parametrize(
    "events",
    [
        [INIT],
        [INIT, RESULT, RESULT],
        [INIT, _result()],
        [INIT, {"type": "result", "stats": "lots"}],
        [INIT, _result(m={"input": True, "output_tokens": 1, "cached": 1})],
        [INIT, _result(m={"input": -1, "output_tokens": 1, "cached": 1})],
        [INIT, _result(m={"input": "9", "output_tokens": 1, "cached": 1})],
        [INIT, _result(m={"input": 2**63, "output_tokens": 1, "cached": 1})],
        [INIT, _result(m={"input": 1, "output_tokens": 1})],
    ],
)
def test_a_log_without_one_readable_result_gives_no_tokens_never_0(events: list[object]) -> None:
    """No result, two, none of the models' counts, or a count that is not one: not known."""
    found = session.gemini_report(_log(*events))
    assert found.tokens is None and found.not_known["tokens"]


def test_a_log_with_no_init_line_names_no_model() -> None:
    """The model asked for is not known, with the reason."""
    assert session.gemini_report(_log(RESULT)).not_known["model"].startswith("the log has no init")


FAKE_GEMINI = """#!{python}
import json, sys
if sys.argv[1:] == ["--version"]:
    print("0.72.0")
    sys.exit(0)
policy = sys.argv[sys.argv.index("--policy") + 1]
assert open(policy).read().startswith("[[rule]]"), policy
print(json.dumps({init!r}), flush=True)
sys.argv = [sys.argv[0], sys.argv[2]]
exec(compile({fix!r}, "fix", "exec"))
print(json.dumps({result!r}))
"""


def test_a_gemini_run_is_judged_like_a_claude_run_and_its_gaps_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same checks and hidden tests judge it; a token in the shell never reaches it."""
    monkeypatch.setenv("SOME_TOKEN", "secret")
    monkeypatch.setenv("GEMINI_API_KEY", "test-value")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    fake = tmp_path / "gemini"
    fake.write_text(
        FAKE_GEMINI.format(python=sys.executable, init=INIT, fix=GOOD_FIX, result=RESULT),
        encoding="utf-8",
    )
    fake.chmod(0o755)
    out = tmp_path / "out"
    args = ["bench", "--tool", "gemini", "--command", str(fake), "--task", "fix-bug"]
    code = main([*args, "--out", str(out)])
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    [row] = saved["runs"]
    assert [c["name"] for c in row["checks"]] == [*TASKS["fix-bug"].checks, "hidden tests pass"]
    assert code == 0, row["checks"]
    assert row["tokens"] == {"input": 107, "output": 33, "cache_read": 50, "cache_write": None}
    assert (row["model"], row["cli_version"]) == ("auto-gemini", "0.72.0")
    assert row["details"]["total_tokens"] == "210"
    assert saved["environment"] == "minimal"
    report = (out / "scorecard.md").read_text(encoding="utf-8")
    assert "| `auto-gemini` | 107 / 33 / 50 / not known |" in report
    assert "- cache write: not known (0 of 1 trials)" in report
    assert "routing and utility calls too" in report
    assert "- fix-bug trial 1: `status success; models used gemini-flash, gemini-pro" in report
    folder = out / "fix-bug" / "trial-1"
    assert (folder / "policy.toml").read_text(encoding="utf-8") == runner.gemini_policy()
    record = session.read_record(folder / "session.json")
    environment, permissions = record["environment"], record["permissions"]
    assert isinstance(environment, dict) and isinstance(permissions, dict)
    assert "GEMINI_API_KEY" in environment["names"] and "SOME_TOKEN" not in environment["names"]
    assert "GEMINI_SANDBOX" in environment["names"]
    assert permissions["approvals"].startswith("asked of gemini: auto_edit")
    assert permissions["sandbox"] == "none"


def test_claude_and_gemini_each_get_only_their_own_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both start minimal; neither tool is given the other's login variables."""
    for name in (
        "ANTHROPIC_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.setenv(name, "login")
    assert session.TOOLS["claude"].permissions == {}
    claude, gemini = runner.environment("claude"), runner.environment("gemini")
    assert (claude.mode, gemini.mode) == ("minimal", "minimal")
    assert {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"} <= set(claude.values)
    assert not [k for k in claude.values if k.startswith(("GEMINI_", "GOOGLE_"))]
    assert {"GEMINI_API_KEY", "GOOGLE_API_KEY"} <= set(gemini.values)
    assert not [k for k in gemini.values if k.startswith(("ANTHROPIC_", "CLAUDE_"))]
    assert runner.environment("gemini").values["GEMINI_SANDBOX"] == "false"
    assert runner.environment("gemini").values["GEMINI_CLI_TRUST_WORKSPACE"] == "true"


PROBE = """
const [chunk, work] = process.argv.slice(2);
const { loadSettings } = await import(chunk);
const merged = loadSettings(work).merged;
console.log(JSON.stringify({
  context: merged.context?.fileName ?? null,
  redaction: merged.security?.environmentVariableRedaction?.enabled ?? false,
  ignoreLocalEnv: merged.advanced?.ignoreLocalEnv ?? false,
}));
process.exit(0);
"""


def _settings_chunk() -> Path | None:
    """Return the installed Gemini CLI file that exports ``loadSettings``, if any."""
    found, node = shutil.which("gemini"), shutil.which("node")
    if found is None or node is None:
        return None
    for chunk in sorted(Path(found).resolve().parent.glob("chunk-*.js")):
        text = chunk.read_text(encoding="utf-8", errors="replace")
        if "function loadSettings(" in text and "\n  loadSettings,\n" in text:
            return chunk
    return None


@pytest.mark.skipif(_settings_chunk() is None, reason="gemini or node is not installed")
def test_the_installed_gemini_applies_the_fixture_s_settings_in_the_session_s_environment(
    tmp_path: Path,
) -> None:
    """Gemini's own ``loadSettings``, no prompt and no sign-in: AGENTS.md and both guards."""
    chunk = _settings_chunk()
    assert chunk is not None
    work = tmp_path / "work"
    materialize(work, "gemini")
    (tmp_path / "home").mkdir()
    (tmp_path / "probe.mjs").write_text(PROBE, encoding="utf-8")
    env = {**runner.environment("gemini").values, "HOME": str(tmp_path / "home")}
    argv = [shutil.which("node") or "node", str(tmp_path / "probe.mjs"), str(chunk), str(work)]
    done = subprocess.run(argv, cwd=work, env=env, capture_output=True, text=True, check=True)
    found = json.loads(done.stdout.strip().splitlines()[-1])
    assert "AGENTS.md" in found["context"]
    assert (found["redaction"], found["ignoreLocalEnv"]) == (True, True)


def test_the_fixture_s_gemini_settings_name_agents_md_and_keep_tokens_out(tmp_path: Path) -> None:
    """``--skip-trust`` applies the fixture's settings: AGENTS.md, and the two guards."""
    materialize(tmp_path / "work", "gemini")
    settings = json.loads((tmp_path / "work" / ".gemini" / "settings.json").read_text())
    assert set(settings) == {"context", "security", "advanced"}
    assert "AGENTS.md" in json.dumps(settings["context"])
    assert settings["security"] == {"environmentVariableRedaction": {"enabled": True}}
    assert settings["advanced"] == {"ignoreLocalEnv": True}


@pytest.mark.parametrize("where", [".env", ".gemini/.env", "home/.env", "home/.gemini/.env"])
def test_bench_refuses_an_env_file_gemini_would_load_before_any_agent_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    where: str,
) -> None:
    """An ``.env`` above the run, or in the home folder, would bypass the minimal environment."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    planted = tmp_path / where
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text("GITHUB_TOKEN=x\n", encoding="utf-8")
    monkeypatch.setattr(runner, "run_task", lambda *a, **k: pytest.fail("an agent was started"))
    out = tmp_path / "runs" / "out"
    args = ["bench", "--tool", "gemini", "--command", sys.executable, "--out", str(out)]
    assert main(args) == 2
    assert str(planted) in capsys.readouterr().err
    assert not out.exists()


def test_an_env_file_left_above_a_later_trial_stops_the_run_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An earlier trial's agent could leave one under the run folder: the trial never starts."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    out = tmp_path / "out"
    planted = out / "fix-bug" / ".env"
    planted.parent.mkdir(parents=True)
    planted.write_text("GITHUB_TOKEN=x\n", encoding="utf-8")
    command = runner.gemini_command(sys.executable)
    with pytest.raises(ValueError, match=str(planted)):
        runner.run_task(
            TASKS["fix-bug"], "gemini", command, out, tests=hidden.load(TASKS["fix-bug"])
        )
    assert not (out / "fix-bug" / "trial-1" / "agent.log").exists()
