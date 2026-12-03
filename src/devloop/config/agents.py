"""``[agents]``: the coding agents a project uses, and where their skills are rendered."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.permissions import Permissions
from devloop.config.values import ConfigError, _rel_path, _strs
from devloop.tools import TOOLS


@dataclass(frozen=True)
class Agents:
    """``[agents]``: the coding agents in use and where rendered skills go."""

    tools: tuple[str, ...] = ("claude", "codex", "gemini", "antigravity", "cursor", "copilot")
    skills_targets: tuple[str, ...] = (".claude/skills", ".agents/skills", ".github/skills")
    commit_attribution: bool = False
    #: ``[agents.permissions]``; ``None`` when the section is absent (nothing enforced).
    permissions: Permissions | None = None


def _tools(table: Mapping[str, Any], default: tuple[str, ...]) -> tuple[str, ...]:
    """Validate ``agents.tools`` against the supported tools, each named once."""
    values = _strs(table, "agents.tools", "tools", default)
    for value in values:
        if value not in TOOLS:
            raise ConfigError(f"agents.tools: unknown tool {value!r}; known: {sorted(TOOLS)}")
    if len(set(values)) != len(values):
        raise ConfigError("agents.tools: a tool is listed twice")
    return values


def _targets(table: Mapping[str, Any], default: Agents) -> tuple[str, ...]:
    """Validate ``agents.skills_targets``: at least one folder, each inside the project."""
    values = _strs(table, "agents.skills_targets", "skills_targets", default.skills_targets)
    if not values:
        raise ConfigError("agents.skills_targets must name at least one folder")
    return tuple(_rel_path(v, "agents.skills_targets") for v in values)
