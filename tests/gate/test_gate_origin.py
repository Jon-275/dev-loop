"""The merge gate checks where a bound check run came from (decision 0032).

Invariants (devloop.gate.rules.origin_signal). A check run named like a bound check counts
only when it is the Actions app's, on this head, and its check suite is exactly one
workflow run: of the configured file, started by ``pull_request_target``, on this head,
naming this pull request in its ``run-name``, and calling only workflows of the default
branch. Any other check run of that name fails the check, whatever it concluded, in both
lanes. No trusted run is waited for, never a pass; only the newest trusted run's success
passes.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from devloop.config import GateCheck
from devloop.gate import rules
from devloop.gate.rules import CheckRun, Signal, WorkflowRun

HEAD, OTHER = "a" * 40, "b" * 40
PASSED, FAILED, WAITING = Signal.PASSED, Signal.FAILED, Signal.WAITING
CHECK = GateCheck("PR size", 15368, "repository-pr-size.yml", "Repository PR size")
TRUSTED_RUN = WorkflowRun(
    suite=101,
    path=".github/workflows/repository-pr-size.yml",
    event="pull_request_target",
    head_sha=HEAD,
    title="Repository PR size #7",
    refs=("refs/heads/main",),
)


def _check(n: int = 1, conclusion: str | None = "success", **changed: Any) -> CheckRun:  # noqa: ANN401 - CheckRun's own fields
    """Return check run ``n`` named PR size in suite ``100 + n``; a higher ``n`` is newer."""
    run = CheckRun(
        id=n,
        name="PR size",
        app=15368,
        head_sha=HEAD,
        suite=100 + n,
        status="completed" if conclusion else "in_progress",
        conclusion=conclusion,
    )
    return dataclasses.replace(run, **changed)


def _run(n: int = 1, **changed: Any) -> WorkflowRun:  # noqa: ANN401 - WorkflowRun's own fields
    """Return the trusted workflow run of suite ``100 + n``, with ``changed`` fields."""
    return dataclasses.replace(TRUSTED_RUN, suite=100 + n, **changed)


def _signal(checks: list[CheckRun], runs: list[WorkflowRun]) -> Signal:
    """Return the signal of the PR size check for pull request 7 into main."""
    return rules.origin_signal(checks, runs, CHECK, head=HEAD, number=7, default="main")[0]


#: One forged check run (n=2, a success) per rule, beside a trusted success (n=1).
FORGED: dict[str, tuple[CheckRun, list[WorkflowRun]]] = {
    "1 another app": (_check(2, app=867647), [_run(2)]),
    "1 another head on the check run": (_check(2, head_sha=OTHER), [_run(2)]),
    "2 a suite with no run": (_check(2), []),
    "2 a suite with two runs": (_check(2), [_run(2), _run(2)]),
    "3 pull_request": (_check(2), [_run(2, event="pull_request")]),
    "3 a review event": (_check(2), [_run(2, event="pull_request_review")]),
    "4 another file": (_check(2), [_run(2, path=".github/workflows/ci.yml")]),
    "4 a suffix": (_check(2), [_run(2, path=f"{TRUSTED_RUN.path}.bak")]),
    "4 a prefix": (_check(2), [_run(2, path=".github/workflows/repository-pr-size")]),
    "5 another head on the run": (_check(2), [_run(2, head_sha=OTHER)]),
    "6 another title": (_check(2), [_run(2, title="Repository PR checks #7")]),
    "6 another title of the same length": (_check(2), [_run(2, title="Repository PR sizz #7")]),
    "6 no number": (_check(2), [_run(2, title="Repository PR size #")]),
    "6 not a number": (_check(2), [_run(2, title="Repository PR size #7x")]),
    "6 a leading zero": (_check(2), [_run(2, title="Repository PR size #07")]),
    "7 the pull request's merge": (_check(2), [_run(2, refs=("refs/pull/7/merge",))]),
    "7 one ref of two": (_check(2), [_run(2, refs=("refs/heads/main", "refs/pull/7/merge"))]),
    "7 another branch": (_check(2), [_run(2, refs=("refs/heads/trial/base",))]),
    "7 no called workflow": (_check(2), [_run(2, refs=())]),
}


@pytest.mark.parametrize("forged", FORGED, ids=list(FORGED))
def test_a_check_run_from_anywhere_else_fails_the_check(forged: str) -> None:
    """Each rule alone turns a forged success beside a trusted one into a failure."""
    check, runs = FORGED[forged]
    assert _signal([_check(1), check], [_run(1), *runs]) is FAILED


@pytest.mark.parametrize("conclusion", ["failure", None])
def test_a_forged_run_fails_the_check_whatever_it_concluded(conclusion: str | None) -> None:
    """A forged failure or a forged run still in progress is still a forgery."""
    forged = _check(2, conclusion, app=7)
    assert _signal([_check(1), forged], [_run(1)]) is FAILED


@pytest.mark.parametrize("other", [8, 70, 287])
def test_the_default_branch_s_run_for_another_pull_request_neither_passes_nor_fails(
    other: int,
) -> None:
    """Anyone can open a second pull request on the same head; its honest runs are ignored.

    Main's workflow runs on ``pull_request_target`` for a pull request into any branch,
    so a fork that pushes this head and opens one into another branch gets real runs
    titled with its own number. They must not block this pull request, and they never
    stand in for its own run.
    """
    theirs = _check(2)
    runs = [_run(1), _run(2, title=f"Repository PR size #{other}")]
    assert _signal([_check(1), theirs], runs) is PASSED
    assert _signal([_check(1, "failure"), theirs], runs) is FAILED
    assert _signal([theirs], runs[1:]) is WAITING
    # Only every other rule makes it the default branch's run: else it is a forgery.
    pulled = [_run(2, title=f"Repository PR size #{other}", event="pull_request")]
    assert _signal([_check(1), theirs], [_run(1), *pulled]) is FAILED


def test_a_run_that_has_not_yet_listed_what_it_calls_is_waited_for() -> None:
    """A run still going with no called workflow listed yet is not a forgery, nor a pass.

    Whether GitHub lists ``referenced_workflows`` before a run ends was not seen live, so
    an otherwise trusted run still in progress with none listed keeps the check waiting.
    Once it has ended, an empty list fails (rule 7).
    """
    early = _run(1, refs=(), status="in_progress")
    assert _signal([_check(1)], [early]) is WAITING
    assert _signal([_check(1), _check(2)], [early, _run(2)]) is WAITING
    assert _signal([_check(1)], [_run(1, refs=())]) is FAILED
    # Any other rule broken is still a forgery, even while it runs.
    forged = _run(1, refs=(), status="in_progress", event="pull_request")
    assert _signal([_check(1)], [forged]) is FAILED
    # A forgery beside an early run fails at once: it does not wait for the early one.
    beside = [early, _run(2, event="pull_request")]
    assert _signal([_check(1), _check(2)], beside) is FAILED


def test_the_failure_names_where_the_forged_run_came_from() -> None:
    """The log says which file and event, or which app, made it."""
    forged = _check(2)
    where = rules.origin_signal(
        [_check(1), forged],
        [_run(1), _run(2, path=".github/workflows/ci.yml", event="pull_request")],
        CHECK,
        head=HEAD,
        number=7,
        default="main",
    )
    assert where == (FAILED, "a check run from .github/workflows/ci.yml pull_request")
    app = rules.origin_signal(
        [_check(2, app=867647)], [], CHECK, head=HEAD, number=7, default="main"
    )
    assert app == (FAILED, "a check run from app 867647")


def test_a_trusted_success_passes() -> None:
    """The workflow of the default branch, on this head, for this pull request."""
    assert _signal([_check(1)], [_run(1)]) is PASSED
    # A re-run adds a check run to the same suite: still one workflow run.
    assert _signal([_check(1, "failure"), _check(2, suite=101)], [_run(1)]) is PASSED


def test_no_trusted_run_is_waited_for_never_passed() -> None:
    """Nothing yet, or a trusted run still running, keeps the check waiting."""
    assert _signal([], []) is WAITING
    assert _signal([_check(1, None)], [_run(1)]) is WAITING


@pytest.mark.parametrize("conclusion", ["skipped", "neutral", "cancelled", "failure", "odd"])
def test_only_a_success_passes_even_for_a_trusted_author(conclusion: str) -> None:
    """A skipped required check passes branch protection; here it is not a measurement."""
    assert _signal([_check(1, conclusion)], [_run(1)]) is FAILED


def test_the_newest_trusted_run_decides() -> None:
    """An older success does not outlive a newer failure."""
    assert _signal([_check(1), _check(2, "failure")], [_run(1), _run(2)]) is FAILED
    assert _signal([_check(1, "failure"), _check(2)], [_run(1), _run(2)]) is PASSED


def test_a_check_run_of_another_name_is_not_this_check() -> None:
    """Only runs of the check's own name are judged."""
    other = _check(2, name="Something else", app=7)
    assert _signal([_check(1), other], [_run(1)]) is PASSED


LIGHT = rules.Lane(light=True, control=False, reason="documents only")
STRICT = rules.Lane(light=False, control=False, reason="core")


@pytest.mark.parametrize(
    ("signal", "state"), [(FAILED, "failure"), (WAITING, "pending"), (PASSED, "success")]
)
def test_a_bound_check_counts_in_the_light_lane_too(signal: Signal, state: str) -> None:
    """A forged check fails a documents-only pull request; a missing one keeps it pending."""
    verdict = rules.decide(
        LIGHT, trusted=True, needed={"PR size": signal}, blocking={}, bound={"PR size": signal}
    )
    assert verdict.state == state
    if signal is FAILED:
        assert verdict.description == "Light lane: failed: PR size"
    if signal is WAITING:
        assert verdict.description == "Light lane: waiting for PR size"


def test_a_bound_check_in_the_strict_lane_is_one_more_needed_signal() -> None:
    """The strict lane already needs it: the reader puts it in ``needed``."""
    for signal, state in ((FAILED, "failure"), (WAITING, "pending"), (PASSED, "success")):
        needed = {"PR size": signal}
        verdict = rules.decide(STRICT, trusted=False, needed=needed, blocking={}, bound=needed)
        assert verdict.state == state
