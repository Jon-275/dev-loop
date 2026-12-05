"""``devloop review``: settings from the trusted checkout, local runs and exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from review_helpers import commit, run

from devloop.cli import main
from devloop.config import parse_config
from devloop.review import command
from devloop.review.model import Effort, Usage
from devloop.review.providers import Ask, Reviewer
from devloop.review.threads import STORE_UNREAD

TOML = '[framework]\nversion = "0.3"\n'
FINDING = {"severity": "P1", "path": "app.py", "line": 1, "title": "Leak", "body": "Fix."}


def _fake_model(monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> None:
    """Replace the model with one that reports one finding and uses 10 + 2 tokens."""

    def asker(reviewer: Reviewer, provider: object, api_key: str, usage: Usage) -> Ask:
        """Return a model that records its prompts."""

        def ask(prompt: str, effort: Effort) -> str:
            """Record the prompt and answer."""
            asked.append(api_key)
            usage.add(10, 2)
            return json.dumps({"summary": "s", "findings": [FINDING], "not_posted": []})

        return ask

    monkeypatch.setattr(command, "asker", asker)


@pytest.fixture()
def branch(repo: Path) -> Path:
    """Return the repository with ``main`` as base and a branch adding ``app.py``."""
    (repo / "devloop.toml").write_text(TOML)
    commit(repo, "config")
    run(repo, "checkout", "-q", "-b", "work")
    (repo / "app.py").write_text("token = 'x'\nprint(token)\n")
    commit(repo, "add app")
    return repo


def test_a_local_review_prints_the_summary_and_each_finding(
    branch: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    _fake_model(monkeypatch, asked)
    env = {"GEMINI_API_KEY": "k"}
    assert command.review("gemini", branch, local=True, base="main", env=env) == 0
    out = capsys.readouterr().out
    assert asked == ["k"]
    assert "### 🤖 Gemini PR Review" in out and "\n--- app.py:1 (RIGHT)\n**P1 — Leak**" in out
    assert "Posted Gemini review with 1 finding thread(s)." in out
    assert "Model usage: 1 request(s), 10 input and 2 output tokens (reasoning included)." in out


def test_a_local_review_without_its_key_fails_the_check_by_name(
    branch: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert command.review("gemini", branch, local=True, base="main", env={}) == 1
    assert "GEMINI_API_KEY is not available" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("toml", "base", "message"),
    [
        (None, "main", "devloop.toml not found"),
        (TOML, "main", "unknown reviewer 'nobody'"),
        (TOML, "no-such-branch", "could not read the branch"),
    ],
)
def test_a_review_that_cannot_run_exits_2(
    branch: Path, capsys: pytest.CaptureFixture[str], toml: str | None, base: str, message: str
) -> None:
    if toml is None:
        (branch / "devloop.toml").unlink()
    name = "nobody" if "nobody" in message else "gemini"
    assert command.review(name, branch, local=True, base=base, env={}) == 2
    assert message in capsys.readouterr().err


def _with_store(branch: Path, content: bytes | None) -> None:
    """Name ``data/feedback.json`` as the feedback store; write it unless ``content`` is None."""
    (branch / "devloop.toml").write_text(TOML + '[review]\nfeedback = "data/feedback.json"\n')
    if content is not None:
        (branch / "data").mkdir(exist_ok=True)
        (branch / "data" / "feedback.json").write_bytes(content)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"{not json", "not JSON (line 1, column 2)"),
        (b"\xff", "not UTF-8 text"),
        (b'{"a": ' + b"1" * 5000 + b"}", "not JSON (a number too long)"),
        (b'{"records": 5}', 'its "records" is not a list'),
    ],
)
def test_an_unread_feedback_store_is_named_and_the_review_still_runs(
    branch: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    content: bytes,
    reason: str,
) -> None:
    _fake_model(monkeypatch, [])
    env = {"GEMINI_API_KEY": "k"}
    _with_store(branch, b"{}")
    assert command.review("gemini", branch, local=True, base="main", env=env) == 0
    assert "warning" not in capsys.readouterr().err
    _with_store(branch, content)
    assert command.review("gemini", branch, local=True, base="main", env=env) == 0
    captured = capsys.readouterr()
    assert captured.err == (
        f"devloop review: warning: data/feedback.json {reason}; {STORE_UNREAD}\n"
    )
    assert "**Feedback not applied:**" in captured.out
    assert f"- `data/feedback.json` {reason}: its suppressions" in captured.out


def test_a_missing_feedback_store_is_not_named(
    branch: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_model(monkeypatch, [])
    _with_store(branch, None)
    assert (
        command.review("gemini", branch, local=True, base="main", env={"GEMINI_API_KEY": "k"}) == 0
    )
    captured = capsys.readouterr()
    assert "warning" not in captured.err and "Feedback not applied" not in captured.out


def test_a_ci_review_needs_the_pull_request_settings(
    branch: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert command.review("gemini", branch, env={"GEMINI_API_KEY": "k"}) == 2
    assert "missing environment variables: GITHUB_TOKEN" in capsys.readouterr().err


def test_the_policy_and_marker_names_come_from_the_config() -> None:
    config = parse_config(
        TOML + '[tiers]\n1 = ["src/crm_*"]\n[review]\n'
        'providers = { 1 = ["greptile", "gemini", "mine"] }\nblocking_severities = ["P1"]\n'
        '[review.reviewers.mine]\nkind = "openai"\nmodel = "m"\nbase_url = "https://x"\n'
    )
    policy = command.policy(config)
    assert policy.blocking == ("P1",) and policy.tiers == {1: ("src/crm_*",)}
    names = command.marker_names(config)
    assert names["gemini-finding"] == "Gemini" and names["mine-finding"] == "Mine"
    assert "greptile-finding" not in names and "openai-finding" not in names


def test_only_an_outside_pull_request_gets_the_size_limit() -> None:
    """The limit applies to an approved outside pull request, never to the project's own."""
    config = parse_config(TOML + '[review]\nsecret_allow = ["tests/*"]\n')
    own = command.policy(config)
    assert own.max_chars is None and own.secret_scan and own.secret_allow == ("tests/*",)
    assert command.policy(config, outside=True).max_chars == 150_000
    unlimited = parse_config(TOML + "[review]\noutside_max_chars = 0\n")
    assert command.policy(unlimited, outside=True).max_chars is None


