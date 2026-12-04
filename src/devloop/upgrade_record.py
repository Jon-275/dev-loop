"""The record ``devloop upgrade`` keeps while it runs: the old release, for a run after a stop.

Before its first write an upgrade records the release it moves from, its target and the
refs it moves, in ``.devloop/upgrade.json`` (which sync's ``.devloop/.gitignore`` names,
so it is never committed), and removes it after its last write. A run after a stop
reads it, but only when it is a record of the same upgrade.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from devloop.upgrade_notes import minor

#: What a run that has started writing records: the old release, so a run after a stop
#: still knows it when the workflows that named it have already moved. Removed at the end.
RECORD = ".devloop/upgrade.json"


def recorded(
    root: Path, old: str | None, target: str, named: set[str], notes: list[str]
) -> tuple[str | None, set[str]]:
    """Return the old release a stopped run of this upgrade recorded, and the refs it moved.

    ``old`` is what the pins say now, ``None`` when a commit hides it, and ``named`` every
    ref the workflows name now. The record is trusted only when it is this run's: its
    target is ``target``, and the workflows name nothing but the refs it moved from and
    the target. Then it gives the old release unless the pins prove an older one. Any
    other record is stale or unreadable, and the old release is not known.
    """
    path = root / RECORD
    if not path.exists() and not path.is_symlink():
        return old, set()
    try:
        record = json.loads(path.read_bytes())
        found, ref, moved = record.get("old"), record.get("ref"), record.get("from")
    except (OSError, ValueError, AttributeError):
        found = ref = moved = None
    if (
        not isinstance(found, str)
        or not re.fullmatch(r"\d+\.\d+", found)
        or ref != target
        or not isinstance(moved, list)
        or not all(isinstance(r, str) for r in moved)
        or not named <= set(moved) | {target}
    ):
        notes.append(f"{RECORD} is not a record of this upgrade to {target}: not used")
        return None, set()
    notes.append(f"{RECORD}, left by a stopped run, names the old release {found}")
    # The record wins over commits, which hide the old release; a tag older than it wins.
    return (found if old is None else min(old, found, key=minor)), set(moved)
