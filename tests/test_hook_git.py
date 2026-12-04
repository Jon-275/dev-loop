"""Tests for the warning about git's ``safe.bareRepository``."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from devloop.cli import main
from devloop.hook import git_warnings

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _env(tmp_path: Path, value: str | None) -> dict[str, str]:
    """Return an environment whose only git config is a global file with ``value``."""
    config = tmp_path / "gitconfig"
    text = f"[safe]\n\tbareRepository = {value}\n" if value else ""
    config.write_text(text, encoding="utf-8")
    return {**os.environ, "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}


def test_explicit_needs_no_warning(tmp_path: Path) -> None:
    assert git_warnings(tmp_path, _env(tmp_path, "explicit")) == []


@pytest.mark.parametrize(("value", "shown"), [(None, "not set (all)"), ("all", "is all")])
def test_any_other_value_is_named_with_the_fix(
    value: str | None, shown: str, tmp_path: Path
) -> None:
    (found,) = git_warnings(tmp_path, _env(tmp_path, value))
    assert shown in found and "git config --global safe.bareRepository explicit" in found


def test_a_repositorys_own_value_does_not_count(tmp_path: Path) -> None:
    """Git ignores safe.bareRepository in a repository's config, and so does the warning."""
    env = _env(tmp_path, None)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    subprocess.run(
        ["git", "config", "safe.bareRepository", "explicit"], cwd=tmp_path, env=env, check=True
    )
    (found,) = git_warnings(tmp_path, env)
    assert "not set (all)" in found
    command = {**env, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.bareRepository"}
    assert git_warnings(tmp_path, {**command, "GIT_CONFIG_VALUE_0": "explicit"}) == []


def test_git_that_cannot_run_is_not_judged(tmp_path: Path) -> None:
    (found,) = git_warnings(tmp_path, {"PATH": str(tmp_path)})
    assert "was not judged" in found


def test_sync_prints_it_only_with_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key, value in _env(tmp_path, None).items():
        monkeypatch.setenv(key, value)
    head = '[framework]\nversion = "0.14"\n'
    (tmp_path / "devloop.toml").write_text(head, encoding="utf-8")
    assert main(["sync", "--root", str(tmp_path)]) == 0
    assert "safe.bareRepository" not in capsys.readouterr().out
    (tmp_path / "devloop.toml").write_text(head + "\n[agents.permissions]\n", encoding="utf-8")
    assert main(["sync", "--root", str(tmp_path)]) == 0
    assert "warning: safe.bareRepository is not set (all)" in capsys.readouterr().out
