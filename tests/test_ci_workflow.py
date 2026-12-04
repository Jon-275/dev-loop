"""dev-loop's own CI: fewer runner slots and faster steps, with the same required checks.

What must hold: every required check ci.yml produces keeps its name and runs on every
event (never skipped into success); the folded hygiene job runs what the shared
``pr-validation.yml`` runs; no job restores or saves a cache; and the tests run in
parallel.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
#: The required checks this workflow produces (branch protection on main names them).
REQUIRED = {"check": "check", "hygiene": "hygiene / devloop doctor"}
PR_ONLY = "${{ github.event_name == 'pull_request' }}"


def _load(name: str) -> dict[Any, Any]:
    """Return a workflow file, parsed."""
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def _runs(job: dict[str, Any]) -> list[str]:
    """Return the ``run`` text of each step of ``job`` that has one."""
    return [str(step["run"]).strip() for step in job["steps"] if "run" in step]


def _uses(job: dict[str, Any], action: str) -> list[dict[str, Any]]:
    """Return the steps of ``job`` that use ``action`` (any version)."""
    return [
        step for step in job.get("steps", []) if str(step.get("uses", "")).startswith(f"{action}@")
    ]


def test_every_required_check_keeps_its_name_and_runs_on_every_event() -> None:
    """A job with an ``if:`` can be skipped, and a skipped job is a success (rule 11)."""
    jobs = _load("ci.yml")["jobs"]
    for job_id, name in REQUIRED.items():
        assert jobs[job_id].get("name", job_id) == name
        assert "if" not in jobs[job_id], job_id
    names = [job.get("name", job_id) for job_id, job in jobs.items()]
    assert len(names) == len(set(names))  # no second job can report a required name


def test_the_folded_hygiene_job_runs_what_the_shared_workflow_runs() -> None:
    """The documents-only answer, the layout check and the changelog, with the same flags.

    One job, the required one: an invalid changelog fragment blocks the merge (the
    owner's answer of 2026-12-03, "Fold it in (Recommended)").
    """
    shared = _load("pr-validation.yml")["jobs"]
    jobs = _load("ci.yml")["jobs"]
    want = [
        f".venv/bin/{run}"
        for name in ("changes", "doctor", "changelog")
        for run in _runs(shared[name])
        if run.startswith("devloop ")
    ]
    hygiene = jobs["hygiene"]
    assert [run for run in _runs(hygiene) if run.startswith(".venv/bin/devloop")] == want
    assert hygiene["outputs"] == shared["changes"]["outputs"]
    assert hygiene["steps"][0]["with"]["fetch-depth"] == 2  # HEAD^1 is the base
    (doctor,) = [step for step in hygiene["steps"] if "doctor" in str(step.get("run"))]
    (changelog,) = [step for step in hygiene["steps"] if "changelog" in str(step.get("run"))]
    # Each runs whatever the step before did, so one push shows every verdict.
    assert doctor["if"] == "${{ !cancelled() }}"
    assert changelog["if"] == "${{ !cancelled() && github.event_name == 'pull_request' }}"
    assert set(jobs) == {"check", "hygiene", "main-health"}  # one slot for all three


def test_the_tests_run_in_parallel_with_work_stealing() -> None:
    check = _load("ci.yml")["jobs"]["check"]
    assert ".venv/bin/python -m pytest -n auto --dist worksteal" in _runs(check)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any(dep.startswith("pytest-xdist") for dep in project["dependency-groups"]["dev"])
    assert 'name = "pytest-xdist"' in (ROOT / "uv.lock").read_text(encoding="utf-8")


def test_no_job_restores_or_saves_a_cache() -> None:
    """No job restores or saves a cache.

    A full run puts pull request code on the default branch, where it could write a cache
    through the runner's credential: a run that restored one could be misled.
    """
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "actions/cache" not in text
    for job_id, job in _load("ci.yml")["jobs"].items():
        for step in _uses(job, "astral-sh/setup-uv"):
            assert step["with"]["enable-cache"] is False, job_id
