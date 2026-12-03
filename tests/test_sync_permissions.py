"""Tests for rendering ``[agents.permissions]`` into Claude Code's project settings."""

import json
import os
import random
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from devloop.cli import main
from devloop.config import Agents, Config, Permissions
from devloop.hook.claude import HOOK_COMMAND, HOOK_GROUP, project_warnings, render, warnings
from devloop.sync import SyncError, apply, plan

SETTINGS = ".claude/settings.json"
RECORD = ".devloop/permissions.json"
PERMS = Permissions(commands=(("git", "status"), ("uv", "run", "pytest")), writable=("src",))
BASE = Config.default(version="0.14")


def _config(permissions: Permissions | None, tools: tuple[str, ...] = Agents().tools) -> Config:
    """Return the default config with these permissions and tools."""
    return replace(BASE, agents=replace(BASE.agents, permissions=permissions, tools=tools))


def _settings(root: Path) -> dict[str, Any]:
    """Return the project's Claude Code settings."""
    data: dict[str, Any] = json.loads((root / SETTINGS).read_text(encoding="utf-8"))
    return data


def _write(root: Path, data: object) -> bytes:
    """Write the project's Claude Code settings and return their bytes."""
    path = root / SETTINGS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path.read_bytes()


def test_permissions_render_rules_hook_and_sandbox(tmp_path: Path) -> None:
    apply(tmp_path, _config(PERMS))
    data = _settings(tmp_path)
    assert data["permissions"]["allow"] == [
        "Bash(git status)",
        "Bash(git status *)",
        "Bash(uv run pytest)",
        "Bash(uv run pytest *)",
    ]
    assert data["permissions"]["deny"] == ["WebFetch", "WebSearch"]
    assert data["hooks"]["PreToolUse"] == [
        {
            "matcher": "*",
            "hooks": [
                {"type": "command", "command": HOOK_COMMAND, "timeout": 30, "onFailure": "block"}
            ],
        }
    ]
    sandbox = data["sandbox"]
    assert sandbox["enabled"] is True and sandbox["failIfUnavailable"] is True
    assert sandbox["allowUnsandboxedCommands"] is False
    assert sandbox["autoAllowBashIfSandboxed"] is False
    assert "./devloop.toml" in sandbox["filesystem"]["denyWrite"]
    assert "./.git" in sandbox["filesystem"]["denyWrite"]
    assert (
        json.loads((tmp_path / RECORD).read_text(encoding="utf-8"))["allow"]
        == (data["permissions"]["allow"])
    )
    assert plan(tmp_path, _config(PERMS)) == []


def test_the_network_on_adds_no_deny_rule(tmp_path: Path) -> None:
    apply(tmp_path, _config(replace(PERMS, network=True)))
    assert "deny" not in _settings(tmp_path)["permissions"]
    assert _settings(tmp_path)["sandbox"]["failIfUnavailable"] is True


def test_without_the_section_settings_are_not_touched(tmp_path: Path) -> None:
    apply(tmp_path, _config(None))
    assert not (tmp_path / SETTINGS).exists() and not (tmp_path / RECORD).exists()
    text = _write(tmp_path, {"permissions": {"allow": ["Bash(rm *)"]}, "x": 1})
    apply(tmp_path, _config(None))
    assert (tmp_path / SETTINGS).read_bytes() == text


def test_without_claude_nothing_is_rendered(tmp_path: Path) -> None:
    apply(tmp_path, _config(PERMS, tools=("codex",)))
    assert not (tmp_path / SETTINGS).exists()


