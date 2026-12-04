"""The upgrading notes, ``docs/upgrading.md``: read, and split into the steps by version.

The wheel carries the file (hatch's force-include); a source checkout reads it from
``docs/``. Each ``## From A.B to C.D`` section is the steps from one minor version to the
next; ``## From A.B to the next version`` is the one the release renames.
"""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

from devloop.sync import SyncError

#: A heading of ``docs/upgrading.md`` that a release's steps sit under.
_HEADING = re.compile(r"## From (\d+)\.(\d+) to (?:(\d+)\.(\d+)|the next version)\s*")
DOCS_URL = "https://github.com/Jon-275/dev-loop/blob/{ref}/docs/upgrading.md"


def minor(version: str) -> tuple[int, int]:
    """Return the first two numbers of a version (``N.N`` or ``N.N.N``)."""
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def notes_text() -> str:
    """Return ``docs/upgrading.md``: packaged in the wheel, or from a source checkout.

    Raises:
        SyncError: neither can be read; the sections are never left out silently.

    """
    packaged = resources.files("devloop").joinpath("upgrading.md")
    if packaged.is_file():
        return packaged.read_text("utf-8")
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file() and (checkout / "docs/upgrading.md").is_file():
        return (checkout / "docs/upgrading.md").read_text("utf-8")
    raise SyncError("this install has no docs/upgrading.md to print the upgrade's steps from")


def sections(text: str, old: str, new: str) -> tuple[list[str], list[str]]:
    """Return the sections from ``old`` to ``new``, and each ``## From`` heading not placed.

    A section ``## From A.B to C.D`` applies when ``old <= A.B`` and ``C.D <= new``.
    "to the next version" is the step from ``A.B`` to the minor after it, the heading the
    release renames.
    """
    low, high = minor(old), minor(new)
    found, unplaced = [], []
    for part in re.split(r"(?m)^(?=## )", text):
        if not part.startswith("## From "):
            continue
        head = _HEADING.fullmatch(part.split("\n", 1)[0])
        if head is None:
            unplaced.append(part.split("\n", 1)[0])
            continue
        start = int(head[1]), int(head[2])
        end = (int(head[3]), int(head[4])) if head[3] else (start[0], start[1] + 1)
        if low <= start and end <= high:
            found.append(part.rstrip() + "\n")
    return found, unplaced
