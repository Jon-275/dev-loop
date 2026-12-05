"""Boxes and imports over random sessions, faults, crashes and hostile bundles: the end state.

Whatever a fake box does (fail, kill the loop before or after its own step, leave a
folder the loop never named, hand back any bundle), after the next start every box the
ledger names is destroyed, only a reaped box's work entered the clone, and only the
task branches and import records changed.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from pathlib import Path

import pytest
from box_fakes import UNPACKED, Crash, FakeBox, owner, run

from devloop.run.box import MOVES, Boxes, BoxFailed
from devloop.run.imports import Caps, Refused, accept
from devloop.run.ledger import Ledger

CAPS = Caps(bundle=2**20, unpacked=UNPACKED)


def _protected(clone: Path) -> str:
    """Hash the clone's settings, hooks, ``info/`` and alternates: none may change."""
    digest = hashlib.sha256()
    git = clone / ".git"
    for path in sorted([git / "config", *(git / "hooks").rglob("*"), *(git / "info").rglob("*")]):
        digest.update(str(path).encode() + (path.read_bytes() if path.is_file() else b"/"))
    digest.update(str((git / "objects" / "info" / "alternates").exists()).encode())
    return digest.hexdigest()


def _refs(clone: Path) -> dict[str, str]:
    """Return every ref in the clone, with its commit."""
    listed = run(clone, "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(line.split(" ") for line in listed.splitlines())


def _start(path: Path, fake: FakeBox, warned: list[str]) -> Boxes:
    """Start the loop again, as after a crash, until its sweep gets through."""
    for _ in range(50):
        boxes = Boxes(Ledger(path), fake, "clone", warned.append)
        try:
            boxes.start()
        except (Crash, BoxFailed):
            continue
        return boxes
    raise AssertionError("the sweep never got through")


def _play(seed: int, tmp: Path) -> Counter[str]:
    """Run random sessions against a faulty, hostile fake box; check the end state.

    Return how often each thing happened, so a test can show the seeds reach them all.
    """
    seen: Counter[str] = Counter()
    rng = random.Random(seed)
    clone, repo, base = owner(tmp)
    protected, refs = _protected(clone), _refs(clone)
    path, warned = tmp / "ledger.jsonl", list[str]()
    fake = FakeBox(repo, rng)
    boxes = _start(path, fake, warned)
    heads: dict[str, str] = {}
    imported: dict[str, str] = {}
    for n in range(1, rng.randint(4, 10)):
        task = rng.choice(("a", "b"))
        given, expect = heads.get(task, base), heads.get(task)
        try:
            box = boxes.open(task, n, "build")
            boxes.prepare(box, b"", given, {})
            boxes.run(box, ["agent"], 60.0)
            out = boxes.finish(box, CAPS.bundle)
            assert Ledger(path).boxes()[box].state == "reaped"  # B3
            if out.bundle is not None:
                honest = fake.exported[box] == "honest"  # I8, judged by the fake's own record
                try:
                    head = accept(clone / ".git", task, n, out.bundle, given, expect, CAPS)
                except Refused:
                    assert not honest, f"an honest bundle was refused in session {n}"
                    seen["refused"] += 1
                else:
                    assert honest, f"a {fake.exported[box]} bundle was accepted in session {n}"
                    seen["accepted"] += 1
                    run(clone, "merge-base", "--is-ancestor", given, head)
                    heads[task] = imported[f"refs/devloop/import/{task}/{n}"] = head
            boxes.destroy(box)
        except (Crash, BoxFailed) as stop:
            seen[type(stop).__name__] += 1
            boxes = _start(path, fake, warned)
    fake.rng = None
    Boxes(Ledger(path), fake, "clone", warned.append).start()

    ledger = Ledger(path)
    assert {s.state for s in ledger.boxes().values()} <= {"destroyed"}  # B2
    assert fake.present() == []
    states: dict[str, str] = {}
    for event in ledger.events():  # B1: every move is a legal one
        if event["event"] == "box":
            box, state = str(event["box"]), str(event["state"])
            assert (states.get(box, "absent"), state) in MOVES, (box, states.get(box), state)
            states[box] = state
    now = _refs(clone)
    assert {r: c for r, c in now.items() if r.startswith("refs/heads/run/")} == {
        f"refs/heads/run/{task}": head for task, head in heads.items()
    }
    assert {r: c for r, c in now.items() if r.startswith("refs/devloop/import/")} == imported
    assert {
        r: c for r, c in now.items() if not r.startswith(("refs/heads/run/", "refs/devloop/"))
    } == refs
    assert _protected(clone) == protected
    seen["stray"] += sum("not named" in line for line in warned)
    return seen


@pytest.mark.parametrize("seed", range(30))
def test_whatever_a_box_does_the_end_state_holds(seed: int, tmp_path: Path) -> None:
    _play(seed, tmp_path)


def test_the_random_runs_reach_every_fault_and_both_verdicts(tmp_path: Path) -> None:
    """A property the seeds never reach proves nothing: they crash, fail, stray and judge."""
    seen: Counter[str] = Counter()
    for seed in range(8):
        (tmp_path / str(seed)).mkdir()
        seen += _play(seed, tmp_path / str(seed))
    assert {"Crash", "BoxFailed", "stray", "accepted", "refused"} <= set(seen), seen
