"""Read Claude Code's settings for what turns ``devloop hook pre-tool`` off.

``devloop sync`` warns about it: ``disableAllHooks``, commands run outside the sandbox,
and a weaker sandbox switch in the personal settings. Every file is only read.
"""

from __future__ import annotations

import json
from pathlib import Path

from devloop.config import Config

SETTINGS = ".claude/settings.json"
#: The personal settings Claude Code reads over :data:`SETTINGS`; devloop only reads it.
LOCAL_SETTINGS = ".claude/settings.local.json"
#: The user's own settings, read only for :func:`warnings`.
USER_SETTINGS = "~/.claude/settings.json"
#: The sandbox switches the rendered settings set, each to its stricter value.
STRICT = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False}


def warnings(current: bytes | None, local: bytes | None, user: bytes | None = None) -> list[str]:
    """Return what, in the settings Claude Code reads, turns the enforcement off.

    ``current`` is ``.claude/settings.json``; ``local`` is ``.claude/settings.local.json``
    and ``user`` is ``~/.claude/settings.json``, which devloop never writes but Claude
    Code reads too. A file that is not valid JSON is named: nothing is judged from it.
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


def project_warnings(root: Path, config: Config, home: Path | None = None) -> list[str]:
    """Return :func:`warnings` for the project at ``root``, when it has permissions.

    The user's settings are read from ``home`` (the user's home folder by default). A
    file that cannot be read is named as not checked; it never stops the command.
    """
    if "claude" not in config.agents.tools or config.agents.permissions is None:
        return []
    unread: list[str] = []

    def read(path: Path, name: str) -> bytes | None:
        """Return the file's bytes, or ``None`` when it is not there or cannot be read."""
        try:
            return path.read_bytes() if path.is_file() else None
        except OSError as exc:
            unread.append(f"{name} could not be read, so it was not checked: {exc.strerror}")
            return None

    user = (home or Path.home()) / USER_SETTINGS.removeprefix("~/")
    found = warnings(
        read(root / SETTINGS, SETTINGS),
        read(root / LOCAL_SETTINGS, LOCAL_SETTINGS),
        read(user, USER_SETTINGS),
    )
    return unread + found
