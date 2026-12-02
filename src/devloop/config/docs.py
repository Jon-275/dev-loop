"""``[docs]``: which files are documentation, and which tests read documents."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Docs:
    """``[docs]``: which files are documentation, and which tests read documents.

    A pull request that changes only documentation skips the code checks but still runs
    the test files matching ``tests`` that mention a ``.md`` file.
    """

    files: tuple[str, ...] = (
        "*.md",
        "docs/*.svg",
        "docs/*.png",
        "docs/*.jpg",
        "docs/*.jpeg",
        "docs/*.gif",
        "docs/*.webp",
    )
    tests: tuple[str, ...] = ("tests/*test_*.py",)