def test_the_projects_own_settings_are_kept(tmp_path: Path) -> None:
    user_hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./mine.sh"}]}
    _write(
        tmp_path,
        {
            "model": "x",
            "permissions": {
                "allow": ["Read", "Bash(git status)"],
                "deny": ["Bash(git status *)"],
                "ask": ["Bash(git push *)"],
            },
            "hooks": {"PreToolUse": [user_hook], "Stop": []},
            "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True},
        },
    )
    apply(tmp_path, _config(PERMS))
    data = _settings(tmp_path)
    assert data["model"] == "x"
    assert data["permissions"]["allow"][:2] == ["Read", "Bash(git status)"]
    assert data["permissions"]["deny"][0] == "Bash(git status *)"
    assert data["permissions"]["ask"] == ["Bash(git push *)"]
    assert data["hooks"]["PreToolUse"][0] == user_hook and data["hooks"]["Stop"] == []
    assert data["sandbox"]["autoAllowBashIfSandboxed"] is True
    # The project's own "Bash(git status)" was there first, so devloop never removes it.
    apply(tmp_path, _config(None))
    data = _settings(tmp_path)
    assert data["permissions"]["allow"] == ["Read", "Bash(git status)"]
    assert data["hooks"]["PreToolUse"] == [user_hook]
    assert not (tmp_path / RECORD).exists()


def test_removing_the_section_takes_out_only_devloops_entries(tmp_path: Path) -> None:
    apply(tmp_path, _config(PERMS))
    apply(tmp_path, _config(replace(PERMS, commands=(("git", "status"),))))
    assert _settings(tmp_path)["permissions"]["allow"] == ["Bash(git status)", "Bash(git status *)"]
    apply(tmp_path, _config(None))
    data = _settings(tmp_path)
    assert "allow" not in data["permissions"] and "hooks" not in data
    # Stricter settings stay: devloop never loosens one, even its own.
    assert data["permissions"]["deny"] == ["WebFetch", "WebSearch"]
    assert data["sandbox"]["enabled"] is True
    assert plan(tmp_path, _config(None)) == []


@pytest.mark.parametrize(
    ("key", "value"),
    [("enabled", False), ("failIfUnavailable", False), ("allowUnsandboxedCommands", True)],
)
def test_a_weaker_sandbox_switch_stops_the_sync(key: str, value: bool, tmp_path: Path) -> None:
    text = _write(tmp_path, {"sandbox": {key: value}})
    with pytest.raises(SyncError, match=f"sandbox.{key}"):
        apply(tmp_path, _config(PERMS))
    assert (tmp_path / SETTINGS).read_bytes() == text
    assert not (tmp_path / RECORD).exists()


@pytest.mark.parametrize(
    "data",
    [[], {"permissions": []}, {"permissions": {"allow": "x"}}, {"hooks": {"PreToolUse": {}}}],
)
def test_settings_of_the_wrong_shape_stop_the_sync(data: object, tmp_path: Path) -> None:
    _write(tmp_path, data)
    with pytest.raises(SyncError, match=SETTINGS):
        apply(tmp_path, _config(PERMS))


def test_unreadable_settings_or_record_stop_the_sync(tmp_path: Path) -> None:
    (tmp_path / ".claude").mkdir()
    (tmp_path / SETTINGS).write_text("{not json", encoding="utf-8")
    with pytest.raises(SyncError, match="not valid JSON"):
        apply(tmp_path, _config(PERMS))
    (tmp_path / SETTINGS).unlink()
    (tmp_path / ".devloop").mkdir()
    (tmp_path / RECORD).write_text('{"allow": "x"}', encoding="utf-8")
    with pytest.raises(SyncError, match=RECORD):
        apply(tmp_path, _config(PERMS))


def test_settings_that_need_nothing_keep_their_bytes(tmp_path: Path) -> None:
    apply(tmp_path, _config(PERMS))
    path = tmp_path / SETTINGS
    data = _settings(tmp_path)
    path.write_text(json.dumps(data, indent=4, sort_keys=True), encoding="utf-8")
    text = path.read_bytes()
    assert plan(tmp_path, _config(PERMS)) == []
    assert path.read_bytes() == text


MINE = {"type": "command", "command": HOOK_COMMAND}
AUDIT = {"type": "command", "command": "./audit.sh"}
GUARD = {"type": "command", "command": "echo 'see devloop hook pre-tool docs'; ./guard.sh"}


