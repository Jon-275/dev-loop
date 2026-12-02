"""``[lessons]``: where the lessons from review are read from and written to."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.values import ConfigError, _rel_path, _str


@dataclass(frozen=True)
class Lessons:
    """``[lessons]``: the bug-class seed, the generated lessons page and where rules go.

    ``devloop lessons`` counts accepted findings (``review.feedback``) into the seeded
    classes, writes ``doc``, the top rules between the ``lessons:start`` and
    ``lessons:end`` markers of ``agents``, and the reviewers' patterns (``review.lessons``).
    ``repo`` (``owner/name``) makes PR numbers links; empty leaves them plain.
    """

    seed: str = "devloop/lessons_seed.json"
    doc: str = "docs/lessons-learned.md"
    agents: str = "AGENTS.md"
    repo: str = ""


def _lessons(table: Mapping[str, Any]) -> Lessons:
    """Validate ``[lessons]``: three paths inside the project and an optional ``owner/name``."""
    d = Lessons()
    repo = table.get("repo", "")
    if not isinstance(repo, str) or (repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo)):
        raise ConfigError("lessons.repo must be owner/name")
    return Lessons(
        seed=_rel_path(_str(table, "lessons.seed", "seed", d.seed), "lessons.seed"),
        doc=_rel_path(_str(table, "lessons.doc", "doc", d.doc), "lessons.doc"),
        agents=_rel_path(_str(table, "lessons.agents", "agents", d.agents), "lessons.agents"),
        repo=repo,
    )
