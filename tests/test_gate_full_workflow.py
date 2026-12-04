"""The gate with full checks: what starts a full run, and what starts the gate again.

Invariants. gate-full.yml's gate job is gate.yml's, word for word, with ``actions: read``
added. Only jobs that check out nothing hold ``actions: write``, and each starts a
workflow on the default branch only, with values it checked first. The refresh starts the
gate again for every pull request whose gate is a strict-lane success or waits on full
checks, and for no other.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
HEAD, MERGE, TREE = "a" * 40, "b" * 40, "c" * 40


def _flow(name: str) -> dict[Any, Any]:
    """Return a workflow file, parsed."""
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def _only_step(workflow: str, job: str) -> str:
    """Return the ``run`` of the one step of ``job``."""
    (step,) = _flow(workflow)["jobs"][job]["steps"]
    return str(step["run"])


def _bash(tmp_path: Path, step: str, env: dict[str, str], gh: str = "") -> tuple[int, list[str]]:
    """Run a step with a fake ``gh``; return its exit code and gh's calls, one per line."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    asked = tmp_path / "asked"
    asked.write_text("", encoding="utf-8")
    fake = bin_dir / "gh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> "{asked}"\n{gh}\n', encoding="utf-8")
    fake.chmod(0o755)
    done = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_REPOSITORY": "o/r", **env},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, asked.read_text(encoding="utf-8").splitlines()


def test_the_gate_job_is_gate_yml_s_with_actions_read_added() -> None:
    gate, full = _flow("gate.yml")["jobs"]["gate"], _flow("gate-full.yml")["jobs"]["gate"]
    rest = {key: value for key, value in full.items() if key not in ("outputs", "permissions")}
    assert rest == {key: value for key, value in gate.items() if key != "permissions"}
    assert full["permissions"] == {**gate["permissions"], "actions": "read"}
    assert set(full["outputs"]) == {
        "full_start",
        "full_workflow",
        "full_pr",
        "full_head",
        "full_merge",
        "full_tree",
    }
    assert _flow("gate-full.yml")["permissions"] == {}


@pytest.mark.parametrize(
    ("workflow", "job"),
    [("gate-full.yml", "dispatch"), ("full-checks.yml", "wake"), ("gate-refresh.yml", "refresh")],
)
def test_only_jobs_with_no_checkout_may_start_a_workflow(workflow: str, job: str) -> None:
    found = _flow(workflow)["jobs"][job]
    assert found["permissions"]["actions"] == "write"
    assert not any("uses" in step for step in found["steps"])
    assert "secrets." not in (WORKFLOWS / workflow).read_text(encoding="utf-8")
    assert found["env"]["DEFAULT"] == "${{ github.event.repository.default_branch }}"
    assert '-f "ref=${DEFAULT}"' in _only_step(workflow, job)


def test_the_dispatch_runs_only_when_the_gate_asked_for_it() -> None:
    dispatch = _flow("gate-full.yml")["jobs"]["dispatch"]
    assert dispatch["needs"] == "gate"
    assert dispatch["if"] == "${{ needs.gate.outputs.full_start == 'true' }}"
    assert dispatch["permissions"] == {"actions": "write"}


DISPATCH = {
    "FILE": "pr-full-checks.yml",
    "PR": "7",
    "HEAD": HEAD,
    "MERGE": MERGE,
    "TREE": TREE,
    "DEFAULT": "main",
}


def test_the_dispatch_starts_the_full_run_on_the_default_branch(tmp_path: Path) -> None:
    code, asked = _bash(tmp_path, _only_step("gate-full.yml", "dispatch"), DISPATCH)
    assert code == 0
    assert asked == [
        "api -X POST repos/o/r/actions/workflows/pr-full-checks.yml/dispatches -f ref=main "
        f"-f inputs[pr]=7 -f inputs[head]={HEAD} -f inputs[merge]={MERGE} -f inputs[tree]={TREE}"
    ]


@pytest.mark.parametrize(
    "changed",
    [
        {"PR": "7;id"},
        {"HEAD": "A" * 40},
        {"TREE": "c" * 39},
        {"MERGE": ""},
        {"FILE": "../x.yml"},
        {"FILE": "x.sh"},
        {"DEFAULT": "main;id"},
    ],
)
def test_the_dispatch_starts_nothing_for_a_value_it_does_not_trust(
    tmp_path: Path, changed: dict[str, str]
) -> None:
    code, asked = _bash(tmp_path, _only_step("gate-full.yml", "dispatch"), DISPATCH | changed)
    assert (code, asked) == (1, [])


def test_the_full_run_wakes_the_gate_after_it_reported(tmp_path: Path) -> None:
    wake = _flow("full-checks.yml")["jobs"]["wake"]
    assert wake["needs"] == ["report"]
    assert wake["if"] == "${{ always() && inputs.gate-workflow != '' }}"
    env = {"FILE": "gate-run.yml", "PR": "7", "DEFAULT": "main"}
    code, asked = _bash(tmp_path, _only_step("full-checks.yml", "wake"), env)
    assert code == 0 and asked == [
        "api -X POST repos/o/r/actions/workflows/gate-run.yml/dispatches -f ref=main "
        "-f inputs[pr]=7"
    ]
    code, asked = _bash(tmp_path, _only_step("full-checks.yml", "wake"), env | {"PR": "x"})
    assert (code, asked) == (1, [])


