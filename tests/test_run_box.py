"""Boxes: their ledger events, and the moves the loop makes them through."""

from __future__ import annotations

from pathlib import Path

import pytest
from box_fakes import FakeBox, owner

from devloop.run.box import Boxes, BoxFailed, box_id
from devloop.run.ledger import Ledger, LedgerError

LINE = ["recorded", "prepared", "running", "ended", "exported", "reaped", "destroyed"]


def _states(ledger: Ledger, box: str) -> list[str]:
    """Return every state the ledger records for ``box``, oldest first."""
    return [str(e["state"]) for e in ledger.events() if e["event"] == "box" and e["box"] == box]


def _reaped_first(fake: FakeBox, *boxes: str) -> None:
    """Assert each of ``boxes`` was reaped, then destroyed, by the fake backend."""
    for box in boxes:
        verbs = [verb for verb, name in fake.calls if name == box]
        assert "reap" in verbs and verbs.index("reap") < verbs.index("destroy"), (box, verbs)


def _setup(tmp: Path) -> tuple[Ledger, FakeBox, Boxes, str]:
    """Return a ledger, a fake box over a real clone, the loop's boxes and the given head."""
    _, repo, given = owner(tmp)
    ledger, fake = Ledger(tmp / "ledger.jsonl"), FakeBox(repo)
    return ledger, fake, Boxes(ledger, fake, "clone", print), given


def test_a_box_id_is_one_per_clone_task_number_and_kind() -> None:
    keys = [
        (c, t, n, k) for c in "xy" for t in ("a", None) for n in (1, 2) for k in ("build", "env")
    ]
    ids = {box_id(*key) for key in keys}
    assert len(ids) == len(keys)
    assert all(len(i) <= 80 and i.replace("-", "").isalnum() and i.islower() for i in ids)
    assert box_id("x", "a", 1, "build") == box_id("x", "a", 1, "build")


def test_box_events_are_checked_when_written_and_read(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    assert ledger.boxes() == {}  # a ledger from before boxes still reads
    good: dict[str, object] = {"box": "build-" + "a" * 40, "kind": "build", "state": "recorded"}
    for bad in ({"box": "../x"}, {"kind": "agent"}, {"state": "absent"}, {"n": "1"}, {}):
        with pytest.raises(LedgerError):
            ledger.append("box", "t", **{**good, **bad})  # {}: no session number
    ledger.append("box", "t", n=1, **good)
    ledger.append("box", "t", n=1, **{**good, "kind": "judge"})
    with pytest.raises(LedgerError, match="kind"):
        Ledger(ledger.path).boxes()


def test_a_box_goes_through_every_state_in_order(tmp_path: Path) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    assert _states(Ledger(ledger.path), box) == ["recorded"]  # on disk before prepare
    assert fake.calls == []
    boxes.prepare(box, b"", given, {})
    assert boxes.run(box, ["agent"], 1.0).how == "exited"
    assert boxes.finish(box, 2**20).bundle
    assert _states(ledger, box)[-1] == "reaped"  # B3: the export comes back reaped
    boxes.destroy(box)
    assert _states(ledger, box) == LINE
    assert [verb for verb, _ in fake.calls] == ["prepare", "run", "export", "reap", "destroy"]
    assert boxes.open("t", 1, "build") == box  # the same slot, used again


def test_a_move_out_of_order_is_refused(tmp_path: Path) -> None:
    ledger, fake, boxes, _ = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    with pytest.raises(BoxFailed, match="recorded to running"):
        boxes.run(box, ["agent"], 1.0)
    with pytest.raises(BoxFailed):
        boxes.open("t", 1, "build")
    assert fake.calls == []


@pytest.mark.parametrize("fault", ["error", "oversize", "run", "wide-status"])
def test_a_backend_error_or_an_export_over_its_cap_fails_the_box(
    fault: str, tmp_path: Path
) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, b"", given, {})
    fake.broken = {"run"} if fault == "run" else set()
    with pytest.raises(BoxFailed):
        boxes.run(box, ["agent"], 1.0)
        fake.broken, fake.kind = ({"export"}, "honest") if fault == "error" else (set(), fault)
        boxes.finish(box, 2**20)
    assert _states(ledger, box)[-2:] == ["failed", "destroyed"]  # B4
    assert fake.present() == []
    _reaped_first(fake, box)  # nothing a failed box started outlives it


def test_a_box_that_cannot_be_destroyed_stays_failed_until_a_sweep_can(tmp_path: Path) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, b"", given, {})
    fake.broken = {"run", "destroy"}
    with pytest.raises(BoxFailed):
        boxes.run(box, ["agent"], 1.0)
    assert _states(ledger, box)[-1] == "failed"
    with pytest.raises(BoxFailed, match=box):
        Boxes(Ledger(ledger.path), fake, "clone", print).start()
    fake.broken = set()
    Boxes(Ledger(ledger.path), fake, "clone", print).start()
    assert Ledger(ledger.path).boxes()[box].state == "destroyed"
    assert fake.present() == []


def test_a_start_sweeps_every_box_left_behind_and_names_strays(tmp_path: Path) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    left = boxes.open("t", 1, "build")
    boxes.prepare(box := left, b"", given, {})
    stray = "env-" + "0" * 40
    fake.held[stray] = ""
    warned: list[str] = []
    Boxes(Ledger(ledger.path), fake, "clone", warned.append).start()
    assert _states(Ledger(ledger.path), box)[-2:] == ["failed", "destroyed"]
    assert fake.present() == []
    assert [line for line in warned if stray in line and "not named" in line]
    _reaped_first(fake, box, stray)


def test_a_start_names_a_box_the_ledger_destroyed_but_the_backend_still_holds(
    tmp_path: Path,
) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, b"", given, {})
    fake.broken = {"run", "destroy"}
    with pytest.raises(BoxFailed):
        boxes.run(box, ["agent"], 1.0)
    ledger.append("box", "t", n=1, box=box, kind="build", state="destroyed")
    fake.broken, warned = set(), list[str]()
    Boxes(Ledger(ledger.path), fake, "clone", warned.append).start()
    assert [line for line in warned if box in line and "destroyed again" in line]
    assert fake.present() == []


def test_a_backend_that_cannot_list_its_boxes_stops_the_start(tmp_path: Path) -> None:
    ledger, fake, _, _ = _setup(tmp_path)
    fake.broken = {"present"}
    with pytest.raises(BoxFailed, match="cannot be listed"):
        Boxes(ledger, fake, "clone", print).start()


@pytest.mark.parametrize("isolated", [True, False])
def test_every_start_says_when_boxes_are_not_isolated(isolated: bool, tmp_path: Path) -> None:
    fake, warned = FakeBox(tmp_path), list[str]()
    fake.isolated = isolated
    Boxes(Ledger(tmp_path / "ledger.jsonl"), fake, "clone", warned.append).start()
    assert any("not isolated" in line for line in warned) is not isolated


@pytest.mark.parametrize("state", ["recorded", "running", "exported"])
def test_a_start_destroys_a_named_box_the_backend_no_longer_holds(
    state: str, tmp_path: Path
) -> None:
    ledger, fake, boxes, _ = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    for step in ("prepared", "running", "ended", "exported")[: LINE.index(state)]:
        ledger.append("box", "t", n=1, box=box, kind="build", state=step)
    Boxes(Ledger(ledger.path), fake, "clone", print).start()
    assert _states(Ledger(ledger.path), box)[-2:] == ["failed", "destroyed"]
    _reaped_first(fake, box)
