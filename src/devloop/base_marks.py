"""What a ``Base check`` status says, and whose it is: no reads, no writes.

The record and marks a status ends with (:mod:`devloop.base_record` explains them), the
one parser of that ending (:func:`read`), and the one rule for which pull request a
status belongs to (:func:`ours`). The base check and the merge gate both use them, so
the two cannot disagree on whose a status is.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from devloop.review.model import BOT_LOGIN

CONTEXT = "Base check"
#: A commit as a record names it. GitHub's commit ids are 40 hex characters.
COMMIT = re.compile(r"[0-9a-f]{40}")
_TAIL = re.compile(
    r"(?P<text>.+) \[#(?P<pr>[1-9][0-9]*) (?P<kind>tip|ran|at|none) (?P<tip>[0-9a-f]{40})\]"
)


@dataclass(frozen=True)
class Record:
    """What a ``Base check`` status ends with: the pull request and a base commit.

    ``kind`` is ``tip`` for the record itself and ``ran`` for a mark of a base commit.
    For an ``at`` mark, ``tip`` is not a commit but a digest
    (:func:`devloop.base_record.digest`). ``none`` names no base, only the pull request:
    a status with no record to give (:func:`devloop.base_check.unrecorded`).
    """

    pr: int
    tip: str
    kind: str = "tip"


def read(description: str) -> tuple[str, Record] | None:
    """Return a description's text and its record or mark, or None when it has none.

    None unless the whole description is one line of text and then one record or mark
    as :func:`devloop.base_record.write` writes it.
    """
    found = _TAIL.fullmatch(description)
    if found is None:
        return None
    return found["text"], Record(int(found["pr"]), found["tip"], found["kind"])


def ours(status: Mapping[str, object], number: int) -> Record | None:
    """Return the record or mark of ``status`` when it is pull request ``number``'s.

    It is only when the status is a ``Base check``, the workflow account posted it, and
    its description ends with a record or mark for that number. Anything else is None.
    """
    creator = status.get("creator")
    login = creator.get("login") if isinstance(creator, Mapping) else None
    if status.get("context") != CONTEXT or login != BOT_LOGIN:
        return None
    found = read(str(status.get("description") or ""))
    return found[1] if found is not None and found[1].pr == number else None
