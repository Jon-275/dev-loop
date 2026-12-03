"""Render ``[agents.permissions]`` into Claude Code's project settings, never weakening them.

``devloop sync`` calls :func:`render` for ``.claude/settings.json``. What it adds:

- ``permissions.allow``: ``Bash(<command>)`` and ``Bash(<command> *)`` per allowed command;
- ``permissions.deny``: ``WebFetch`` and ``WebSearch`` when ``network`` is false;
- ``hooks.PreToolUse``: one group running ``devloop hook pre-tool`` on every tool call;
- ``sandbox``: ``enabled``, ``failIfUnavailable`` true, ``allowUnsandboxedCommands``
  false, ``autoAllowBashIfSandboxed`` false unless already set, and the protected paths
  in ``filesystem.denyWrite``.

A setting the project already has is never weakened:

- every ``deny`` and ``ask`` entry stays, and a ``deny`` entry is never removed, not even
  one devloop added; Claude Code applies deny, then ask, then allow, so a project's own
  deny or ask rule wins over an entry devloop allows;
- an ``allow`` entry is removed only when devloop added it (the record lists it) and
  it no longer renders; a record that lists more can only remove ``Bash(...)`` entries,
  which makes the settings stricter, never looser;
- a sandbox switch set to the weaker value is an error, and nothing is written;
- every other key, and every hook entry that is not exactly devloop's, is kept as it
  is, in its group; the file keeps its indent and its non-ASCII text.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from devloop.config import Config, Permissions
from devloop.hook import deny_paths

SETTINGS = ".claude/settings.json"
#: The personal settings Claude Code reads over :data:`SETTINGS`; devloop only reads it.
LOCAL_SETTINGS = ".claude/settings.local.json"
#: The user's own settings, read only for :func:`warnings`.
USER_SETTINGS = "~/.claude/settings.json"
#: The ``allow`` entries devloop added, so it removes only its own.
RECORD = ".devloop/permissions.json"
#: The hook line. It refuses every call when ``devloop`` is not on the agent's ``PATH``,
#: since a missing command is a failure that Claude Code would otherwise let pass.
HOOK_COMMAND = (
    "command -v devloop >/dev/null 2>&1 || "
    "{ echo 'devloop is not on PATH: every tool call is refused' >&2; exit 2; }; "
    "exec devloop hook pre-tool"
)
#: The hook lines devloop writes or once wrote. Only a hook entry whose command is exactly
#: one of them is devloop's; an entry that merely mentions the hook is the project's.
HOOK_COMMANDS = frozenset(
    {
        HOOK_COMMAND,
        # The line docs/permissions.md gave for registering the hook by hand, before sync
        # wrote it.
        "command -v devloop >/dev/null 2>&1 || { echo 'devloop is not on PATH' >&2; "
        "exit 2; }; exec devloop hook pre-tool",
    }
)
HOOK_GROUP: dict[str, Any] = {
    "matcher": "*",
    "hooks": [{"type": "command", "command": HOOK_COMMAND, "timeout": 30, "onFailure": "block"}],
}
#: The sandbox switches devloop sets, each to its stricter value.
STRICT = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}
NETWORK_DENY = ("WebFetch", "WebSearch")


class SettingsError(ValueError):
    """Raised when the settings cannot be merged without weakening or misreading them."""


def _object(parent: dict[str, Any], key: str, where: str) -> dict[str, Any]:
    """Return ``parent[key]`` as an object, making it when absent."""
    value = parent.setdefault(key, {})
    if not isinstance(value, dict):
        raise SettingsError(f"{SETTINGS}: {where} must be an object")
    return value


def _list(parent: dict[str, Any], key: str, where: str) -> list[Any]:
    """Return ``parent[key]`` as a list, making it when absent."""
    value = parent.setdefault(key, [])
    if not isinstance(value, list):
        raise SettingsError(f"{SETTINGS}: {where} must be a list")
    return value


def _ours(entry: object) -> bool:
    """Return whether a hook entry is devloop's: its command is exactly devloop's line."""
    return isinstance(entry, dict) and entry.get("command") in HOOK_COMMANDS


def _hooks(groups: list[Any], install: bool) -> bool:
    """Take devloop's hook entries out of ``groups``, then add its own group if ``install``.

    A project's entries are kept, in their groups, even beside devloop's; a group is
    removed only when devloop's entries were all it held. Devloop's own group, when it is
    already there as written, stays where it is. Return whether an entry was taken out.
    """
    took, kept = False, []
    have = False
    for group in groups:
        if install and not have and group == HOOK_GROUP:
            kept.append(group)
            have = True
            continue
        entries = group.get("hooks") if isinstance(group, dict) else None
        if isinstance(entries, list) and any(_ours(e) for e in entries):
            took = True
            rest = [e for e in entries if not _ours(e)]
            if not rest:
                continue
            group = {**group, "hooks": rest}
        kept.append(group)
    if install and not have:
        kept.append(json.loads(json.dumps(HOOK_GROUP)))
    groups[:] = kept
    return took


def allow_entries(permissions: Permissions) -> list[str]:
    """Return the ``permissions.allow`` entries the allowed commands render to."""
    entries = []
    for words in permissions.commands:
        command = " ".join(words)
        entries += [f"Bash({command})", f"Bash({command} *)"]
    return entries


def _sandbox(data: dict[str, Any]) -> None:
    """Set the sandbox's switches to their stricter values; refuse a weaker one."""
    sandbox = _object(data, "sandbox", "sandbox")
    for key, strict in STRICT.items():
        if key in sandbox and sandbox[key] is not strict:  # 1 and 0 are not true and false
            raise SettingsError(
                f"{SETTINGS}: sandbox.{key} is {json.dumps(sandbox[key])}; devloop would set "
                f"{json.dumps(strict)} and never weakens a setting, so it stops here. Set it to "
                f"{json.dumps(strict)}, or remove [agents.permissions]"
            )
        sandbox[key] = strict
    sandbox.setdefault("autoAllowBashIfSandboxed", False)
    deny = _list(_object(sandbox, "filesystem", "sandbox.filesystem"), "denyWrite", "denyWrite")
    deny += [p for p in deny_paths() if p not in deny]