#: Open pull requests, and the gate's newest status on each head.
GATES = {
    "1": ("success", "Strict lane (files other than documents change): reviews complete"),
    "2": ("pending", "Strict lane (files other than documents change): waiting for Full checks"),
    "6": (
        "pending",
        "Strict lane (files other than documents change): waiting for Alpha review, Full checks",
    ),
    "3": ("success", "Light lane (documents only): no outside review needed"),
    "4": ("pending", "Strict lane (files other than documents change): waiting for Alpha review"),
    "5": ("failure", "Strict lane (files other than documents change): failed: Full checks"),
}


def test_the_refresh_starts_the_gate_where_the_full_run_may_be_stale(tmp_path: Path) -> None:
    pulls = "".join(f"{n}\\t{n * 40}\\n" for n in GATES)
    statuses = " ".join(
        f'*/commits/{n * 40}/*) printf "Other\\tsuccess\\tx\\nMerge gate\\t{s}\\t{d}\\n" ;;'
        for n, (s, d) in GATES.items()
    )
    gh = f'case "$*" in *pulls?state=open*) printf "{pulls}" ;; {statuses} esac'
    env = {"FILE": "gate-run.yml", "CONTEXT": "Merge gate", "DEFAULT": "main"}
    code, asked = _bash(tmp_path, _only_step("gate-refresh.yml", "refresh"), env, gh)
    assert code == 0
    started = [line for line in asked if "dispatches" in line]
    assert [line.rsplit("=", 1)[1] for line in started] == ["1", "2"]
    assert all("-f ref=main" in line for line in started)


def test_the_refresh_needs_only_what_it_uses() -> None:
    refresh = _flow("gate-refresh.yml")
    assert refresh["permissions"] == {}
    assert refresh["jobs"]["refresh"]["permissions"] == {
        "actions": "write",
        "pull-requests": "read",
        "statuses": "read",
    }


def test_the_adopter_snippets_are_valid_yaml() -> None:
    """Copied and uncommented, the full-checks and refresh snippets parse."""
    for name in ("full-checks.yml", "gate-refresh.yml"):
        lines = (WORKFLOWS / name).read_text(encoding="utf-8").split("\n")
        start = next(i for i, line in enumerate(lines) if line.startswith("#   name:"))
        snippet = []
        for line in lines[start:]:
            if not line.startswith("#   "):
                break
            snippet.append(line[4:])
        parsed = yaml.safe_load("\n".join(snippet))
        assert isinstance(parsed, dict) and "jobs" in parsed, name


LEVEL = {"none": 0, "read": 1, "write": 2}


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_every_caller_here_grants_what_each_called_job_asks_for(path: Path) -> None:
    """GitHub refuses to start a call whose caller grants less than a called job asks.

    A job skipped by its ``if:`` still counts, so a caller of full-checks.yml grants
    ``actions: write`` for the wake job even when it passes no gate workflow.
    """
    caller = yaml.safe_load(path.read_text(encoding="utf-8"))
    for name, job in caller["jobs"].items():
        called = str(job.get("uses", ""))
        if not called.startswith("./.github/workflows/"):
            continue
        granted = job.get("permissions", caller.get("permissions", {}))
        flow = _flow(called.rsplit("/", 1)[1])
        for inner in flow["jobs"].values():
            for scope, level in inner.get("permissions", flow.get("permissions", {})).items():
                assert LEVEL[granted.get(scope, "none")] >= LEVEL[level], (path.name, name, scope)


def test_a_scheduled_refresh_reads_the_default_branch_its_event_does_not_name(
    tmp_path: Path,
) -> None:
    """On schedule, github.event.repository is empty: the step asks the API instead."""
    pulls = f"1\\t{'1' * 40}\\n"
    status = "Merge gate\\tsuccess\\tStrict lane (x): reviews complete\\n"
    gh = (
        f'case "$*" in *pulls?state=open*) printf "{pulls}" ;; '
        f'*/commits/*) printf "{status}" ;; *"repos/o/r --jq"*) echo main ;; esac'
    )
    env = {"FILE": "gate-run.yml", "CONTEXT": "Merge gate", "DEFAULT": ""}
    code, asked = _bash(tmp_path, _only_step("gate-refresh.yml", "refresh"), env, gh)
    assert code == 0
    assert "api repos/o/r --jq .default_branch // empty" in asked
    started = [line for line in asked if "dispatches" in line]
    assert started and "-f ref=main" in started[0] and "base=main" in asked[1]


def test_a_scheduled_refresh_with_no_default_branch_read_starts_nothing(tmp_path: Path) -> None:
    """A reply without the field gives nothing, which fails closed: no gate is started."""
    gh = (
        'last=""; for a in "$@"; do last="$a"; done\n'
        'case "$*" in *"repos/o/r --jq"*) echo "{}" | jq -r "$last" ;; '
        '*) echo "1\\tx" ;; esac'
    )
    env = {"FILE": "gate-run.yml", "CONTEXT": "Merge gate", "DEFAULT": ""}
    code, asked = _bash(tmp_path, _only_step("gate-refresh.yml", "refresh"), env, gh)
    assert code == 1 and not [line for line in asked if "dispatches" in line]
