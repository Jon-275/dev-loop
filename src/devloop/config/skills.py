"""``[skills]``: the framework skills a project renders, and its own skills folder."""

from __future__ import annotations

from dataclasses import dataclass

#: The framework skills a new project renders: every skill devloop ships.
DEFAULT_SKILLS: tuple[str, ...] = (
    "address-review",
    "council-build",
    "council-design",
    "council-review",
    "decision-record",
    "devloop-setup",
    "lessons-intake",
    "pr-workflow",
    "python-package",
    "release",
    "review-locally",
    "session-start",
    "split-stack",
    "stateful-change",
    "testing-and-ci",
    "validate-model-change",
)


@dataclass(frozen=True)
class Skills:
    """``[skills]``: framework skills to render, and the project's own skills folder."""

    include: tuple[str, ...] = DEFAULT_SKILLS
    project: str = "devloop/skills"
