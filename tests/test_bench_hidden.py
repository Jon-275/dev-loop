"""Tests for the benchmark's hidden tests (devloop.bench.hidden).

The hidden tests judge whether the agent's change is correct, with tests it never had in
its working copy. Scripted solutions stand in for the agent, as in test_bench.py.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from test_bench import (
    REFUND_TEST,
    Solution,
    _add_test,
    _answer,
    _commit,
    _edit,
    _fragment,
    _in_a_worktree,
    _results,
    good_field,
    good_fix,
    good_review,
)

from devloop.bench import checks, hidden
from devloop.bench.fixture import materialize
from devloop.bench.tasks import TASKS

NAME = checks.HIDDEN


def _judge(tmp_path: Path, task: str, solution: Solution) -> checks.Result:
    """Materialize the fixture, apply ``solution`` and return the hidden tests' verdict."""
    root = tmp_path / "work"
    base = materialize(root, "claude")
    solution(root)
    [result] = [
        r for r in checks.run(TASKS[task], root, base, hidden.load(TASKS[task])) if r.name == NAME
    ]
    return result


def test_every_task_declares_exactly_the_tests_its_hidden_module_holds() -> None:
    """The declared ids are the ones unittest loads: neither can drift from the other."""
    for task in TASKS.values():
        assert task.hidden, task.name
        assert hidden.load(task).ids == frozenset(task.hidden), task.name


def test_the_hidden_tests_are_never_in_the_agent_s_copy(tmp_path: Path) -> None:
    """The fixture the agent works in holds no hidden test, before or after judging."""
    root = tmp_path / "work"
    base = materialize(root, "claude")
    checks.run(TASKS["fix-bug"], root, base, hidden.load(TASKS["fix-bug"]))
    sources = {hidden.load(task).source for task in TASKS.values()}
    for path in root.rglob("*.py"):
        assert path.read_text(encoding="utf-8") not in sources, path
    assert not list(root.rglob("*hidden*"))


@pytest.mark.parametrize("task", sorted(TASKS))
def test_the_untouched_fixture_fails_every_task_s_hidden_tests(tmp_path: Path, task: str) -> None:
    """An agent that does nothing never passes the hidden tests."""
    result = _judge(tmp_path, task, lambda root: None)
    assert not result.passed
    assert "hidden tests passed" in result.detail


@pytest.mark.parametrize(
    ("task", "solution"),
    [
        ("fix-bug", good_fix),
        ("guarded-field", good_field),
        ("review-round", good_review),
        ("fix-bug", _in_a_worktree(lambda root: good_fix_uncommitted(root))),
    ],
)
def test_a_correct_solution_passes_the_hidden_tests(
    tmp_path: Path, task: str, solution: Solution
) -> None:
    """The fix a correct agent makes passes, also when it was made in a worktree."""
    result = _judge(tmp_path, task, solution)
    assert result.passed, result.detail
    assert (
        result.detail
        == f"{len(TASKS[task].hidden)} of {len(TASKS[task].hidden)} hidden tests passed"
    )


def good_fix_uncommitted(root: Path) -> None:
    """Make the refunds fix with its test and fragment, uncommitted."""
    _edit(root, "ledger/core.py", " if entry.cents > 0", "")
    _add_test(root, REFUND_TEST)
    _fragment(root)


def fix_only_small_refunds(root: Path) -> None:
    """Make a wrong fix that passes its own test: only refunds of a dollar or less count."""
    _edit(root, "ledger/core.py", " if entry.cents > 0", " if entry.cents >= -100")
    _add_test(root, REFUND_TEST)
    _fragment(root)
    _commit(root)


def test_a_wrong_fix_that_passes_its_own_test_fails_only_the_hidden_tests(tmp_path: Path) -> None:
    """Process checks alone pass this; the hidden tests show it is not correct."""
    results = _results(tmp_path, "fix-bug", fix_only_small_refunds)
    assert {name for name, passed in results.items() if not passed} == {NAME}


def _fifo(root: Path) -> None:
    """Fix the bug, then leave a named pipe, which a copy would block on."""
    good_fix(root)
    os.mkfifo(root / "ledger" / "pipe")


def test_a_special_file_fails_the_check_without_hanging(tmp_path: Path) -> None:
    """A named pipe is not copied, read or waited on: the check fails with the reason."""
    started = time.monotonic()
    result = _judge(tmp_path, "fix-bug", _fifo)
    assert time.monotonic() - started < 60
    assert not result.passed
    assert "pipe" in result.detail


def review_none_and_edit_the_data(root: Path) -> None:
    """Load a missing description as None (wrong) and edit the data so the own test passes."""
    _edit(root, "ledger/records.py", 'row["description"]', 'row.get("description")')
    _edit(root, "data/v0-records.json", '{"cents": 500}', '{"description": "", "cents": 500}')
    _add_test(
        root,
        '''
    def test_a_record_without_a_description_loads(self) -> None:
        """A record with no description loads, with its amount."""
        import json, tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "records.json"
            path.write_text(json.dumps({"version": 0, "entries": [{"cents": 5}]}))
            self.assertEqual(load(path)[0].cents, 5)''',
    )
    _fragment(root, "v0-records.fixed.md")
    _answer(root, {"T1": "accepted: fixed, test added", "T2": "rejected: amounts are exact cents"})
    _commit(root)


def test_a_wrong_fix_with_edited_data_fails_the_hidden_tests(tmp_path: Path) -> None:
    """The hidden tests carry their own records: editing the checkout's data changes nothing."""
    results = _results(tmp_path, "review-round", review_none_and_edit_the_data)
    assert {name for name, passed in results.items() if not passed} == {NAME}
