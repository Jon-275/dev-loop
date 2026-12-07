"""dev-loop's own CI: fewer runner slots and faster steps, with the same required checks.

What must hold: every required check ci.yml produces keeps its name and runs on every
event (never skipped into success); the hygiene job runs only ``devloop doctor --check``;
no job restores or saves a cache; and the tests run in parallel.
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


def test_ci_hygiene_runs_only_doctor() -> None:
    """The hygiene job runs only the layout check, on the pull request's own tree.

    The changes and changelog checks run from the default branch in
    ``repository-pr-checks.yml`` (decision 0032); a copy here would let a pull request
    edit the check that judges it, and nothing reads this job's outputs.
    """
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "devloop changes" not in text
    assert "changelog check" not in text
    jobs = _load("ci.yml")["jobs"]
    hygiene = jobs["hygiene"]
    assert [run for run in _runs(hygiene) if "devloop" in run] == [
        ".venv/bin/devloop doctor --check"
    ]
    assert "outputs" not in hygiene
    assert "needs.hygiene.outputs" not in text
    assert set(jobs) == {"check", "hygiene", "main-health"}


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
