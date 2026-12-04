"""The full run: what runs with which token, and when it may say "passed".

Invariants. Pull request code runs only in the test job, which holds ``contents: read``
and nothing else: no secret, no OIDC token, no cache. The two jobs that hold a token
(``bind`` reads, ``report`` writes one status) check out nothing. ``Full checks``
success is posted only when the bind and test jobs both passed, on the head bind
verified; a cancelled or stale run posts nothing.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from devloop import full_run

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
HEAD = "a" * 40
MERGE = "b" * 40
TREE = "c" * 40
BASE = "d" * 40


def _flow(name: str) -> dict[Any, Any]:
    """Return a workflow file, parsed."""
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def _on(data: dict[Any, Any]) -> dict[str, Any]:
    """Return a workflow's triggers (YAML 1.1 reads a bare ``on`` as True)."""
    trigger: dict[str, Any] = data["on"] if "on" in data else data[True]
    return trigger


def _step(job: str, name: str) -> str:
    """Return the ``run`` text of the step ``name`` of ``job`` in full-checks.yml."""
    steps = _flow("full-checks.yml")["jobs"][job]["steps"]
    return str(next(step["run"] for step in steps if step.get("name") == name))


def test_only_the_test_job_runs_pull_request_code_and_it_can_write_nothing() -> None:
    flow = _flow("full-checks.yml")
    text = (WORKFLOWS / "full-checks.yml").read_text(encoding="utf-8")
    assert set(_on(flow)) == {"workflow_call"} and flow["permissions"] == {}
    assert "secrets." not in text and "id-token" not in text and "actions/cache" not in text
    jobs = flow["jobs"]
    assert jobs["bind"]["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert jobs["test"]["permissions"] == {"contents": "read"}
    assert jobs["report"]["permissions"] == {
        "actions": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    for name in ("bind", "report"):
        assert not any("uses" in step for step in jobs[name]["steps"]), name  # no checkout
    checkout, setup, run = jobs["test"]["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {
        "ref": "${{ needs.bind.outputs.merge }}",  # only what bind verified
        "persist-credentials": False,
    }
    assert setup["with"]["enable-cache"] is False
    assert run["env"] == {
        "RUN": "${{ inputs.run }}",
        "ACTIONS_RUNTIME_TOKEN": "",
        "ACTIONS_CACHE_URL": "",
        "ACTIONS_RESULTS_URL": "",
    }
    assert jobs["test"]["needs"] == "bind"


def test_the_report_always_runs_after_both_jobs_and_names_both() -> None:
    report = _flow("full-checks.yml")["jobs"]["report"]
    assert report["needs"] == ["bind", "test"] and report["if"] == "${{ always() }}"
    assert report["env"]["HEAD"] == "${{ needs.bind.outputs.head }}"
    assert report["env"]["NEEDS"] == "${{ toJSON(needs) }}"


def test_dev_loop_s_caller_runs_only_on_dispatch_and_names_what_it_tests() -> None:
    caller = _flow("pr-full-checks.yml")
    assert set(_on(caller)) == {"workflow_dispatch"}
    assert set(_on(caller)["workflow_dispatch"]["inputs"]) == {"pr", "head", "merge", "tree"}
    assert caller["run-name"] == full_run.RUN_NAME
    assert caller["permissions"] == {}
    assert caller["concurrency"] == {
        "group": "full-checks-${{ inputs.pr }}-${{ inputs.head }}",
        "cancel-in-progress": True,
    }
    (job,) = caller["jobs"].values()
    assert job["uses"] == "./.github/workflows/full-checks.yml"
    assert job["permissions"] == {
        "actions": "read",
        "contents": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    assert "secrets" not in job
    assert ".venv/bin/python -m pytest" in job["with"]["run"]


def test_a_run_title_names_one_pull_request_head_and_tree() -> None:
    title = full_run.title(7, HEAD, TREE)
    assert full_run.parse(title) == (7, HEAD, TREE)
    for odd in (title + " ", "x" + title, title.replace("a", "A"), title.replace(" 7 ", " 07 ")):
        assert full_run.parse(odd) is None


def _bash(tmp_path: Path, step: str, env: dict[str, str], gh: str) -> tuple[int, str, str, str]:
    """Run a step with a fake ``gh``; return exit code, outputs, gh's calls and stdout."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    asked, output = tmp_path / "asked", tmp_path / "output"
    asked.write_text("", encoding="utf-8")
    output.write_text("", encoding="utf-8")
    fake = bin_dir / "gh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> "{asked}"\n{gh}\n', encoding="utf-8")
    fake.chmod(0o755)
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_OUTPUT": str(output)}
    done = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step],
        env={**base, "GITHUB_REPOSITORY": "o/r", **env},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, output.read_text(), asked.read_text(), done.stdout


BIND_ENV = {"PR": "7", "HEAD": HEAD, "MERGE": MERGE, "TREE": TREE, "DEFAULT_BRANCH": "main"}


def _github(pull: str, commit: str) -> str:
    """Return a fake gh that answers the pull request read and the commit read."""
    pulls = f'*/pulls/*) printf "{pull}\\n" ;;'
    commits = f'*/git/commits/*) printf "{commit}\\n" ;;'
    return f'case "$2" in {pulls} {commits} esac'


GOOD_PULL = f"open\\t{HEAD}\\to/r\\t{MERGE}\\tmain\\ttrue"
GOOD_COMMIT = f"{TREE}\\t2\\t{HEAD}"


def test_bind_passes_on_the_pull_request_as_it_is_and_outputs_only_checked_ids(
    tmp_path: Path,
) -> None:
    step = _step("bind", "Check the run is for the pull request as it is now")
    code, output, asked, _ = _bash(tmp_path, step, BIND_ENV, _github(GOOD_PULL, GOOD_COMMIT))
    assert code == 0 and output == f"head={HEAD}\nmerge={MERGE}\n"
    assert asked.splitlines()[0].startswith("api repos/o/r/pulls/7 --jq")
    assert asked.splitlines()[1].startswith(f"api repos/o/r/git/commits/{MERGE} --jq")


@pytest.mark.parametrize(
    ("pull", "commit"),
    [
        (f"closed\\t{HEAD}\\to/r\\t{MERGE}\\tmain\\ttrue", GOOD_COMMIT),
        (f"open\\t{HEAD}\\tfork/r\\t{MERGE}\\tmain\\ttrue", GOOD_COMMIT),
        (f"open\\t{HEAD}\\to/r\\t{MERGE}\\tdev\\ttrue", GOOD_COMMIT),
        (f"open\\t{BASE}\\to/r\\t{MERGE}\\tmain\\ttrue", GOOD_COMMIT),
        (f"open\\t{HEAD}\\to/r\\t{BASE}\\tmain\\ttrue", GOOD_COMMIT),
        (f"open\\t{HEAD}\\to/r\\t{MERGE}\\tmain\\tnull", GOOD_COMMIT),
        (GOOD_PULL, f"{BASE}\\t2\\t{HEAD}"),
        (GOOD_PULL, f"{TREE}\\t1\\t"),
        (GOOD_PULL, f"{TREE}\\t2\\t{BASE}"),
    ],
    ids=[
        "closed",
        "fork",
        "base",
        "head-moved",
        "merge-moved",
        "not-ready",
        "tree",
        "one",
        "other",
    ],
)
def test_bind_fails_with_no_output_for_anything_else(
    tmp_path: Path, pull: str, commit: str
) -> None:
    step = _step("bind", "Check the run is for the pull request as it is now")
    code, output, _, _ = _bash(tmp_path, step, BIND_ENV, _github(pull, commit))
    assert code == 1 and output == ""


@pytest.mark.parametrize(
    "changed", [{"PR": "7;id"}, {"PR": ""}, {"HEAD": "a" * 39}, {"TREE": "C" * 40}, {"MERGE": ""}]
)
def test_bind_asks_github_nothing_for_inputs_that_are_not_ids(
    tmp_path: Path, changed: dict[str, str]
) -> None:
    step = _step("bind", "Check the run is for the pull request as it is now")
    code, output, asked, _ = _bash(tmp_path, step, {**BIND_ENV, **changed}, "exit 0")
    assert (code, output, asked) == (1, "", "")


def _report(
    tmp_path: Path,
    needs: dict[str, str],
    head: str = HEAD,
    now: str = f"{HEAD}\\t{MERGE}",
    newer: str = "",
    runs: str = "",
) -> tuple[int, str, str]:
    """Run the report step for these job results; return exit code, gh's calls, stdout.

    ``now`` is the pull request's head and test merge as GitHub answers them now, and
    ``newer`` the titles of the workflow's runs newer than this one (run 50), or
    ``runs`` the workflow's runs as JSON, which the step's own ``--jq`` then filters.
    """
    env = {
        "PR": "7",
        "MERGE": MERGE,
        "HEAD": head,
        "NEEDS": json.dumps({name: {"result": result} for name, result in needs.items()}),
        "CONTEXT": "Full checks",
        "RUN_URL": "https://x/run",
        "RUN_ID": "50",
        "DEFAULT_BRANCH": "main",
    }
    gh = (
        f'case "$2" in */pulls/*) printf "{now}\\n" ;; '
        f'*/actions/runs/50) printf "{full_run.title(7, HEAD, TREE)}\\t9\\n" ;; '
        f'*/workflows/9/runs*) printf "{newer}" ;; esac'
    )
    if runs:
        listing = json.dumps({"workflow_runs": json.loads(runs)})
        gh = (
            'jq_expr=""; prev=""; for a in "$@"; do [ "$prev" = --jq ] && jq_expr="$a"; '
            'prev="$a"; done\n'
            + gh.replace(
                f'*/workflows/9/runs*) printf "{newer}" ;;',
                f"*/workflows/9/runs*) printf '%s' '{listing}' | jq -r \"$jq_expr\" ;;",
            )
        )
    code, _, asked, out = _bash(tmp_path, _step("report", "Post the status on the head"), env, gh)
    statuses = "".join(line + "\n" for line in asked.splitlines() if "/statuses/" in line)
    return code, statuses, out


RESULTS = ["success", "failure", "cancelled", "skipped"]


@pytest.mark.parametrize("bind", RESULTS)
@pytest.mark.parametrize("test", RESULTS)
def test_success_is_posted_only_when_both_jobs_passed(tmp_path: Path, bind: str, test: str) -> None:
    code, asked, _ = _report(tmp_path, {"bind": bind, "test": test})
    assert code == 0 and asked.startswith(f"api repos/o/r/statuses/{HEAD} ")
    want = "success" if (bind, test) == ("success", "success") else "failure"
    assert f"-f state={want} -f context=Full checks" in asked


def test_a_missing_job_is_a_failure_and_an_unverified_head_posts_nothing(tmp_path: Path) -> None:
    _, asked, _ = _report(tmp_path, {"bind": "success"})
    assert "state=failure" in asked and "test" not in asked.split("description=")[0]
    for head in ("", "x" * 40, HEAD[:-1]):
        code, asked, _ = _report(tmp_path, {"bind": "success", "test": "success"}, head)
        assert (code, asked) == (1, "")


@pytest.mark.parametrize("now", [f"{BASE}\\t{MERGE}", f"{HEAD}\\t{BASE}", f"{HEAD}\\t"])
def test_a_run_whose_head_or_test_merge_moved_posts_nothing(tmp_path: Path, now: str) -> None:
    """A newer run reports; a cancelled or timed-out job on the same head is a failure."""
    code, asked, out = _report(tmp_path, {"bind": "success", "test": "cancelled"}, now=now)
    assert (code, asked) == (0, "") and "has moved" in out
    code, asked, _ = _report(tmp_path, {"bind": "success", "test": "cancelled"})
    assert code == 0 and "state=failure" in asked and "test cancelled" in asked


def test_a_run_a_newer_one_cancelled_for_the_same_head_and_tree_posts_nothing(
    tmp_path: Path,
) -> None:
    title = full_run.title(7, HEAD, TREE)
    cancelled = {"bind": "success", "test": "cancelled"}
    code, asked, out = _report(tmp_path, cancelled, newer=f"{title}\\n")
    assert (code, asked) == (0, "") and "newer run" in out
    other = full_run.title(7, HEAD, BASE)
    code, asked, _ = _report(tmp_path, cancelled, newer=f"{other}\\n")
    assert code == 0 and "state=failure" in asked


def test_only_a_newer_run_for_the_same_head_and_tree_silences_a_cancelled_one(
    tmp_path: Path,
) -> None:
    """An older run with the same name does not: a timed-out run still fails."""
    title = full_run.title(7, HEAD, TREE)
    cancelled = {"bind": "success", "test": "cancelled"}
    older = json.dumps([{"id": 40, "display_title": title, "head_branch": "main"}])
    code, asked, _ = _report(tmp_path, cancelled, runs=older)
    assert code == 0 and "state=failure" in asked
    newer = json.dumps(
        [
            {"id": 40, "display_title": title, "head_branch": "main"},
            {"id": 60, "display_title": title, "head_branch": "main"},
        ]
    )
    code, asked, _ = _report(tmp_path, cancelled, runs=newer)
    assert (code, asked) == (0, "")


@pytest.mark.parametrize("test", ["success", "failure"])
def test_a_finished_run_a_newer_one_replaced_posts_nothing(tmp_path: Path, test: str) -> None:
    """A delayed older report never replaces the newer run's result, pass or fail."""
    title = full_run.title(7, HEAD, TREE)
    newer = json.dumps([{"id": 60, "display_title": title, "head_branch": "main"}])
    code, asked, _ = _report(tmp_path, {"bind": "success", "test": test}, runs=newer)
    assert (code, asked) == (0, "")


def test_a_failed_read_of_newer_runs_posts_nothing_and_fails(tmp_path: Path) -> None:
    """A read that fails is not "no newer run": the step fails, and nothing is posted."""
    env = {
        "PR": "7",
        "MERGE": MERGE,
        "HEAD": HEAD,
        "NEEDS": json.dumps({"bind": {"result": "success"}, "test": {"result": "success"}}),
        "CONTEXT": "Full checks",
        "RUN_URL": "https://x/run",
        "RUN_ID": "50",
    }
    gh = (
        f'case "$2" in */pulls/*) printf "{HEAD}\\t{MERGE}\\n" ;; '
        f'*/actions/runs/50) printf "{full_run.title(7, HEAD, TREE)}\\t9\\n" ;; '
        '*/workflows/9/runs*) echo "HTTP 404" >&2; exit 1 ;; esac'
    )
    code, _, asked, _ = _bash(tmp_path, _step("report", "Post the status on the head"), env, gh)
    assert code != 0 and "/statuses/" not in asked


def test_a_newer_run_from_another_branch_does_not_silence_this_one(tmp_path: Path) -> None:
    """A run dispatched on a pull request's own branch is not the default branch's result."""
    title = full_run.title(7, HEAD, TREE)
    other = json.dumps([{"id": 60, "display_title": title, "head_branch": "feature"}])
    code, asked, _ = _report(tmp_path, {"bind": "success", "test": "success"}, runs=other)
    assert code == 0 and "state=success" in asked
