"""``[pr]``: the size limit of a pull request and what is left out of the count."""

from __future__ import annotations

from dataclasses import dataclass

from devloop.config.values import ConfigError, _rel_path, _str, _strs_value

#: Where test files live unless ``pr.test_paths`` says otherwise; their lines count half.
TEST_PATHS = ("tests/*",)


@dataclass(frozen=True)
class ExcludeBlock:
    """Generated lines inside a hand-written file: from the ``start`` line to the ``end`` line."""

    path: str
    start: str
    end: str


@dataclass(frozen=True)
class PR:
    """``[pr]``: size limit, what is left out, what counts half, and the label that waives it."""

    max_lines: int = 800
    exclude: tuple[str, ...] = ()
    exclude_blocks: tuple[ExcludeBlock, ...] = ()
    large_label: str = "large-pr-approved"
    test_paths: tuple[str, ...] = TEST_PATHS


def _test_paths(value: object) -> tuple[str, ...]:
    """Validate ``pr.test_paths``: globs of relative paths, each under a named folder.

    Each is kept in its normal form (``./tests/*`` is ``tests/*``), and one ending in
    ``/`` means everything in that folder (``tests/`` is ``tests/*``). The first part
    must be a folder's own name, with no ``*``, ``?`` or ``[``: a pattern such as ``*``
    or ``*.py`` would halve every file, or every source file, and so double the limit.
    """
    where = "pr.test_paths"
    paths = []
    for raw in _strs_value(value, where):
        path = _rel_path(raw, where) + ("/*" if raw.endswith("/") else "")
        first = path.split("/", 1)[0]
        if "/" not in path or not first or first == "." or any(c in first for c in "*?["):
            raise ConfigError(
                f"{where}: {raw!r} must start with a folder's own name, such as 'tests/*'"
            )
        paths.append(path)
    return tuple(paths)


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
