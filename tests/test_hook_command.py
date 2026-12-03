"""Tests for the ``devloop hook pre-tool`` command: exit 0 or 2, never anything else."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_hook import TOML, _bash, project


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Return a project with permissions (:func:`test_hook.project`)."""
    return project(tmp_path)


def _run(stdin: bytes, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    """Run ``devloop hook pre-tool`` as Claude Code would."""
    return subprocess.run(
        [sys.executable, "-m", "devloop.cli", "hook", "pre-tool"],
        input=stdin,
        env={**os.environ, **env},
        capture_output=True,
        check=False,
        timeout=60,
    )


def test_an_allowed_call_exits_0_and_prints_no_decision(root: Path) -> None:
    done = _run(json.dumps(_bash("git status", root)).encode(), {"CLAUDE_PROJECT_DIR": str(root)})
    assert (done.returncode, done.stdout) == (0, b""), done.stderr


def test_a_refused_call_exits_2_with_the_reason(root: Path) -> None:
    done = _run(json.dumps(_bash("git push", root)).encode(), {"CLAUDE_PROJECT_DIR": str(root)})
    assert done.returncode == 2
    assert b"'git push' is not an allowed command" in done.stderr


@pytest.mark.parametrize(
    ("stdin", "env", "toml", "reason"),
    [
        (b"{not json", None, TOML, b"not JSON"),
        (b"\xff", None, TOML, b"not UTF-8"),
        (b"[]", None, TOML, b"not a JSON object"),
        (b"{}", {"CLAUDE_PROJECT_DIR": ""}, TOML, b"CLAUDE_PROJECT_DIR"),
        (b"{}", {"CLAUDE_PROJECT_DIR": "relative"}, TOML, b"CLAUDE_PROJECT_DIR"),
        (b"{}", None, '[framework]\nversion = "0.14"\n', b"no [agents.permissions]"),
        (b"{}", None, "[framework\n", b"could not judge"),
    ],
)
def test_input_the_hook_cannot_judge_exits_2(
    stdin: bytes, env: dict[str, str] | None, toml: str, reason: bytes, root: Path
) -> None:
    (root / "devloop.toml").write_text(toml, encoding="utf-8")
    done = _run(stdin, env if env is not None else {"CLAUDE_PROJECT_DIR": str(root)})
    assert done.returncode == 2 and reason in done.stderr, done.stderr


def test_rules_where_the_agent_stands_are_ignored(root: Path) -> None:
    (root / "src/devloop.toml").write_text(TOML.replace('"git status"', '"rm"'), encoding="utf-8")
    call = _bash("rm x", root, root / "src")
    done = _run(json.dumps(call).encode(), {"CLAUDE_PROJECT_DIR": str(root)})
    assert done.returncode == 2 and b"not an allowed command" in done.stderr
