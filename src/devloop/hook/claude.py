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
- every other key, and every hook that is not devloop's, is kept as it is.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from devloop.config import Permissions
from devloop.hook import PROTECTED

SETTINGS = ".claude/settings.json"
#: The ``allow`` entries devloop added, so it removes only its own.
RECORD = ".devloop/permissions.json"
#: The hook line. It refuses every call when ``devloop`` is not on the agent's ``PATH``,
#: since a missing command is a failure that Claude Code would otherwise let pass.
HOOK_COMMAND = (
    "command -v devloop >/dev/null 2>&1 || "
    "{ echo 'devloop is not on PATH: every tool call is refused' >&2; exit 2; }; "
    "exec devloop hook pre-tool"
)
#: What marks a hook as devloop's, whatever version of :data:`HOOK_COMMAND` wrote it.
HOOK_MARK = "devloop hook pre-tool"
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


def _ours(group: object) -> bool:
    """Return whether a ``PreToolUse`` group runs devloop's hook."""
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return isinstance(hooks, list) and any(
        isinstance(h, dict) and HOOK_MARK in str(h.get("command", "")) for h in hooks
    )


def allow_entries(permissions: Permissions) -> list[str]:
    """Return the ``permissions.allow`` entries the allowed commands render to."""
    entries = []
    for words in permissions.commands:
        command = " ".join(words)
        entries += [f"Bash({command})", f"Bash({command} *)"]
    return entries


def deny_paths() -> list[str]:
    """Return the sandbox's ``denyWrite`` paths: the protected ones, from the project root.

    ``.devloop`` is listed by its files, so the hand-off notes stay writable.
    """
    paths = [p for p in PROTECTED if p != ".devloop"]
    paths += [".devloop/manifest.json", ".devloop/permissions.json", ".devloop/.gitignore"]
    return [f"./{p}" for p in paths]


def _sandbox(data: dict[str, Any]) -> None:
    """Set the sandbox's switches to their stricter values; refuse a weaker one."""
    sandbox = _object(data, "sandbox", "sandbox")
    for key, strict in STRICT.items():
        if key in sandbox and sandbox[key] != strict:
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
    took["PreToolUse"] = any(_ours(g) for g in groups)
    groups[:] = [g for g in groups if not _ours(g)]
    if permissions is not None:
        groups.append(json.loads(json.dumps(HOOK_GROUP)))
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
    return (json.dumps(data, indent=2) + "\n").encode(), added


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
