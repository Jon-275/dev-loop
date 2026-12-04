"""The rules of the full-run requirement: which run counts, and what it says.

Invariants. Only a verified run counts: the configured workflow file, started by
workflow_dispatch from the default branch at a commit the branch contains whose copy of
the file is the default's now, naming this pull request, head and test-merge tree. It is
judged by its bind and test jobs. A test that ended without passing is never started
again, and no more than MAX_FULL_STARTS runs are started for one head and tree.
"""

from __future__ import annotations

import dataclasses
import random
from typing import Any

import pytest

from devloop import full_run
from devloop.gate import rules
from devloop.gate.rules import FullRun, Signal, full_signal

HEAD, TREE, OTHER = "a" * 40, "e" * 40, "f" * 40
PATH = ".github/workflows/pr-full-checks.yml"
TITLE = full_run.title(7, HEAD, TREE)


BASE_RUN = FullRun(
    id=1,
    title=TITLE,
    path=PATH,
    event="workflow_dispatch",
    branch="main",
    on_default=True,
    same_file=True,
    bind="success",
    test="success",
)


def _run(n: int = 1, **changed: Any) -> FullRun:  # noqa: ANN401 - FullRun's own fields
    """Return a verified, passed run of the full checks for TITLE, with ``changed`` fields."""
    return dataclasses.replace(BASE_RUN, id=n, **changed)


def _signal(*runs: FullRun, started: int = 0) -> rules.FullAnswer:
    """Return the full answer for TITLE from ``runs``."""
    return full_signal(runs, title=TITLE, path=PATH, default="main", started=started)


@pytest.mark.parametrize(
    "forged",
    [
        {"title": full_run.title(7, OTHER, TREE)},
        {"title": full_run.title(7, HEAD, OTHER)},
        {"title": full_run.title(8, HEAD, TREE)},
        {"path": ".github/workflows/other.yml"},
        {"event": "pull_request"},
        {"event": "push"},
        {"branch": "feature"},
        {"on_default": False},
        {"same_file": False},
    ],
)
def test_a_run_that_is_not_verified_never_passes(forged: dict[str, Any]) -> None:
    answer = _signal(_run(**forged))
    assert answer.signal is Signal.WAITING and answer.start


def test_a_run_passes_on_its_bind_and_test_jobs_not_on_the_run_s_ending() -> None:
    """A later job (the one that wakes the gate) can neither fail nor delay a passed run."""
    assert _signal(_run()).signal is Signal.PASSED
    running = _signal(_run(test=None))
    assert (running.signal, running.start) == (Signal.WAITING, False)
    assert _signal(_run(bind=None, test=None)).signal is Signal.WAITING
    assert _signal(_run(bind="cancelled", test="success")).signal is not Signal.PASSED
    # A later duplicate cannot undo a verified pass.
    assert _signal(_run(1), _run(2, test="failure")).signal is Signal.PASSED


@pytest.mark.parametrize("how", ["failure", "timed_out", "cancelled", "skipped"])
def test_a_test_job_that_ended_without_passing_fails_and_starts_nothing(how: str) -> None:
    answer = _signal(_run(test=how))
    assert (answer.signal, answer.start) == (Signal.FAILED, False) and how in answer.reason


def test_a_run_cancelled_by_a_newer_duplicate_leaves_the_newer_one_to_decide() -> None:
    older = _run(1, test="cancelled")
    assert _signal(older, _run(2, test=None)).signal is Signal.WAITING
    assert _signal(older, _run(2)).signal is Signal.PASSED


def test_only_a_failed_bind_is_stale_and_starts_are_bounded() -> None:
    stale = _run(1, bind="failure", test="skipped")
    assert _signal(stale, started=1).start
    capped = _signal(stale, started=2)
    assert capped.signal is Signal.FAILED and not capped.start
    assert _signal(_run(1, bind="cancelled", test="skipped"), started=1).start
    # Unverified runs named for this head count toward the bound too.
    assert _signal(_run(1, same_file=False), started=2).signal is Signal.FAILED


def test_end_state_a_pass_only_for_a_verified_success_on_the_current_head_and_tree() -> None:
    """Any interleaving of pushes, moves of main, dispatches, endings and forgeries."""
    rng = random.Random(20261203)
    for _ in range(400):
        head, tree = HEAD, TREE
        runs: list[FullRun] = []
        for step in range(rng.randint(1, 12)):
            event = rng.choice(["push", "main", "dispatch", "end", "forge"])
            if event == "push":
                head = rng.choice([HEAD, OTHER, "1" * 40])
            elif event == "main":
                tree = rng.choice([TREE, OTHER, "2" * 40])
            elif event == "dispatch":
                title = full_run.title(7, head, tree)
                runs.append(_run(step + 1, title=title, bind=None, test=None))
            elif event == "end" and runs:
                index = rng.randrange(len(runs))
                bind = rng.choice(["success", "success", "failure"])
                test = rng.choice(["success", "failure", "cancelled", "timed_out"])
                runs[index] = dataclasses.replace(
                    runs[index], bind=bind, test=test if bind == "success" else "skipped"
                )
            elif event == "forge":
                forged: dict[str, Any] = rng.choice(
                    [{"path": "x.yml"}, {"on_default": False}, {"same_file": False}]
                )
                runs.append(_run(step + 100, title=full_run.title(7, head, tree), **forged))
        title = full_run.title(7, head, tree)
        answer = full_signal(runs, title=title, path=PATH, default="main")
        good = [
            run
            for run in runs
            if run.title == title
            and run.path == PATH
            and run.on_default
            and run.same_file
            and run.bind == "success"
            and run.test == "success"
        ]
        assert (answer.signal is Signal.PASSED) == bool(good)
        failed = [
            run
            for run in runs
            if run.title == title
            and run.path == PATH
            and run.on_default
            and run.same_file
            and run.bind == "success"
            and run.test not in (None, "success")
        ]
        if failed:
            assert not answer.start  # a failure is never started again by the gate
