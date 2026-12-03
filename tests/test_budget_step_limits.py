"""A short job's budget fits the step it runs in, as the workflow's YAML sets it.

The numbers are the owner's (decision 0012). The limits are read from the workflows, so
neither can change without the other: a budget longer than its step would be cut off
by the runner before the run could say that it could not check.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from devloop import github_client as hc
from devloop.review import github as gh

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"

#: The workflow, the command its step runs, and whether the run posts a closing status.
SHORT_JOBS = [
    ("gate.yml", "devloop gate ", True),
    ("labels.yml", "devloop labels", True),
    ("council.yml", "devloop council report --post", True),
    ("base.yml", "devloop base ", True),
    ("settings-check.yml", "devloop doctor --repo", False),
]


def _steps(name: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return every (job, step) of one workflow."""
    workflow = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return [(job, step) for job in workflow["jobs"].values() for step in job["steps"]]


def _after(job: dict[str, Any], step: dict[str, Any]) -> int:
    """Return the minutes the steps after ``step`` need: their own limit, or one each."""
    later = job["steps"][job["steps"].index(step) + 1 :]
    return sum(int(one.get("timeout-minutes", 1)) for one in later)


def _step(name: str, command: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the one step of a workflow that runs ``command``, with its job."""
    found = [(job, step) for job, step in _steps(name) if command in str(step.get("run", ""))]
    assert len(found) == 1, f"{name}: {len(found)} steps run {command!r}"
    return found[0]


@pytest.mark.parametrize(("name", "command", "closes"), SHORT_JOBS)
def test_a_short_jobs_budget_fits_its_step(name: str, command: str, closes: bool) -> None:
    job, step = _step(name, command)
    limit = step.get("timeout-minutes")
    assert type(limit) is int, f"{name}: the step that runs {command!r} has no time limit"
    # The step's limit fires first and leaves the job time for the steps after it (the
    # one that reports a run that could not check): a job limit at or under it would
    # cancel the job, and those steps, first.
    assert limit + _after(job, step) < job["timeout-minutes"]
    budget = gh.job_budget()
    most = budget.work.seconds + (budget.closing.seconds if closes else 0)
    # Each further call on the reserve may add one attempt: the council's read of the
    # standing verdict, the base check's second mark.
    most += hc.TIMEOUT_SECONDS if closes else 0
    assert most <= limit * 60
    assert limit * 60 == 300  # the step the owner's numbers were chosen for


def test_the_metrics_run_fits_its_job() -> None:
    job, _ = _step("metrics.yml", "devloop metrics")
    assert gh.Budget().seconds <= job["timeout-minutes"] * 60
