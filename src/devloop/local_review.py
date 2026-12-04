"""The note that a local model review ran on a commit, and the lookup the pre-push guard makes.

``devloop review --local`` writes one file per reviewer when its review ran to a
result and a model was asked: ``<git common dir>/devloop/local-reviews/<commit>/<name>``,
shared by every worktree of the clone and never committed. It holds the base, the time
and the number of findings, never a key, a diff or a finding's text. A review that failed,
was refused, was partial or sent nothing writes nothing.

The record is a note that a review ran, not proof: anyone can write the file, and the
guard that reads it only warns.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

RECORDS = Path("devloop") / "local-reviews"
#: How many commits back the guard looks for the last reviewed one.
LOOK_BACK = 50
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def record_dir(common: Path, sha: str) -> Path:
    """Return the folder of ``sha``'s records; refuse anything but a full commit id."""
    if not _SHA.match(sha):
        raise ValueError(f"not a full commit id: {sha!r}")
    return common / RECORDS / sha


def write(common: Path, sha: str, reviewer: str, base: str, findings: int) -> Path:
    """Record that ``reviewer`` reviewed ``sha`` from ``base``; return the file written.

    The file is written whole or not at all (a temporary file, then a rename), so two
    reviewers recording the same commit at once never lose each other's record.
    """
    if not _NAME.match(reviewer):
        raise ValueError(f"not a reviewer name: {reviewer!r}")
    folder = record_dir(common, sha)
    folder.mkdir(parents=True, exist_ok=True)
    body = {"reviewer": reviewer, "base": base, "findings": findings, "time": int(time.time())}
    handle, temporary = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(body, out)
        os.replace(temporary, folder / reviewer)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return folder / reviewer


def reviewed(common: Path, sha: str) -> bool:
    """Return whether any reviewer's record exists for ``sha`` (its contents are not read).

    Only a folder that does not exist means no record. A path that exists but is not a
    folder, or cannot be read, raises ``OSError``: the records were not checked.
    """
    try:
        entries = list(record_dir(common, sha).iterdir())
    except FileNotFoundError:
        return False
    return any(not p.name.startswith(".") for p in entries)


def last_reviewed(common: Path, history: Sequence[str]) -> int | None:
    """Return how many commits back from the first of ``history`` the last review was.

    ``history`` is the pushed commit and then its ancestors, newest first. None when no
    commit in it has a record.
    """
    for back, sha in enumerate(history):
        if reviewed(common, sha):
            return back
    return None
