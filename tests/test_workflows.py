"""The shared workflows: pinned actions, least privilege, and the jobs main-health waits on."""

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import git
from runner_shell import runner_argv
from workflow_install import FLAGS, WRITE
from workflow_retry import GH_API

from devloop.config import load_config

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
FILES = sorted(WORKFLOWS.glob("*.yml"))
#: owner/repo, or owner/repo/sub-action (actions/cache/restore), at a full commit sha.
PINNED = re.compile(r"^[\w.-]+/[\w.-]+(/[\w.-]+)*@[0-9a-f]{40}$")


def _load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def _on(data: dict[Any, Any]) -> dict[str, Any]:
    trigger: dict[str, Any] = data["on"] if "on" in data else data[True]  # YAML 1.1: on is True
    return trigger


def _steps(path: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [step for job in data["jobs"].values() for step in job.get("steps", [])]


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_every_action_is_pinned_by_commit_sha(path: Path) -> None:
    for step in _steps(path):
        if "uses" in step:
            assert PINNED.match(step["uses"]), step["uses"]


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_no_expression_is_pasted_into_a_shell_command(path: Path) -> None:
    for step in _steps(path):
        assert "${{" not in step.get("run", ""), step["run"]


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_checkouts_keep_no_credentials(path: Path) -> None:
    for step in _steps(path):
        if step.get("uses", "").startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False


@pytest.mark.parametrize("path", FILES, ids=[p.name for p in FILES])
def test_the_default_token_is_read_only_and_every_job_has_a_time_limit(path: Path) -> None:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # Read-only, or nothing at all where every job asks for less than contents: read.
    assert data["permissions"] in ({"contents": "read"}, {})
    for name, job in data["jobs"].items():
        assert "uses" in job or "timeout-minutes" in job, name


@pytest.mark.parametrize(
    "name",
    ["pr-hygiene.yml", "pr-validation.yml", "pr-size.yml", "main-health.yml", "drift-check.yml"],
)
def test_the_shared_workflows_are_called_with_a_devloop_to_install(name: str) -> None:
    devloop = _on(_load(name))["workflow_call"]["inputs"]["devloop"]
    assert devloop["required"] is True and devloop["type"] == "string"


def test_repository_drift_does_not_emit_a_label_only_verdict() -> None:
    """A metadata-only event cannot replace the verdict for the current code."""
    workflow = _load("repository-drift.yml")
    trigger = _on(workflow)
    assert trigger == {
        "pull_request": {
            "branches": ["main"],
            "types": ["opened", "reopened", "synchronize", "ready_for_review", "edited"],
        },
        "push": {"branches": ["main"]},
    }
    caller = workflow["jobs"]["drift"]
    assert "if" not in caller
    assert caller["uses"] == "./.github/workflows/drift-check.yml"
    assert caller["with"] == {"devloop": "."}


def test_repository_drift_reports_the_real_doctor_result() -> None:
    """The dedicated job can succeed only when doctor actually succeeds."""
    job = _load("drift-check.yml")["jobs"]["doctor"]
    assert job["name"] == "Repository drift check"
    assert "if" not in job and "continue-on-error" not in job
    check = job["steps"][-1]
    assert "if" not in check and "continue-on-error" not in check
    assert check["env"]["DEVLOOP"] == "${{ inputs.devloop }}"
    assert check["run"] == f'{WRITE}uvx {FLAGS} --from "$DEVLOOP" devloop doctor --check\n'


def test_pr_checks_read_the_merge_ref_and_its_base() -> None:
    jobs = _load("pr-hygiene.yml")["jobs"]
    for name in ("changes", "size", "changelog"):
        checkout = jobs[name]["steps"][0]
        assert checkout["with"]["fetch-depth"] == 2, name


def test_only_the_size_check_may_read_pull_requests() -> None:
    jobs = _load("pr-hygiene.yml")["jobs"]
    assert jobs["size"]["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert [n for n, job in jobs.items() if "permissions" in job] == ["size"]
    assert jobs["size"]["steps"][-1]["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}


def test_the_pr_only_checks_never_run_on_main() -> None:
    jobs = _load("pr-hygiene.yml")["jobs"]
    for name in ("size", "changelog"):
        assert "github.event_name == 'pull_request'" in jobs[name]["if"], name


def test_the_docs_only_answer_is_a_workflow_output() -> None:
    outputs = _on(_load("pr-hygiene.yml"))["workflow_call"]["outputs"]
    assert outputs["code"]["value"] == "${{ jobs.changes.outputs.code }}"
    assert outputs["doc_tests"]["value"] == "${{ jobs.changes.outputs.doc_tests }}"


def test_only_the_size_check_runs_on_label_events() -> None:
    """Labels remeasure size without publishing a replacement code or validation result."""
    code = _load("ci.yml")
    code_events = _on(code)["pull_request"]["types"]
    assert set(code_events) == {"opened", "reopened", "synchronize"}
    assert "if" not in code["jobs"]["check"]
    jobs = _load("pr-validation.yml")["jobs"]
    assert set(jobs) == {"changes", "doctor", "changelog"}
    assert "if" not in jobs["doctor"]
    assert jobs["changelog"]["if"] == "${{ github.event_name == 'pull_request' }}"


def test_split_preserves_validation_and_size_commands_and_context_names() -> None:
    """Existing required jobs keep their displayed names and run the same commands."""
    legacy = _load("pr-hygiene.yml")
    validation = _load("pr-validation.yml")
    assert _on(validation)["workflow_call"]["outputs"] == _on(legacy)["workflow_call"]["outputs"]
    for name, job in validation["jobs"].items():
        old = legacy["jobs"][name]
        assert job["name"] == old["name"]
        assert job["steps"] == old["steps"]
    size_jobs = _load("pr-size.yml")["jobs"]
    assert set(size_jobs) == {"size"}
    job = size_jobs["size"]
    assert "if" not in job
    assert job["name"] == "PR size"
    assert job["steps"] == legacy["jobs"]["size"]["steps"]
    assert job["permissions"] == legacy["jobs"]["size"]["permissions"]


def test_main_health_may_write_issues_and_nothing_else() -> None:
    job = _load("main-health.yml")["jobs"]["report"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    assert job["steps"][-1]["env"]["NEEDS"] == "${{ inputs.needs }}"


def test_main_health_runs_one_at_a_time_per_workflow_and_drops_none() -> None:
    job = _load("main-health.yml")["jobs"]["report"]
    assert job["concurrency"] == {
        "group": "devloop-main-health-${{ github.repository }}-${{ github.workflow }}",
        "queue": "max",
    }
    # The group's key is the workflow the issue title names.
    assert job["steps"][-1]["env"]["WORKFLOW"] == "${{ github.workflow }}"


def test_main_health_calls_fit_in_the_job() -> None:
    from devloop.main_health import GH_TIMEOUT

    job = _load("main-health.yml")["jobs"]["report"]
    assert 4 * GH_TIMEOUT < job["timeout-minutes"] * 60 / 2


def test_ci_reports_main_after_every_other_job_whatever_they_did() -> None:
    jobs = _load("ci.yml")["jobs"]
    health = jobs["main-health"]
    assert sorted(health["needs"]) == sorted(n for n in jobs if n != "main-health")
    assert "always()" in health["if"] and "github.event_name == 'push'" in health["if"]
    assert "github.ref == 'refs/heads/main'" in health["if"]
    assert health["with"]["needs"] == "${{ toJSON(needs) }}"
    assert health["permissions"] == {"contents": "read", "issues": "write"}


def test_ci_uses_its_own_shared_workflows_from_this_checkout() -> None:
    jobs = _load("ci.yml")["jobs"]
    assert jobs["main-health"]["uses"] == "./.github/workflows/main-health.yml"
    assert jobs["main-health"]["with"]["devloop"] == "."


def test_main_pushes_never_cancel_each_other() -> None:
    concurrency = _load("ci.yml")["concurrency"]
    assert "github.event_name == 'push' && github.sha" in concurrency["group"]
    assert "github.event.action" not in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_the_review_runs_only_trusted_code_and_reads_the_pull_request_as_data() -> None:
    steps = _load("review.yml")["jobs"]["review"]["steps"]
    checkouts = [s["with"] for s in steps if s.get("uses", "").startswith("actions/checkout@")]
    assert [(c["ref"], c["path"]) for c in checkouts] == [
        ("${{ github.sha }}", "trusted"),
        ("${{ github.event.pull_request.head.sha }}", "pr"),
    ]
    install = next(s for s in steps if s.get("name", "").startswith("Install devloop"))
    assert install["working-directory"] == "trusted"
    uv = next(s for s in steps if s.get("uses", "").startswith("astral-sh/setup-uv@"))
    assert uv["with"]["enable-cache"] is False and uv["with"]["version"] == "0.13.7"
    in_pr = [s["name"] for s in steps if s.get("working-directory") == "pr"]
    assert in_pr == ["Review"]
    assert '--trusted "$GITHUB_WORKSPACE/trusted"' in steps[-2]["run"]


def test_the_status_is_pending_right_after_the_guard_and_before_anything_else() -> None:
    guard, pending, *rest = _load("review.yml")["jobs"]["review"]["steps"]
    assert guard["id"] == "due" and "statuses/" not in guard["run"]
    assert "state=pending" in pending["run"] and "${PROVIDER^} review" in pending["run"]
    # Nothing runs, and no key is used, for a head whose status may not be written.
    assert [step["if"] for step in rest[:-1]] == ["steps.due.outputs.due == 'true'"] * 5


def test_only_the_review_step_holds_the_key() -> None:
    steps = _load("review.yml")["jobs"]["review"]["steps"]
    holding = [s["name"] for s in steps if "secrets." in str(s.get("env", {}))]
    assert holding == ["Review"]
    job = _load("review.yml")["jobs"]["review"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "write", "statuses": "write"}
    assert job["timeout-minutes"] == 40


def test_the_status_always_reports_and_fails_closed() -> None:
    steps = _load("review.yml")["jobs"]["review"]["steps"]
    report = steps[-1]
    assert report["if"].startswith("always()")
    assert "state=failure" in report["run"] and report["env"]["OUTCOME"] == (
        "${{ steps.review.outcome }}"
    )


def test_dev_loop_reviews_itself_on_pull_request_target_from_the_default_branch() -> None:
    caller = _load("review-trusted.yml")
    assert list(_on(caller)) == ["pull_request_target"]
    job = caller["jobs"]["gemini"]
    assert job["uses"] == "./.github/workflows/review.yml"
    assert job["with"] == {"provider": "gemini", "devloop": "."}  # the default gate: members
    # One outside reviewer here (decision 0009): no other job is given a key.
    keyed = [name for name, other in caller["jobs"].items() if "secrets" in other]
    text = (WORKFLOWS / "review-trusted.yml").read_text(encoding="utf-8")
    assert keyed == ["gemini"] and re.findall(r"secrets\.\w+", text) == ["secrets.GEMINI_API_KEY"]
    # The labels check and the merge gate wait for exactly the reviews that run: a name no
    # job posts would leave them pending for ever, and no name would pass before a review.
    config = load_config(WORKFLOWS.parents[1] / "devloop.toml")
    assert config.labels.wait_for == tuple(f"{name.capitalize()} review" for name in keyed)
    labels = caller["jobs"]["labels"]
    assert labels["uses"] == "./.github/workflows/labels.yml" and "always()" in labels["if"]
    assert labels["needs"] == ["gemini"]


def test_an_outside_pull_request_here_waits_for_a_maintainer_s_label() -> None:
    """Nobody outside spends the reviewer keys unasked: the repository is public."""
    caller = _load("review-trusted.yml")
    types = _on(caller)["pull_request_target"]["types"]
    assert "labeled" in types and "synchronize" in types
    keyed = [name for name, job in caller["jobs"].items() if "secrets" in job]
    assert keyed == ["gemini"]
    for name in keyed:
        assert "gate" not in caller["jobs"][name]["with"]  # so the default applies
    assert _on(_load("review.yml"))["workflow_call"]["inputs"]["gate"]["default"] == "members"
    assert caller["jobs"]["unapprove"] == {
        "uses": "./.github/workflows/unapprove.yml",
        # contents: read is more than the job needs since its default became empty. It is
        # harmless, and it is what a caller on 0.12.0 or 0.13.0 must grant.
        "permissions": {"contents": "read", "pull-requests": "write"},
    }
    # No keyed job waits for it: on a push the gate never reads the label, so an outside
    # pull request waits whether or not the label is still there.
    assert all("unapprove" not in job.get("needs", []) for job in caller["jobs"].values())
    decide = _load("review.yml")["jobs"]["gate"]["steps"][0]
    assert "labels" not in str(decide["env"]).lower().replace("approval_label", "")


UNAPPROVE = (
    GH_API
    + """case "$PR_NUMBER" in
  ''|*[!0-9]*) echo "::error title=Withdraw approval::no pull request number"; exit 1 ;;
esac
label="$(jq -rn --arg label "$APPROVAL_LABEL" '$label|@uri')"
url="repos/${GITHUB_REPOSITORY}/issues/${PR_NUMBER}/labels/${label}"
if ! out="$(gh_api -X DELETE "$url" 2>&1)"; then
  case "$out" in
    *"HTTP 404"*) echo "The label was already removed." ;;
    *) echo "$out" >&2; exit 1 ;;
  esac
fi
"""
)


def test_a_push_withdraws_the_approval_without_a_key_or_a_checkout() -> None:
    """Approval covers one head, so the shared job removes the label when the head changes."""
    shared = _load("unapprove.yml")
    label = _on(shared)["workflow_call"]["inputs"]["approval_label"]
    review = _on(_load("review.yml"))["workflow_call"]["inputs"]["approval_label"]
    assert label["default"] == review["default"] == "ai-review-approved"
    assert shared["permissions"] == {}  # so a caller grants only what the job asks for
    assert shared["jobs"] == {
        "unapprove": {
            "name": "Withdraw approval on a new push",
            "if": "github.event.action == 'synchronize' && "
            "contains(github.event.pull_request.labels.*.name, inputs.approval_label)",
            "runs-on": "ubuntu-24.04",
            "timeout-minutes": 5,
            "permissions": {"pull-requests": "write"},
            "steps": [
                {
                    "name": "Remove the approval label",
                    "env": {
                        "GH_TOKEN": "${{ github.token }}",
                        "PR_NUMBER": "${{ github.event.pull_request.number }}",
                        "APPROVAL_LABEL": "${{ inputs.approval_label }}",
                    },
                    "run": UNAPPROVE,
                }
            ],
        }
    }


UNAPPROVE_STEP = ("unapprove.yml", "unapprove", "Remove the approval label")


@pytest.mark.parametrize(
    ("code", "said", "expected"),
    [
        (0, "", 0),
        (1, "gh: Label does not exist (HTTP 404)", 0),
        (1, "gh: Resource not accessible by integration (HTTP 403)", 1),
        (1, "gh: Server Error (HTTP 502)", 1),
    ],
)
def test_removing_a_label_that_is_gone_succeeds_and_any_other_failure_fails(
    tmp_path: Path, code: int, said: str, expected: int
) -> None:
    """Two quick pushes both try; the second must not turn the workflow red."""
    fake = tmp_path / "gh"
    fake.write_text(f"#!/bin/sh\necho \"$*\" > '{tmp_path}/args'\necho '{said}' >&2\nexit {code}\n")
    fake.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "o/r",
        "PR_NUMBER": "7",
        "APPROVAL_LABEL": "needs review/ok",
    }
    done = subprocess.run(
        runner_argv(*UNAPPROVE_STEP, UNAPPROVE), env=env, capture_output=True, check=False
    )
    assert done.returncode == expected, done.stderr
    assert "repos/o/r/issues/7/labels/needs%20review%2Fok" in (tmp_path / "args").read_text()


def test_the_label_job_refuses_an_event_with_no_pull_request(tmp_path: Path) -> None:
    """A caller on the wrong event gets an error, not a request for another path."""
    env = {"PATH": os.environ["PATH"], "GITHUB_REPOSITORY": "o/r", "PR_NUMBER": ""}
    done = subprocess.run(
        runner_argv(*UNAPPROVE_STEP, UNAPPROVE), env=env, capture_output=True, check=False
    )
    assert done.returncode == 1 and b"no pull request number" in done.stdout


def test_the_labels_check_posts_from_devloop_and_reports_a_run_that_posted_nothing() -> None:
    steps = _load("labels.yml")["jobs"]["labels"]["steps"]
    # Pending is devloop's to post, after its guard (tests/test_status_guard_workflows.py
    # pins every step): the shell only checks the number and finds the head.
    assert "statuses/" not in steps[0]["run"] and "PR_NUMBER must be a number" in steps[0]["run"]
    checkout = steps[1]["with"]
    assert checkout["ref"] == "${{ github.event.repository.default_branch }}"
    assert steps[-1]["if"].startswith("failure() && steps.check.outputs.posted != 'true'")
    job = _load("labels.yml")["jobs"]["labels"]
    assert job["permissions"]["statuses"] == "write" and "secrets" not in str(job)
    # Runs overlap instead of cancelling each other, so no commit collects cancelled jobs.
    assert "concurrency" not in job
    # A bot's per-finding comment events are skipped (its review event runs the check).
    assert "github.event_name != 'pull_request_review_comment'" in job["if"]
    assert "github.event.sender.type != 'Bot'" in job["if"]


def test_replies_start_the_labels_check_without_the_model_keys() -> None:
    caller = _load("labels-replies.yml")
    assert sorted(_on(caller)) == ["pull_request_review", "pull_request_review_comment"]
    assert "secrets" not in str(caller) and "review.yml" not in str(caller)


def test_metrics_are_read_only_and_fail_when_devloop_fails() -> None:
    job = _load("metrics.yml")["jobs"]["metrics"]
    # Commit statuses tell finished review runs from failed ones; reading them needs
    # statuses: read, or GitHub refuses the whole query (FORBIDDEN).
    reads = {"contents": "read", "pull-requests": "read", "statuses": "read"}
    assert job["permissions"] == reads
    measure = next(s for s in job["steps"] if s.get("name") == "Measure the window")
    assert measure["run"].startswith("set -o pipefail")
    weekly = _load("metrics-weekly.yml")
    assert sorted(_on(weekly)) == ["schedule", "workflow_dispatch"]
    assert weekly["jobs"]["metrics"]["uses"] == "./.github/workflows/metrics.yml"
    assert weekly["jobs"]["metrics"]["permissions"] == reads


def test_the_council_status_runs_the_default_branch_s_code_with_no_secrets() -> None:
    """council.yml judges by the default branch's checkout and holds no key.

    The whole job is pinned in tests/test_council_workflow.py.
    """
    job = _load("council.yml")["jobs"]["council"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "statuses": "write"}
    assert "secrets" not in str(job)
    checkout = next(s for s in job["steps"] if "actions/checkout" in s.get("uses", ""))
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert checkout["with"]["persist-credentials"] is False
    assert job["concurrency"]["cancel-in-progress"] is False


SHARED = [path for path in FILES if "workflow_call" in _on(yaml.safe_load(path.read_text()))]


@pytest.mark.parametrize("path", SHARED, ids=[p.name for p in SHARED])
def test_a_caller_that_grants_what_a_shared_job_asks_for_can_start_it(path: Path) -> None:
    """A shared workflow's default asks for nothing its jobs do not ask for themselves.

    GitHub refuses to start a caller in another repository whose job grants less than
    the called workflow's default, and the whole calling workflow then fails at
    start-up. So the default is never more than each job's own permissions: a caller
    that copies a job's permissions has granted enough.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    default = data["permissions"]
    for name, job in data["jobs"].items():
        asked = job.get("permissions", default)
        for scope, level in default.items():
            assert asked.get(scope) in (level, "write"), (path.name, name, scope)


CHECK_STEPS = [
    ("pr-size.yml", "size", "Measure the pull request"),
    ("pr-hygiene.yml", "size", "Measure the pull request"),
    ("repository-pr-size.yml", "size", "Measure the pull request"),
    ("repository-pr-checks.yml", "changes", "Check the changes"),
    ("repository-pr-checks.yml", "changelog", "Check the changelog"),
]


@pytest.mark.parametrize(("workflow", "job_id", "name"), CHECK_STEPS)
def test_the_size_step_fails_when_devloop_size_is_not_judged(
    tmp_path: Path, workflow: str, job_id: str, name: str
) -> None:
    """Exit 3 (git could not be read, decision 0030) fails the job: nothing turns it green."""
    job = _load(workflow)["jobs"][job_id]
    step = job["steps"][-1]
    assert step["name"] == name
    assert "continue-on-error" not in job and "continue-on-error" not in step
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "devloop"
    fake.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    fake.chmod(0o755)
    done = subprocess.run(
        runner_argv(workflow, job_id, name),
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_EVENT_NAME": "pull_request"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 3


# dev-loop's own checks, judged by the default branch (decision 0032) ---------------------

#: dev-loop's own pull request checks: each file, its jobs, and the types it starts on.
OWN_CHECKS = {
    "repository-pr-checks.yml": (("changes", "changelog"), ["opened", "synchronize", "reopened"]),
    "repository-pr-size.yml": (
        ("size",),
        ["opened", "synchronize", "reopened", "labeled", "unlabeled"],
    ),
}
DEFAULT_BRANCH = "${{ github.event.repository.default_branch }}"
FETCH = (
    "git fetch --no-tags --no-recurse-submodules --depth=2 origin "
    '"+refs/pull/$PR/merge:refs/devloop/pr"'
)
FROM_MERGE = "--merge refs/devloop/pr --config-from refs/devloop/pr^1"


def _check_jobs(name: str) -> dict[str, Any]:
    """Return the check jobs of one of dev-loop's own check workflows, not its gate job."""
    jobs: dict[str, Any] = _load(name)["jobs"]
    return {job_id: job for job_id, job in jobs.items() if job_id != "gate"}


def test_dev_loop_checks_run_on_pull_request_target_only() -> None:
    for name, (jobs, types) in OWN_CHECKS.items():
        flow = _load(name)
        assert _on(flow) == {"pull_request_target": {"types": types}}, name
        assert set(flow["jobs"]) == {*jobs, "gate"}, name


def test_dev_loop_checks_never_check_out_the_pull_request() -> None:
    for name in OWN_CHECKS:
        flow = _load(name)
        assert "defaults" not in flow, name
        for job in _check_jobs(name).values():
            assert "defaults" not in job and "if" not in job, name
            for step in job["steps"]:
                assert "working-directory" not in step and "shell" not in step, name
                if str(step.get("uses", "")).startswith("actions/checkout@"):
                    assert step["with"]["ref"] == DEFAULT_BRANCH and "path" not in step["with"]
                text = str(step)
                assert "head.sha" not in text and "head.ref" not in text, name
                run = str(step.get("run", ""))
                for word in ("worktree", "switch", "checkout ", "restore"):
                    assert word not in run, (name, word)


def test_dev_loop_checks_read_the_pull_request_as_objects() -> None:
    event = '--event "$GITHUB_EVENT_NAME" '
    commands = {
        "changes": f"devloop changes {event}{FROM_MERGE}",
        "changelog": f"devloop changelog check --pr {FROM_MERGE}",
        "size": f"devloop size {event}{FROM_MERGE}",
    }
    for name in OWN_CHECKS:
        for job_id, job in _check_jobs(name).items():
            steps = job["steps"]
            assert steps[0]["uses"].startswith("actions/checkout@")
            fetch = steps[1]
            assert fetch["run"] == FETCH and fetch["env"] == {
                "PR": "${{ github.event.pull_request.number }}"
            }
            assert steps[2]["uses"].startswith("astral-sh/setup-uv@")
            assert steps[2]["with"]["enable-cache"] is False
            assert steps[3]["env"] == {"DEVLOOP": "."}
            check = steps[-1]["run"]
            assert check == commands[job_id], job_id
            assert len(steps) == 5, job_id


def test_dev_loop_checks_hold_no_secret_and_minimal_permissions() -> None:
    wanted = {
        "changes": {"contents": "read"},
        "changelog": {"contents": "read"},
        "size": {"contents": "read", "pull-requests": "read"},
    }
    for name in OWN_CHECKS:
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        flow = _load(name)
        assert flow["permissions"] == {}, name
        assert re.findall(r"secrets\.", text) == [], name
        for job_id, job in _check_jobs(name).items():
            assert job["permissions"] == wanted[job_id], job_id
            assert job["timeout-minutes"] <= 5, job_id
            for step in job["steps"][:-1]:
                assert "github.token" not in str(step), job_id
        tokens = text.count("github.token")
        assert tokens == (1 if name == "repository-pr-size.yml" else 0), name
    size = _load("repository-pr-size.yml")["jobs"]["size"]["steps"][-1]
    assert size["env"] == {"GITHUB_TOKEN": "${{ github.token }}"}


def test_dev_loop_checks_concurrency_is_per_pull_request() -> None:
    groups = []
    for name in OWN_CHECKS:
        concurrency = _load(name)["concurrency"]
        assert "github.event.pull_request.number" in concurrency["group"], name
        assert "github.ref" not in concurrency["group"], name
        assert concurrency["cancel-in-progress"] is True, name
        groups.append(concurrency["group"])
    assert len(set(groups)) == len(groups)
    code = _on(_load("repository-pr-checks.yml"))["pull_request_target"]["types"]
    assert "labeled" not in code and "unlabeled" not in code


def test_dev_loop_check_names_are_the_required_contexts() -> None:
    """The names branch protection requires (decision 0032)."""
    jobs = _load("repository-pr-checks.yml")["jobs"]
    assert jobs["changes"]["name"] == "Changes from base"
    assert jobs["changelog"]["name"] == "Changelog from base"
    assert _load("repository-pr-size.yml")["jobs"]["size"]["name"] == "PR size"


def _merge_origin(tmp_path: Path) -> Path:
    """Return a clone at main of an origin whose ``refs/pull/7/merge`` adds a hostile file."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "README.md").write_text("x\n", encoding="utf-8")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "base")
    git(origin, "checkout", "-q", "-b", "pr")
    (origin / "evil.py").write_text("raise SystemExit('ran')\n", encoding="utf-8")
    (origin / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", "pr")
    git(origin, "checkout", "-q", "main")
    git(origin, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    git(origin, "update-ref", "refs/pull/7/merge", "HEAD")
    git(origin, "reset", "-q", "--hard", "HEAD^1")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", "--depth=1", f"file://{origin}", str(clone)],
        check=True,
        capture_output=True,
    )
    return clone


@pytest.mark.parametrize(
    ("workflow", "job_id"),
    [("repository-pr-checks.yml", "changes"), ("repository-pr-checks.yml", "changelog")]
    + [("repository-pr-size.yml", "size")],
)
def test_the_fetch_step_leaves_the_working_tree_alone(
    tmp_path: Path, workflow: str, job_id: str
) -> None:
    clone = _merge_origin(tmp_path)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(
        runner_argv(workflow, job_id, "Fetch the pull request as objects"),
        cwd=clone,
        env={**env, "PR": "7"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr

    def rev(name: str) -> str:
        return subprocess.run(
            ["git", "-C", str(clone), "rev-parse", "--verify", "-q", name],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    assert rev("refs/devloop/pr^1") and rev("refs/devloop/pr^2")
    assert rev("refs/devloop/pr") != rev("HEAD")
    status = subprocess.run(
        ["git", "-C", str(clone), "status", "--porcelain", "--ignored"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert status.stdout == ""
    assert not (clone / "evil.py").exists() and not (clone / ".gitattributes").exists()


# dev-loop's own checks wake the merge gate when they end --------------------------------

#: The permissions gate-bound.yml's job asks for.
GATE_PERMISSIONS = {
    "actions": "read",
    "checks": "read",
    "contents": "read",
    "pull-requests": "read",
    "statuses": "write",
}


def _bound_checks() -> list[Any]:
    """Return the checks dev-loop's own devloop.toml binds to a workflow file."""
    config = load_config(WORKFLOWS.parents[1] / "devloop.toml")
    return [check for check in config.gate.checks if check.workflow]


def test_every_own_check_is_bound_to_its_workflow_and_named_like_its_job() -> None:
    """A renamed job or file would leave the gate waiting for, or trusting, the wrong run."""
    bound = {check.name: check for check in _bound_checks()}
    base_job = "base / Base check run"  # <caller job> / <base.yml's job name>
    assert set(bound) == {"Changes from base", "Changelog from base", "PR size", base_job}
    for check in bound.values():
        assert check.app == 15368, check.name
        if check.name == base_job:
            caller = _check_jobs(check.workflow)["base"]
            assert caller["uses"] == "./.github/workflows/base.yml"
            assert _load("base.yml")["jobs"]["base"]["name"] == "Base check run"
            continue
        names = [job.get("name") for job in _check_jobs(check.workflow).values()]
        assert check.name in names, check.name


def test_each_own_check_workflow_names_its_pull_request_in_its_run_name() -> None:
    """The gate reads the pull request a run judged from its run-name, exactly."""
    for check in _bound_checks():
        run_name = _load(check.workflow)["run-name"]
        assert run_name == f"{check.title} #${{{{ github.event.pull_request.number }}}}"


def test_each_own_check_workflow_ends_by_waking_the_default_branch_s_gate() -> None:
    """Last, after every check job whatever it did; its call is the gate's proof of the ref."""
    for name in OWN_CHECKS:
        jobs = _load(name)["jobs"]
        assert list(jobs)[-1] == "gate", name
        gate = jobs["gate"]
        assert gate["uses"] == "./.github/workflows/gate-bound.yml", name
        assert gate["needs"] == list(_check_jobs(name)), name
        assert gate["if"] == "always()", name
        assert gate["permissions"] == GATE_PERMISSIONS, name
        assert gate["with"] == {"devloop": "."}, name
        assert set(gate) == {"needs", "if", "uses", "permissions", "with"}, name


#: dev-loop's workflows that run the merge gate on its own pull requests, and their gate job.
OWN_GATE_CALLERS = {
    "review-trusted.yml": "merge-gate",
    "labels-replies.yml": "merge-gate",
    "repository-pr-checks.yml": "gate",
    "repository-pr-size.yml": "gate",
    "base-trusted.yml": "gate",
}


def test_dev_loop_s_gate_callers_use_the_copy_that_may_read_workflow_runs() -> None:
    """dev-loop's gate may read workflow runs: actions: read, no more.

    Adopters keep gate.yml, which asks for no actions scope; nothing grants actions: write.
    """
    callers = {
        path.name
        for path in FILES
        if any(
            str(job.get("uses", "")).endswith(("/gate.yml", "/gate-bound.yml"))
            for job in _load(path.name)["jobs"].values()
        )
    }
    assert callers == set(OWN_GATE_CALLERS)
    for name, job_id in OWN_GATE_CALLERS.items():
        job = _load(name)["jobs"][job_id]
        assert job["uses"] == "./.github/workflows/gate-bound.yml", name
        assert job["permissions"]["actions"] == "read", name
