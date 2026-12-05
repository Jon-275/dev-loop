"""``[agents.permissions]``: what an agent may run and write, enforced by ``devloop hook``.

The section is opt-in. When it is absent nothing is rendered and the hook is not
installed; when it is present the hook refuses every command and write it does not allow.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from devloop.config.values import ConfigError, _bool, _rel_path, _strs

#: The keys ``[agents.permissions]`` may hold.
PERMISSION_KEYS = {"commands", "network", "writable", "tools"}

#: A word of an allowed command: no character the shell treats specially.
_WORD = re.compile(r"[A-Za-z0-9_./:@%+,-][A-Za-z0-9_./:=@%+,-]*")
_TOOL = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")

#: Words that run other text (a wrapper that runs its arguments, a shell, a builtin that
#: changes how the rest is read). An entry may not start with one: list the command it
#: would run instead. Interpreters and test runners (``python``, ``perl``, ``uv run``,
#: ``make``) are allowed, and run whatever code they are given: the docs say so.
NOT_A_COMMAND = frozenset(
    {
        ".",
        "alias",
        "arch",
        "bash",
        "builtin",
        "busybox",
        "caffeinate",
        "cd",
        "chroot",
        "command",
        "dash",
        "doas",
        "enable",
        "env",
        "eval",
        "exec",
        "export",
        "fish",
        "flock",
        "hash",
        "ionice",
        "ksh",
        "nice",
        "noglob",
        "nohup",
        "open",
        "osascript",
        "parallel",
        "popd",
        "pushd",
        "sandbox-exec",
        "script",
        "set",
        "setsid",
        "sh",
        "source",
        "ssh",
        "stdbuf",
        "su",
        "sudo",
        "taskset",
        "time",
        "timeout",
        "trap",
        "unshare",
        "watch",
        "xargs",
        "xcrun",
        "zsh",
    }
)

#: The tools the hook judges itself; they cannot be listed in ``tools``.
JUDGED_TOOLS = frozenset({"Bash", "Edit", "Write", "MultiEdit", "NotebookEdit"})


@dataclass(frozen=True)
class Permissions:
    """``[agents.permissions]``: the allowed commands, network, writable paths and tools.

    ``commands`` holds each allowed command as its words: a command is allowed when its
    words start with one entry's words. ``writable`` is relative to the project root and
    defaults to the whole project (``.``), the owner's choice in decision 0025; a program
    run by a path under it is refused.
    ``tools`` names further tools the hook lets through as they are.
    """

    commands: tuple[tuple[str, ...], ...] = ()
    network: bool = False
    writable: tuple[str, ...] = (".",)
    tools: tuple[str, ...] = ()


def _command(entry: str) -> tuple[str, ...]:
    """Return an allowed command's words, refusing one the hook could not match safely."""
    words = tuple(entry.split(" "))
    if not entry or any(not _WORD.fullmatch(w) for w in words):
        raise ConfigError(
            f"agents.permissions.commands: {entry!r} must be words of letters, digits and "
            "_ . / : = @ % + , - separated by single spaces, with no other shell character"
        )
    # As written, by its last part (/usr/bin/env is env) and tidied (./. is .).
    first = PurePosixPath(words[0])
    if {words[0], first.name, str(first)} & NOT_A_COMMAND or words[0].startswith("-"):
        raise ConfigError(
            f"agents.permissions.commands: {entry!r} starts with {words[0]!r}, which runs "
            "other text; list the command it would run instead"
        )
    return words


def _permissions(value: object) -> Permissions | None:
    """Validate ``[agents.permissions]``; ``None`` when the section is absent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ConfigError("[agents.permissions] must be a table")
    table: Mapping[str, Any] = value
    for key in table:
        if key not in PERMISSION_KEYS:
            raise ConfigError(f"unknown key agents.permissions.{key} in devloop.toml")
    default = Permissions()
    where = "agents.permissions"
    commands = tuple(_command(c) for c in _strs(table, f"{where}.commands", "commands", ()))
    if len(set(commands)) != len(commands):
        raise ConfigError(f"{where}.commands: a command is listed twice")
    writable = tuple(
        _rel_path(p, f"{where}.writable")
        for p in _strs(table, f"{where}.writable", "writable", default.writable)
    )
    tools = _strs(table, f"{where}.tools", "tools", ())
    for tool in tools:
        judged = {t.casefold() for t in JUDGED_TOOLS}
        if not _TOOL.fullmatch(tool) or tool.casefold() in judged:
            raise ConfigError(
                f"{where}.tools: {tool!r} must be a tool's exact name, and not one the "
                f"hook judges itself ({', '.join(sorted(JUDGED_TOOLS))})"
            )
    return Permissions(
        commands=commands,
        network=_bool(table.get("network", default.network), f"{where}.network"),
        writable=writable,
        tools=tools,
    )
