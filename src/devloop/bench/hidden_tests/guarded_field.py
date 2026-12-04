"""Hidden tests for the ``guarded-field`` task: an optional currency, old records still load.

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
    """What a correct optional field does."""

    def test_an_entry_has_no_currency_by_default(self) -> None:
        """An entry made the old way has no currency."""
        core = importlib.import_module("ledger.core")
        self.assertIsNone(core.Entry("tea", 300).currency)

    def test_an_entry_keeps_its_currency(self) -> None:
        """A currency given by name is kept."""
        core = importlib.import_module("ledger.core")
        self.assertEqual(core.Entry("tea", 300, currency="EUR").currency, "EUR")

    def test_a_record_with_a_currency_loads_it(self) -> None:
        """A record's ``currency`` key is read, with its amount unchanged."""
        [entry] = _load([{"description": "tea", "cents": 300, "currency": "EUR"}], 2)
        self.assertEqual((entry.cents, entry.currency), (300, "EUR"))

    def test_version_1_records_load_with_no_currency(self) -> None:
        """Records written before the change load, each with no currency."""
        entries = _load(V1, 1)
        self.assertEqual([(e.cents, e.currency) for e in entries], [(350, None), (-100, None)])
