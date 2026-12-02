"""``[labels]``: the words a reply to a finding starts with, and the reviews to wait for."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.values import ConfigError, _strs

_LABEL = re.compile(r"^[a-z][a-z0-9-]*$")


@dataclass(frozen=True)
class Labels:
    """``[labels]``: the label words a reply starts with, and the reviews to wait for.

    ``devloop labels`` stays pending until every commit status in ``wait_for`` and every
    check run in ``wait_for_checks`` has finished on the head.
    """

    prefixes: tuple[str, ...] = ("accepted", "rejected")
    wait_for: tuple[str, ...] = ()
    wait_for_checks: tuple[str, ...] = ()


def _prefixes(table: Mapping[str, Any], default: tuple[str, ...]) -> tuple[str, ...]:
    """Validate ``labels.prefixes``: lower-case words, written without the colon."""
    values = _strs(table, "labels.prefixes", "prefixes", default)
    for value in values:
        if not _LABEL.fullmatch(value):
            raise ConfigError(f"labels.prefixes: {value!r} must be a lower-case word, no colon")
    return values
