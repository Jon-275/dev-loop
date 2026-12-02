"""``[tiers]``: the tier numbers, and the tables keyed by them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from devloop.config.values import ConfigError, _strs_value

TIERS = (1, 2, 3)


def _tier_key(key: str, where: str) -> int:
    """Convert a TOML tier key (``"1"``) to a tier number, rejecting anything else."""
    if key not in {str(t) for t in TIERS}:
        raise ConfigError(f"{where}: tier keys are 1, 2 or 3, not {key!r}")
    return int(key)


def _tier_map[T](value: object, where: str, convert: Callable[[object, str], T]) -> dict[int, T]:
    """Validate a ``{tier: value}`` table, converting each value with ``convert``."""
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a table of tier = value")
    return {(_tier_key(str(k), where)): convert(v, f"{where}.{k}") for k, v in value.items()}


def _tiers(table: dict[str, Any]) -> dict[int, tuple[str, ...]]:
    """Validate ``[tiers]``: globs for tiers 1 and 3; tier 2 is everything else."""
    tiers: dict[int, tuple[str, ...]] = _tier_map(table, "tiers", _strs_value)
    if 2 in tiers:
        raise ConfigError("tier 2 is the default for unmatched files; list only tiers 1 and 3")
    return tiers