@pytest.mark.parametrize("permissions", [PERMS, None])
def test_only_devloops_own_hook_entry_is_taken_out(
    permissions: Permissions | None, tmp_path: Path
) -> None:
    """A project's hook beside devloop's, or one that only mentions it, is kept."""
    _write(
        tmp_path,
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [MINE, AUDIT]},
                    {"matcher": "Write", "hooks": [GUARD]},
                    {"matcher": "*", "hooks": [MINE]},
                ]
            }
        },
    )
    (tmp_path / ".devloop").mkdir()
    (tmp_path / RECORD).write_text('{"allow": []}', encoding="utf-8")
    apply(tmp_path, _config(permissions))
    groups = _settings(tmp_path)["hooks"]["PreToolUse"]
    expected = [
        {"matcher": "Bash", "hooks": [AUDIT]},
        {"matcher": "Write", "hooks": [GUARD]},
    ]
    assert groups == expected + ([HOOK_GROUP] if permissions else [])


def test_devloops_group_stays_where_it_is(tmp_path: Path) -> None:
    apply(tmp_path, _config(PERMS))
    data = _settings(tmp_path)
    data["hooks"]["PreToolUse"].append({"matcher": "Edit", "hooks": [AUDIT]})
    _write(tmp_path, data)
    assert plan(tmp_path, _config(PERMS)) == []


def test_a_rewrite_keeps_the_files_indent_and_text(tmp_path: Path) -> None:
    path = tmp_path / SETTINGS
    path.parent.mkdir()
    path.write_text('{\n    "note": "h\u00e9llo \u2192"\n}\n', encoding="utf-8")
    apply(tmp_path, _config(PERMS))
    text = path.read_text(encoding="utf-8")
    assert '\n    "note": "h\u00e9llo \u2192",\n' in text
    assert '\n        "allow": [' in text


@pytest.mark.parametrize(
    ("key", "value"), [("enabled", 1), ("allowUnsandboxedCommands", 0), ("enabled", "true")]
)
def test_a_switch_that_is_not_a_boolean_stops_the_sync(
    key: str, value: object, tmp_path: Path
) -> None:
    text = _write(tmp_path, {"sandbox": {key: value}})
    with pytest.raises(SyncError, match=f"sandbox.{key}"):
        apply(tmp_path, _config(PERMS))
    assert (tmp_path / SETTINGS).read_bytes() == text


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


def test_sync_prints_the_warnings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "devloop.toml").write_text(
        '[framework]\nversion = "0.14"\n\n[agents.permissions]\ncommands = ["git status"]\n',
        encoding="utf-8",
    )
    _write(tmp_path, {"disableAllHooks": True})
    assert main(["sync", "--root", str(tmp_path)]) == 0
    assert "warning: .claude/settings.json sets disableAllHooks" in capsys.readouterr().out


def test_the_users_own_settings_are_read_for_disable_all_hooks(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    user = home / ".claude/settings.json"
    text = '{"disableAllHooks": true, "sandbox": {"enabled": false, "excludedCommands": ["x"]}}'
    user.write_text(text, encoding="utf-8")
    found = project_warnings(tmp_path, _config(PERMS), home)
    assert (
        found[0] == "~/.claude/settings.json sets disableAllHooks: devloop hook pre-tool never runs"
    )
    # Its excluded commands are named; its sandbox switches are the user's own choice.
    assert "['x']" in found[1] and len(found) == 2
    assert user.read_text(encoding="utf-8") == text  # read, never written
    assert project_warnings(tmp_path, _config(None), home) == []


def test_the_documented_hook_line_is_the_one_sync_writes() -> None:
    docs = (Path(__file__).resolve().parents[1] / "docs/permissions.md").read_text("utf-8")
    assert HOOK_COMMAND in docs or json.dumps(HOOK_COMMAND) in docs


def test_the_hook_line_once_documented_is_devloops_too(tmp_path: Path) -> None:
    old = "command -v devloop >/dev/null 2>&1 || { echo 'devloop is not on PATH' >&2; exit 2; }; "
    entry = {"type": "command", "command": old + "exec devloop hook pre-tool"}
    _write(tmp_path, {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [entry]}]}})
    apply(tmp_path, _config(PERMS))
    assert _settings(tmp_path)["hooks"]["PreToolUse"] == [HOOK_GROUP]