def render(
    current: bytes | None, permissions: Permissions | None, record: Sequence[str]
) -> tuple[bytes | None, list[str]]:
    """Return the settings with the permissions merged in, and the new record.

    ``current`` is the file (``None`` when absent) and ``record`` the ``allow`` entries
    devloop added before. Without permissions, devloop's entries and hook are taken out
    and nothing else changes; ``None`` comes back when there is no file to write.

    Raises:
        SettingsError: the file is not a JSON object, a key devloop merges has the wrong
            type, or a sandbox switch is set to the weaker value.

    """
    if current is None and permissions is None:
        return None, []
    try:
        data = json.loads(current) if current is not None else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SettingsError(f"{SETTINGS} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SettingsError(f"{SETTINGS} must be a JSON object")
    before = json.loads(current) if current is not None else None
    absent = {
        "permissions": "permissions" not in data,
        "allow": not isinstance(data.get("permissions"), dict)
        or "allow" not in data["permissions"],
        "hooks": "hooks" not in data,
        "PreToolUse": not isinstance(data.get("hooks"), dict) or "PreToolUse" not in data["hooks"],
    }
    rules = _object(data, "permissions", "permissions")
    allow = _list(rules, "allow", "permissions.allow")
    mine = {e for e in record if isinstance(e, str) and e.startswith("Bash(")}
    users = [e for e in allow if e not in mine]
    took = {"allow": len(users) < len(allow)}
    rendered = allow_entries(permissions) if permissions is not None else []
    added = [e for e in rendered if e not in users]
    allow[:] = users + added
    if permissions is not None and not permissions.network:
        deny = _list(rules, "deny", "permissions.deny")
        deny += [e for e in NETWORK_DENY if e not in deny]
    groups = _list(_object(data, "hooks", "hooks"), "PreToolUse", "hooks.PreToolUse")
    took["PreToolUse"] = _hooks(groups, install=permissions is not None)
    if permissions is not None:
        _sandbox(data)
    # A key devloop made, or emptied of its own entries, goes when it is left empty.
    gone: set[str] = set()
    for parent, key, child in (
        (data["hooks"], "PreToolUse", ""),
        (data, "hooks", "PreToolUse"),
        (rules, "allow", ""),
        (data, "permissions", "allow"),
    ):
        if (absent[key] or took.get(key) or child in gone) and not parent[key]:
            del parent[key]
            gone.add(key)
    if current is not None and data == before:
        return current, added
    return _dump(data, current), added


def _dump(data: object, current: bytes | None) -> bytes:
    """Return ``data`` as JSON in the file's own indent, keeping non-ASCII as it is."""
    indent: str | int = 2
    found = re.search(r"\n([ \t]+)\S", current.decode("utf-8")) if current else None
    if found:
        indent = found.group(1)
    return (json.dumps(data, indent=indent, ensure_ascii=False) + "\n").encode("utf-8")


def warnings(current: bytes | None, local: bytes | None, user: bytes | None = None) -> list[str]:
    """Return what, in the settings Claude Code reads, turns the rendered enforcement off.

    ``current`` is ``.claude/settings.json``; ``local`` is ``.claude/settings.local.json``
    and ``user`` is ``~/.claude/settings.json``, which devloop never writes but Claude
    Code reads too. A file that cannot be read is named: nothing is judged from it.
    """
    found = []
    for name, content in ((SETTINGS, current), (LOCAL_SETTINGS, local), (USER_SETTINGS, user)):
        if content is None:
            continue
        try:
            data = json.loads(content)
        except (UnicodeDecodeError, json.JSONDecodeError):
            found.append(f"{name} is not valid JSON, so its effect on the hook was not judged")
            continue
        if not isinstance(data, dict):
            continue
        if data.get("disableAllHooks") is True:
            found.append(f"{name} sets disableAllHooks: devloop hook pre-tool never runs")
        sandbox = data.get("sandbox")
        if not isinstance(sandbox, dict):
            continue
        excluded = sandbox.get("excludedCommands")
        if excluded:
            found.append(
                f"{name} runs these outside the sandbox, where denyWrite and the network "
                f"rules do not hold: {excluded}"
            )
        for key, strict in STRICT.items():
            if name == LOCAL_SETTINGS and key in sandbox and sandbox[key] is not strict:
                found.append(f"{name} sets sandbox.{key} to {json.dumps(sandbox[key])}")
    return found


def read_record(content: bytes | None) -> list[str]:
    """Return the ``allow`` entries the record lists; an unreadable record is an error.

    Raises:
        SettingsError: the record is not ``{"allow": [strings]}``.

    """
    if content is None:
        return []
    try:
        entries = json.loads(content)["allow"]
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise SettingsError(f"{RECORD} is unreadable; fix or delete it: {exc}") from exc
    if not isinstance(entries, list) or not all(isinstance(e, str) for e in entries):
        raise SettingsError(f"{RECORD}: 'allow' must be a list of strings")
    return entries


def write_record(entries: list[str]) -> bytes:
    """Return the record file listing the ``allow`` entries devloop added."""
    return (json.dumps({"allow": entries}, indent=2) + "\n").encode()


def project_warnings(root: Path, config: Config, home: Path | None = None) -> list[str]:
    """Return :func:`warnings` for the project at ``root``, when it renders permissions.

    The user's settings are read from ``home`` (the user's home folder by default).
    """
    if "claude" not in config.agents.tools or config.agents.permissions is None:
        return []

    def read(rel: str) -> bytes | None:
        """Return the file's bytes, or ``None`` when it is not there."""
        path = root / rel
        return path.read_bytes() if path.is_file() else None

    user = (home or Path.home()) / USER_SETTINGS.removeprefix("~/")
    return warnings(
        read(SETTINGS), read(LOCAL_SETTINGS), user.read_bytes() if user.is_file() else None
    )
