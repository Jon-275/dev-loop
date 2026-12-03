"""Tests for the warnings about Claude Code settings that turn the hook off."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from devloop.cli import main
from devloop.config import Config, Permissions
from devloop.hook.settings import project_warnings, warnings

BASE = Config.default(version="0.14")


def _config(permissions: Permissions | None) -> Config:
    """Return the default config with these permissions."""
    return replace(BASE, agents=replace(BASE.agents, permissions=permissions))


def test_settings_that_turn_enforcement_off_are_named() -> None:
    shared = json.dumps({"disableAllHooks": True, "sandbox": {"excludedCommands": ["git *"]}})
    local = json.dumps({"sandbox": {"enabled": False}, "disableAllHooks": False})
    found = warnings(shared.encode(), local.encode())
    assert len(found) == 3, found
    assert "disableAllHooks" in found[0] and "['git *']" in found[1]
    assert "settings.local.json sets sandbox.enabled to false" in found[2]
    assert warnings(None, b"{not json") == [
        ".claude/settings.local.json is not valid JSON, so its effect on the hook was not judged"
    ]
    assert warnings(json.dumps({"sandbox": {"enabled": True}}).encode(), None) == []


def test_the_users_own_settings_are_read_never_written(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    user = home / ".claude/settings.json"
    text = '{"disableAllHooks": true, "sandbox": {"enabled": false, "excludedCommands": ["x"]}}'
    user.write_text(text, encoding="utf-8")
    found = project_warnings(tmp_path, _config(Permissions()), home)
    assert (
        found[0] == "~/.claude/settings.json sets disableAllHooks: devloop hook pre-tool never runs"
    )
    # Its excluded commands are named; its sandbox switches are the user's own choice.
    assert "['x']" in found[1] and len(found) == 2
    assert user.read_text(encoding="utf-8") == text
    assert project_warnings(tmp_path, _config(None), home) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_a_file_that_cannot_be_read_is_named_not_raised(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    user = home / ".claude/settings.json"
    user.write_text("{}", encoding="utf-8")
    user.chmod(0)
    try:
        found = project_warnings(tmp_path, _config(Permissions()), home)
    finally:
        user.chmod(0o600)
    assert found == [
        "~/.claude/settings.json could not be read, so it was not checked: Permission denied"
    ]


def test_sync_prints_the_warnings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "devloop.toml").write_text(
        '[framework]\nversion = "0.14"\n\n[agents.permissions]\ncommands = ["git status"]\n',
        encoding="utf-8",
    )
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text('{"disableAllHooks": true}', "utf-8")
    assert main(["sync", "--root", str(tmp_path)]) == 0
    assert "warning: .claude/settings.json sets disableAllHooks" in capsys.readouterr().out