def test_the_hook_line_refuses_when_devloop_is_not_on_path(tmp_path: Path) -> None:
    done = subprocess.run(
        ["/bin/sh", "-c", HOOK_COMMAND],
        input=b"{}",
        env={"PATH": str(tmp_path)},
        capture_output=True,
        check=False,
    )
    assert done.returncode == 2 and b"not on PATH" in done.stderr


def test_the_hook_line_runs_devloop_when_it_is_on_path(tmp_path: Path) -> None:
    fake = tmp_path / "devloop"
    fake.write_text('#!/bin/sh\necho "ran $*" >&2\nexit 2\n', encoding="utf-8")
    fake.chmod(0o755)
    env = {"PATH": f"{tmp_path}{os.pathsep}/usr/bin{os.pathsep}/bin"}
    done = subprocess.run(
        ["/bin/sh", "-c", HOOK_COMMAND], env=env, capture_output=True, check=False
    )
    assert done.returncode == 2 and b"ran hook pre-tool" in done.stderr


ENTRIES = ["Read", "Bash(git status)", "Bash(git status *)", "Bash(rm *)", "WebFetch", "Edit"]


def _random_settings(rng: random.Random) -> dict[str, Any]:
    """Return a project's settings drawn at random, with only strict sandbox switches."""
    data: dict[str, Any] = {}
    rules = {k: rng.sample(ENTRIES, rng.randint(0, 3)) for k in ("allow", "deny", "ask")}
    data["permissions"] = {k: v for k, v in rules.items() if rng.random() < 0.7}
    if rng.random() < 0.5:
        own: list[object] = [{"command": "own"}, GUARD]
        if rng.random() < 0.5:
            own.insert(rng.randint(0, 2), MINE)
        data["hooks"] = {"PreToolUse": [{"matcher": "Edit", "hooks": own}]}
    if rng.random() < 0.5:
        data["sandbox"] = {"enabled": True, "autoAllowBashIfSandboxed": rng.random() < 0.5}
    return data


def test_any_sequence_of_syncs_never_weakens_the_projects_settings() -> None:
    """End state, whatever the project had and whatever a branch put in the record.

    Every deny and ask entry, every hook and every strict switch stays; allow holds
    only the project's own entries and the rendered ones; a second render changes
    nothing.
    """
    rng = random.Random(17)
    choices = [None, PERMS, replace(PERMS, network=True), Permissions(commands=(("rm",),))]
    for _ in range(300):
        user = _random_settings(rng)
        forged = rng.sample(ENTRIES, rng.randint(0, len(ENTRIES)))
        content: bytes | None = json.dumps(user).encode()
        record = forged
        for permissions in rng.choices(choices, k=3):
            content, record = render(content, permissions, record)
            if content is None:
                break
            data = json.loads(content)
            rules = data.get("permissions", {})
            for key in ("deny", "ask"):
                assert set(user["permissions"].get(key, [])) <= set(rules.get(key, []))
            rendered = {
                f"Bash({' '.join(w)}{s})"
                for w in (permissions or Permissions()).commands
                for s in ("", " *")
            }
            own = set(user["permissions"].get("allow", []))
            assert set(rules.get("allow", [])) <= own | rendered
            kept = {e for e in own if not e.startswith("Bash(") or e not in forged}
            assert kept <= set(rules.get("allow", []))
            entries = [e for g in data.get("hooks", {}).get("PreToolUse", []) for e in g["hooks"]]
            for group in user.get("hooks", {}).get("PreToolUse", []):
                for entry in group["hooks"]:
                    assert entry == MINE or entry in entries
            mine = [e for e in entries if e.get("command") == HOOK_COMMAND]
            assert mine == ([HOOK_GROUP["hooks"][0]] if permissions else [])
            sandbox = data.get("sandbox", {})
            for key, value in user.get("sandbox", {}).items():
                assert sandbox[key] == value
            assert render(content, permissions, record) == (content, record)
