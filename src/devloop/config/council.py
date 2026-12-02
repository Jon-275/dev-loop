"""``[council]``: the role cards, the reviewer budget and the tiers that need the status."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from devloop.config.tiers import TIERS
from devloop.config.values import ConfigError


@dataclass(frozen=True)
class Council:
    """``[council]``: where role cards live, reviewer budget per tier, required status."""

    roles_dir: str = "devloop/council"
    max_reviewers: dict[int, int] = field(default_factory=lambda: {1: 5, 2: 2})
    require_status: tuple[int, ...] = (1,)
    #: Library packs the owner chose not to add; their signals are not warned about.
    declined: tuple[str, ...] = ()


def _require_status(table: Mapping[str, Any], default: tuple[int, ...]) -> tuple[int, ...]:
    """Validate ``council.require_status``: a list of tier numbers."""
    value = table.get("require_status", list(default))
    if not isinstance(value, list) or not all(
        isinstance(v, int) and not isinstance(v, bool) and v in TIERS for v in value
    ):
        raise ConfigError("council.require_status must be a list of tiers (1, 2 or 3)")
    return tuple(value)
