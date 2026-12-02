"""``[changelog]``: the fragments, the changelog file and the code that needs an entry."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from devloop.config.values import ConfigError, _rel_path, _str, _strs

DEFAULT_SECTIONS = {
    "breaking": "Breaking changes",
    "added": "Added",
    "changed": "Changed",
    "fixed": "Fixed",
    "security": "Security",
}


@dataclass(frozen=True)
class Changelog:
    """``[changelog]``: fragment folder, changelog file, sections, and paths needing an entry."""

    dir: str = "changes"
    file: str = "CHANGELOG.md"
    sections: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SECTIONS))
    code: tuple[str, ...] = ("src/*", ".github/*", "pyproject.toml")


def _changelog(table: Mapping[str, Any]) -> Changelog:
    """Validate ``[changelog]``; a section key is the ``<section>`` in a fragment's name."""
    d = Changelog()
    sections = table.get("sections", d.sections)
    if not isinstance(sections, dict) or not sections:
        raise ConfigError("changelog.sections must be a table of name = heading")
    for key, heading in sections.items():
        if not re.fullmatch(r"[a-z]+", key) or not isinstance(heading, str) or not heading:
            raise ConfigError(f"changelog.sections.{key}: a lower-case name and a heading")
    return Changelog(
        dir=_rel_path(_str(table, "changelog.dir", "dir", d.dir), "changelog.dir"),
        file=_rel_path(_str(table, "changelog.file", "file", d.file), "changelog.file"),
        sections=dict(sections),
        code=_strs(table, "changelog.code", "code", d.code),
    )
