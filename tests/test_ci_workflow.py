"""dev-loop's own CI: fewer runner slots and faster steps, with the same required checks.

What must hold: every required check ci.yml produces keeps its name and runs on every
event (never skipped into success); the folded hygiene job runs what the shared
``pr-validation.yml`` runs; a push to main restores no cache; and the tests run in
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
    (changelog,) = [step for step in hygiene["steps"] if "changelog" in str(step.get("run"))]
    assert changelog["if"] == PR_ONLY == shared["changelog"]["if"]
    assert set(jobs) == {"check", "hygiene", "main-health"}  # one slot for all three


def test_the_tests_run_in_parallel_with_work_stealing() -> None:
    check = _load("ci.yml")["jobs"]["check"]
    assert ".venv/bin/python -m pytest -n auto --dist worksteal" in _runs(check)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any(dep.startswith("pytest-xdist") for dep in project["dependency-groups"]["dev"])
    assert 'name = "pytest-xdist"' in (ROOT / "uv.lock").read_text(encoding="utf-8")


def test_main_restores_no_cache_and_only_main_saves_one() -> None:
    """A push to main is judged from scratch; a pull request reads what main saved.

    So main's own result never rests on a cache that other code could have written, and
    no pull request saves a cache main would read.
    """
    for job_id, job in _load("ci.yml")["jobs"].items():
        for step in _uses(job, "astral-sh/setup-uv"):
            assert step["with"]["enable-cache"] == PR_ONLY, job_id
    check = _load("ci.yml")["jobs"]["check"]
    (restore,) = _uses(check, "actions/cache/restore")
    (save,) = _uses(check, "actions/cache/save")
    assert restore["if"] == PR_ONLY
    assert save["if"] == "${{ github.event_name == 'push' }}"
    assert not _uses(check, "actions/cache")  # the action that saves wherever it runs
    order = [str(step.get("uses") or step.get("run")) for step in check["steps"]]
    mypy = order.index(".venv/bin/mypy")
    assert order.index(restore["uses"]) < mypy < order.index(save["uses"])


def test_the_type_checker_s_cache_is_keyed_on_what_changes_its_answer() -> None:
    """The lock, the mypy configuration (pyproject.toml), the Python that runs, the commit."""
    check = _load("ci.yml")["jobs"]["check"]
    (restore,) = _uses(check, "actions/cache/restore")
    (save,) = _uses(check, "actions/cache/save")
    prefix = (
        "mypy-${{ steps.python.outputs.version }}-${{ hashFiles('uv.lock', 'pyproject.toml') }}-"
    )
    assert restore["with"] == {
        "path": ".mypy_cache",
        "key": prefix + "${{ github.sha }}",
        "restore-keys": prefix,
    }
    assert save["with"] == {"path": ".mypy_cache", "key": prefix + "${{ github.sha }}"}
    assert any(step.get("id") == "python" for step in check["steps"])
