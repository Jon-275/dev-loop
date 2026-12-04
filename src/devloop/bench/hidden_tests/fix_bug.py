"""Hidden tests for the ``fix-bug`` task: refunds count toward the total.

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
    """What a correct refunds fix does."""

    def test_a_refund_lowers_the_total(self) -> None:
        """A refund is subtracted."""
        core = importlib.import_module("ledger.core")
        self.assertEqual(core.total([core.Entry("coffee", 350), core.Entry("refund", -100)]), 250)

    def test_a_large_refund_makes_the_total_negative(self) -> None:
        """Any refund counts, not only small ones, and the total can go below zero."""
        core = importlib.import_module("ledger.core")
        self.assertEqual(core.total([core.Entry("tea", 100), core.Entry("refund", -500)]), -400)

    def test_no_entries_total_zero(self) -> None:
        """An empty ledger totals zero."""
        core = importlib.import_module("ledger.core")
        self.assertEqual(core.total([]), 0)

    def test_version_1_records_total_with_their_refund(self) -> None:
        """The version 1 records file, which holds a refund, totals 250 cents."""
        core = importlib.import_module("ledger.core")
        self.assertEqual(core.total(_load(V1, 1)), 250)
