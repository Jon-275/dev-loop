"""``[pr]``: the size limit of a pull request and what is left out of the count."""

from __future__ import annotations

from dataclasses import dataclass

from devloop.config.values import ConfigError, _rel_path, _str


@dataclass(frozen=True)
class ExcludeBlock:
    """Generated lines inside a hand-written file: from the ``start`` line to the ``end`` line."""

    path: str
    start: str
    end: str


@dataclass(frozen=True)
class PR:
    """``[pr]``: size limit, what is left out of the count, and the label that waives it."""

    max_lines: int = 800
    exclude: tuple[str, ...] = ()
    exclude_blocks: tuple[ExcludeBlock, ...] = ()
    large_label: str = "large-pr-approved"


def _blocks(value: object) -> tuple[ExcludeBlock, ...]:
    """Validate ``pr.exclude_blocks``: a list of ``{path, start, end}`` tables."""
    where = "pr.exclude_blocks"
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list of {{ path, start, end }} tables")
    blocks = []
    for i, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"path", "start", "end"}:
            raise ConfigError(f"{where}[{i}] must have exactly path, start and end")
        path, start, end = (
            _str(item, f"{where}[{i}].{k}", k, "") for k in ("path", "start", "end")
        )
        blocks.append(ExcludeBlock(_rel_path(path, f"{where}[{i}].path"), start, end))
    return tuple(blocks)
