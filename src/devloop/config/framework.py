"""``[framework]``: the devloop version a project is pinned to."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Framework:
    """``[framework]``: the framework version the project's templates are pinned to."""

    version: str
