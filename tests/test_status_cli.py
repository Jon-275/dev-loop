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


def test_the_skill_keeps_a_closed_pull_requests_work_apart_from_a_merged_one() -> None:
    skill = framework_skills()["session-start"].files["SKILL.md"].decode("utf-8")
    text = " ".join(skill.split())
    merged = text.index("**merged**: check that `origin/<base>` holds")
    closed = text.index("**closed without merging**: its work is not on `origin/<base>`")
    assert "carry over only the commits the pull request does not have" in text[merged:closed]
    assert "keep every commit `origin/<base>` does not have" in text[closed:]
    assert "ask the owner whether to reopen" in text[closed:]


def test_the_skill_fetches_and_checks_the_merged_head_is_on_the_real_base() -> None:
    skill = framework_skills()["session-start"].files["SKILL.md"].decode("utf-8")
    text = " ".join(skill.split("## When not to use")[0].split())
    merged = text.index("**merged**")
    assert text.index("First run `git fetch`") < merged
    assert "gh pr view <number> --json baseRefName,headRefOid" in text[:merged]
    assert "`git merge-base --is-ancestor <head> origin/<base>`" in text[merged:]
    assert "Only when it does, start a new branch from `origin/<base>`" in text[merged:]
    assert "`origin/main`" not in text  # the base is the pull request's own