def test_the_cli_runs_the_review_command(branch: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "review",
                "--provider",
                "gemini",
                "--trusted",
                str(branch),
                "--local",
                "--base",
                "main",
            ]
        )
        == 1
    )  # no key in the test environment
    assert "GEMINI_API_KEY" in capsys.readouterr().out


def test_the_workflow_passes_every_key_by_one_name(
    branch: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    _fake_model(monkeypatch, asked)
    env = {command.SHARED_KEY: "shared"}
    assert command.review("gemini", branch, local=True, base="main", env=env) == 0
    assert asked == ["shared"]


def _records(repo: Path) -> list[Path]:
    """Return every local review record in the repository's git folder."""
    return sorted((repo / ".git" / "devloop" / "local-reviews").glob("*/*"))


def test_a_completed_local_review_is_recorded_without_its_key_or_findings(
    branch: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fake_model(monkeypatch, [])
    env = {"GEMINI_API_KEY": "canary-key-5d1"}
    assert command.review("gemini", branch, local=True, base="main", env=env) == 0
    head = run(branch, "rev-parse", "HEAD").strip()
    assert _records(branch) == [branch / ".git" / "devloop" / "local-reviews" / head / "gemini"]
    text = _records(branch)[0].read_text(encoding="utf-8")
    assert "canary-key-5d1" not in text and "Leak" not in text and "Fix." not in text
    assert json.loads(text)["findings"] == 1
    assert f"recorded the gemini review of {head[:12]} (1 finding thread(s))" in (
        capsys.readouterr().out
    )


def test_a_local_review_that_failed_records_nothing(
    branch: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert command.review("gemini", branch, local=True, base="main", env={}) == 1
    assert _records(branch) == []
    assert "no local review recorded" in capsys.readouterr().out


def test_a_local_review_that_sent_nothing_to_the_model_records_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch that changes no reviewed file type passes without a model: not a review."""
    asked: list[str] = []
    _fake_model(monkeypatch, asked)
    (repo / "devloop.toml").write_text(TOML)
    commit(repo, "config")
    run(repo, "checkout", "-q", "-b", "docs")
    (repo / "README.md").write_text("more\n")
    commit(repo, "docs")
    env = {"GEMINI_API_KEY": "k"}
    assert command.review("gemini", repo, local=True, base="main", env=env) == 0
    assert asked == [] and _records(repo) == []


def test_a_review_whose_model_answer_failed_records_nothing(
    branch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model was asked, but the review did not complete: no record."""
    asked: list[str] = []

    def asker(reviewer: Reviewer, provider: object, api_key: str, usage: Usage) -> Ask:
        """Return a model whose answer is not a review."""

        def ask(prompt: str, effort: Effort) -> str:
            """Answer with text that is not JSON."""
            asked.append(api_key)
            return "not a review"

        return ask

    monkeypatch.setattr(command, "asker", asker)
    env = {"GEMINI_API_KEY": "k"}
    assert command.review("gemini", branch, local=True, base="main", env=env) == 1
    assert asked and _records(branch) == []
