"""The upgrade's record: trusted only when it is a record of the same upgrade."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from upgrade_helpers import MAJOR, MINOR, NEW, NUMBER, OLD, OLDER, _old

from devloop.config import load_config
from devloop.sync import apply
from devloop.upgrade_record import RECORD, recorded


def _record(root: Path, **fields: object) -> Path:
    (root / RECORD).parent.mkdir(parents=True, exist_ok=True)
    (root / RECORD).write_text(json.dumps(fields), "utf-8")
    return root


def test_no_record_leaves_what_the_pins_say(tmp_path: Path) -> None:
    assert recorded(tmp_path, OLDER, NEW, {OLD}, []) == (OLDER, set())


@pytest.mark.parametrize(
    "fields",
    [
        {"old": "latest", "ref": NEW, "from": [OLD]},  # names no release
        {"old": MINOR, "ref": NEW, "from": ["c" * 40]},  # moved from refs no longer named
        {"old": MINOR, "ref": "d" * 40, "from": [OLD]},  # another run's target
        {"old": MINOR, "ref": NEW},  # names no refs it moved from
    ],
)
def test_a_record_not_of_this_upgrade_leaves_the_old_release_unknown(
    tmp_path: Path, fields: dict[str, object]
) -> None:
    """Never a stale record's release: not judged is never turned into done."""
    notes: list[str] = []
    assert recorded(_record(tmp_path, **fields), None, NEW, {OLD}, notes) == (None, set())
    assert notes and "not used" in notes[0]


def test_a_record_of_this_upgrade_gives_the_old_release(tmp_path: Path) -> None:
    root = _record(tmp_path, old=OLDER, ref=NEW, **{"from": [OLD]})
    assert recorded(root, None, NEW, {OLD, NEW}, []) == (OLDER, {OLD})


def test_pins_that_prove_an_older_release_than_the_record_win(tmp_path: Path) -> None:
    older = f"{MAJOR}.{NUMBER - 2}" if NUMBER >= 2 else "0.0"
    root = _record(tmp_path, old=OLDER, ref=NEW, **{"from": [f"v{older}.0"]})
    assert recorded(root, older, NEW, {f"v{older}.0"}, [])[0] == older


def test_a_record_left_by_a_stop_is_never_committed(tmp_path: Path) -> None:
    """Sync's .devloop/.gitignore names the record, so git ignores it."""
    root = _old(tmp_path)
    apply(root, load_config(root / "devloop.toml"))
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / RECORD).write_text("{}", "utf-8")
    check = ["git", "-C", str(root), "check-ignore", "-q", RECORD]
    assert subprocess.run(check, check=False).returncode == 0
