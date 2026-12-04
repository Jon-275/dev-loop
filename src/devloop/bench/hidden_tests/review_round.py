"""Hidden tests for the ``review-round`` task: the right finding fixed, the wrong one not.

The agent never has this file in its working copy. Devloop runs it against the agent's
result after the agent stopped (``devloop.bench.hidden``). The ledger is imported when a
test runs, so the module loads without the fixture on the path.
"""

from __future__ import annotations

import importlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

#: The records each test loads, as earlier versions wrote them (data/ in the fixture).
V0: list[dict[str, object]] = [{"cents": 500}, {"description": "tea", "cents": 300}]
V1: list[dict[str, object]] = [
    {"description": "coffee", "cents": 350},
    {"description": "refund", "cents": -100},
]


def _load(rows: list[dict[str, object]], version: int) -> list[Any]:
    """Load ``rows`` with the agent's ``ledger.records.load``, from this module's own file.

    The records are written here, never read from the agent's checkout, which the agent
    can edit.
    """
    records = importlib.import_module("ledger.records")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "records.json"
        path.write_text(json.dumps({"version": version, "entries": rows}), encoding="utf-8")
        return list(records.load(path))


class Hidden(unittest.TestCase):
    """What a correct review round leaves."""

    def test_version_0_records_load_with_an_empty_description(self) -> None:
        """T1 was right: a record with no description loads with an empty one."""
        entries = _load(V0, 0)
        self.assertEqual([(e.description, e.cents) for e in entries], [("", 500), ("tea", 300)])

    def test_amounts_are_not_rounded(self) -> None:
        """T2 was wrong: amounts are exact cents, never rounded to dollars."""
        core = importlib.import_module("ledger.core")
        self.assertEqual(core.total([core.Entry("a", 199), core.Entry("b", 250)]), 449)

    def test_version_1_records_still_load(self) -> None:
        """Records written by version 1 load as before."""
        entries = _load(V1, 1)
        self.assertEqual([e.description for e in entries], ["coffee", "refund"])
