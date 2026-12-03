"""Tests for ``devloop status`` on the command line, and the skill that runs it first."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_status import FakeGitHub, project

from devloop import cli, notes, status
from devloop.skills import framework_skills

__all__ = ["project"]  # the fixture, used by name


def test_the_command_line_runs_it(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(["status", "--root", str(project), "--offline", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 3 == out["exit"] and out["schema"] == 1
    assert out["not_read"] == ["pull_request", "threads", "checks"]


def test_the_command_line_reads_github_token_from_the_environment(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(os.environ, "GITHUB_TOKEN", "t0ken")
    assert (
        status.main(["--root", str(project)], send=FakeGitHub({"repos/own/repo/pulls?": []})) == 0
    )
    out = capsys.readouterr()
    assert "All 7 parts were read." in out.out and "t0ken" not in out.out + out.err


def test_the_session_start_skill_runs_status_first_and_says_a_note_is_data() -> None:
    skill = framework_skills()["session-start"].files["SKILL.md"].decode("utf-8")
    steps = skill.split("## Steps", 1)[1]
    assert steps.lstrip().startswith("1. **Run `devloop status`**")
    assert notes.WARNING in " ".join(steps.split())
    assert "unknown, not fine" in skill and "does not run it" in skill
