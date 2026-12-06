"""The gate with full checks: what starts a full run, and what starts the gate again.

Invariants. gate-full.yml's gate job is gate.yml's, word for word, with ``actions: read``
added. Only jobs that check out nothing hold ``actions: write``, and each starts a
workflow on the default branch only, with values it checked first. A start whose head
or test merge has moved starts nothing. A full run is started once per name: a start
looks for an unfinished run of that name first. A start that fails
leaves a failure on the head, never "waiting". A full-checks caller without the gate
grants no ``actions: write``. On a push to the default branch, the refresh starts the gate
again for every pull request whose gate is a strict-lane success or waits on full checks,
and for no other; on schedule, only for those that wait.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv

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


def _argv(workflow: str, job: str) -> list[str]:
    """Return the command that runs the one step of ``job``, as the runner does."""
    (step,) = _flow(workflow)["jobs"][job]["steps"]
    return runner_argv(workflow, job, step["name"])


def _bash(
    tmp_path: Path, argv: list[str], env: dict[str, str], gh: str = ""
) -> tuple[int, list[str]]:
    """Run a step with a fake ``gh``; return its exit code and gh's calls, one per line."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    asked = tmp_path / "asked"
    asked.write_text("", encoding="utf-8")
    fake = bin_dir / "gh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> "{asked}"\n{gh}\n', encoding="utf-8")
    fake.chmod(0o755)
    nap = bin_dir / "sleep"  # the waits are GitHub's, not the test's
    nap.write_text("#!/bin/bash\n", encoding="utf-8")
    nap.chmod(0o755)
    done = subprocess.run(
        argv,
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
    [("gate-full.yml", "dispatch"), ("gate-wake.yml", "wake"), ("gate-refresh.yml", "refresh")],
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
    assert dispatch["permissions"] == {"actions": "write", "pull-requests": "read"}


DISPATCH = {
    "FILE": "pr-full-checks.yml",
    "PR": "7",
    "HEAD": HEAD,
    "MERGE": MERGE,
    "TREE": TREE,
    "DEFAULT": "main",
}


TITLE = f"Full checks: PR 7 at {HEAD} tree {TREE}"
RUNS = (
    "api repos/o/r/actions/workflows/pr-full-checks.yml/runs?event=workflow_dispatch&branch=main"
    '&per_page=100 --jq .workflow_runs[] | select(.status != "completed") | .display_title'
)
PULL = 'api repos/o/r/pulls/7 --jq [.head.sha, (.merge_commit_sha // "")] | @tsv'
START = (
    "api -X POST repos/o/r/actions/workflows/pr-full-checks.yml/dispatches -f ref=main "
    f"-f inputs[pr]=7 -f inputs[head]={HEAD} -f inputs[merge]={MERGE} -f inputs[tree]={TREE}"
)


def _listing(tmp_path: Path, before: str, after: str, head: str = HEAD, merge: str = MERGE) -> str:
    """Return a fake gh whose unfinished runs are ``before`` until the start, then ``after``.

    The pull request reads as at ``head`` with the test merge ``merge``.
    """
    sent = tmp_path / "sent"
    return (
        f'case "$*" in *dispatches*) touch "{sent}" ;; '
        f'*/pulls/7*) printf "{head}\\t{merge}\\n" ;; '
        f'*/runs?*) if [ -e "{sent}" ]; then printf "{after}"; else printf "{before}"; fi ;; esac'
    )


def test_the_dispatch_starts_the_full_run_on_the_default_branch(tmp_path: Path) -> None:
    """It looks for an unfinished run of the name, starts one, and waits until it is listed."""
    other = f"Full checks: PR 7 at {HEAD} tree {'d' * 40}\\n"
    gh = _listing(tmp_path, other, f"{other}{TITLE}\\n")
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH, gh)
    assert code == 0
    assert asked == [PULL, RUNS, START, RUNS]


def test_the_dispatch_starts_nothing_while_a_run_of_the_name_is_unfinished(
    tmp_path: Path,
) -> None:
    """Two evaluations asked before either started it: the second start finds the first."""
    gh = _listing(tmp_path, f"{TITLE}\\n", f"{TITLE}\\n")
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH, gh)
    assert (code, asked) == (0, [PULL, RUNS])


def test_the_dispatch_fails_when_the_runs_cannot_be_read(tmp_path: Path) -> None:
    gh = (
        f'case "$*" in */pulls/7*) printf "{HEAD}\\t{MERGE}\\n" ;; '
        '*/runs?*) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;; esac'
    )
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH, gh)
    assert (code, asked) == (1, [PULL, RUNS])


def test_the_dispatch_warns_when_the_run_it_started_is_not_listed(tmp_path: Path) -> None:
    code, asked = _bash(
        tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH, _listing(tmp_path, "", "")
    )
    assert (code, asked) == (0, [PULL, RUNS, START, RUNS, RUNS, RUNS])


@pytest.mark.parametrize(
    ("head", "merge"), [("d" * 40, MERGE), (HEAD, "d" * 40), (HEAD, "")], ids=str
)
def test_a_start_for_a_head_or_test_merge_that_moved_starts_nothing(
    tmp_path: Path, head: str, merge: str
) -> None:
    """A delayed start must not cancel the current tree's run through the caller's group."""
    gh = _listing(tmp_path, "", "", head=head, merge=merge)
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH, gh)
    assert (code, asked) == (0, [PULL])


def test_a_start_that_cannot_read_the_pull_request_fails(tmp_path: Path) -> None:
    gh = 'case "$*" in */pulls/7*) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;; esac'
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH, gh)
    assert (code, asked) == (1, [PULL])


def test_starts_for_one_pull_request_go_one_at_a_time_outside_the_gate_s_queue() -> None:
    """A waiting start never replaces a waiting evaluation, nor the other way round."""
    jobs = _flow("gate-full.yml")["jobs"]
    group = jobs["dispatch"]["concurrency"]["group"]
    assert group.split("${{")[0] != jobs["gate"]["concurrency"]["group"].split("${{")[0]
    assert "needs.gate.outputs.full_pr" in group and "inputs.context" in group
    assert jobs["dispatch"]["concurrency"]["cancel-in-progress"] is False


FAILED_ENV = {"PR": "7", "HEAD": HEAD, "CONTEXT": "Merge gate", "RUN_URL": "https://x/runs/1"}


def _failed_step(tmp_path: Path, head: str, newest: str) -> tuple[int, list[str]]:
    """Run dispatch-failed; return its exit code and the calls that wrote a status.

    The pull request is at ``head``, and the gate's newest status on it links ``newest``.
    """
    gh = (
        f'case "$*" in *pulls/7*) echo {head} ;; '
        f'*/status?*) printf "Other\\thttps://x/runs/9\\nMerge gate\\t{newest}\\n" ;; esac'
    )
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch-failed"), FAILED_ENV, gh)
    return code, [line for line in asked if "/statuses/" in line]


def test_a_start_that_failed_leaves_a_failure_on_the_head(tmp_path: Path) -> None:
    """Not "waiting for Full checks": the job holds no write but statuses and no checkout."""
    job = _flow("gate-full.yml")["jobs"]["dispatch-failed"]
    assert job["needs"] == ["gate", "dispatch"]
    assert job["if"] == "${{ always() && needs.dispatch.result == 'failure' }}"
    assert job["permissions"] == {"pull-requests": "read", "statuses": "write"}
    assert "concurrency" not in job  # a waiting job there would replace a waiting evaluation
    assert not any("uses" in step for step in job["steps"])
    assert job["env"]["HEAD"] == "${{ needs.gate.outputs.full_head }}"
    assert job["env"]["PR"] == "${{ needs.gate.outputs.full_pr }}"
    assert job["env"]["CONTEXT"] == "${{ inputs.context }}"
    code, posted = _failed_step(tmp_path, HEAD, FAILED_ENV["RUN_URL"])
    assert code == 0 and len(posted) == 1
    assert posted[0].startswith(f"api repos/o/r/statuses/{HEAD} -f state=failure")
    assert "-f context=Merge gate" in posted[0] and "-f target_url=https://x/runs/1" in posted[0]
    step = _argv("gate-full.yml", "dispatch-failed")
    for bad in ({"HEAD": "x" * 40}, {"PR": "7;id"}):
        assert _bash(tmp_path, step, FAILED_ENV | bad) == (1, [])


def test_a_late_failure_never_covers_a_later_gate_run_s_verdict(tmp_path: Path) -> None:
    """A later run posted on the head (say, a pass after its own full run): nothing posted."""
    assert _failed_step(tmp_path, HEAD, "https://x/runs/2") == (0, [])
    assert _failed_step(tmp_path, HEAD, "") == (0, [])  # no gate status at all: not ours


def test_a_late_failure_posts_nothing_once_the_head_moved(tmp_path: Path) -> None:
    assert _failed_step(tmp_path, "d" * 40, FAILED_ENV["RUN_URL"]) == (0, [])


def test_a_failure_that_cannot_check_the_head_posts_nothing(tmp_path: Path) -> None:
    gh = 'case "$*" in *pulls/7*) echo "gh: Not Found (HTTP 404)" >&2; exit 1 ;; esac'
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch-failed"), FAILED_ENV, gh)
    assert code == 1 and not [line for line in asked if "/statuses/" in line]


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
    code, asked = _bash(tmp_path, _argv("gate-full.yml", "dispatch"), DISPATCH | changed)
    assert (code, asked) == (1, [])


def _snippet(name: str) -> dict[Any, Any]:
    """Return the caller a workflow's header shows, uncommented and parsed."""
    lines = (WORKFLOWS / name).read_text(encoding="utf-8").split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith(("#   name:", "#   wake:")))
    snippet = []
    for line in lines[start:]:
        if not line.startswith("#   "):
            break
        snippet.append(line[4:])
    parsed: dict[Any, Any] = yaml.safe_load("\n".join(snippet))
    return parsed


def test_a_full_checks_caller_without_the_gate_grants_no_actions_write() -> None:
    """GitHub checks every called job's permissions, even one its ``if`` would skip."""
    for job in _flow("full-checks.yml")["jobs"].values():
        assert job.get("permissions", {}).get("actions", "none") != "write"
    jobs = _snippet("full-checks.yml")["jobs"]
    assert jobs["full"]["permissions"]["actions"] == "read"
    assert jobs["wake"]["permissions"] == {"actions": "write"}
    assert jobs["wake"]["uses"].endswith("/gate-wake.yml@<sha>")
    assert (jobs["wake"]["needs"], jobs["wake"]["if"]) == (["full"], "always()")
    assert _snippet("gate-wake.yml")["wake"] == jobs["wake"]


def test_the_full_run_wakes_the_gate_after_it_reported(tmp_path: Path) -> None:
    assert _flow("gate-wake.yml")["permissions"] == {}
    env = {"FILE": "gate-run.yml", "PR": "7", "DEFAULT": "main"}
    code, asked = _bash(tmp_path, _argv("gate-wake.yml", "wake"), env)
    assert code == 0 and asked == [
        "api -X POST repos/o/r/actions/workflows/gate-run.yml/dispatches -f ref=main "
        "-f inputs[pr]=7"
    ]
    code, asked = _bash(tmp_path, _argv("gate-wake.yml", "wake"), env | {"PR": "x"})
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
    "7": ("failure", "The full run could not be started; re-run the merge gate"),
}


def test_the_refresh_starts_the_gate_where_the_full_run_may_be_stale(tmp_path: Path) -> None:
    pulls = "".join(f"{n}\\t{n * 40}\\n" for n in GATES)
    statuses = " ".join(
        f'*/commits/{n * 40}/*) printf "Other\\tsuccess\\tx\\nMerge gate\\t{s}\\t{d}\\n" ;;'
        for n, (s, d) in GATES.items()
    )
    gh = f'case "$*" in *pulls?state=open*) printf "{pulls}" ;; {statuses} esac'
    env = {"FILE": "gate-run.yml", "CONTEXT": "Merge gate", "DEFAULT": "main"}
    for event, expected in (("push", ["1", "2", "7"]), ("schedule", ["2", "7"])):
        code, asked = _bash(
            tmp_path,
            _argv("gate-refresh.yml", "refresh"),
            env | {"GITHUB_EVENT_NAME": event},
            gh,
        )
        assert code == 0
        started = [line for line in asked if "dispatches" in line]
        assert [line.rsplit("=", 1)[1] for line in started] == expected, event
        assert all("-f ref=main" in line for line in started)


def test_the_refresh_reads_every_page_of_the_newest_status_of_each_name(tmp_path: Path) -> None:
    """The combined status, every page, read to the end: a long listing is not cut off."""
    noise = "Other\\tsuccess\\tx\\n"
    gh = (
        f'case "$*" in *pulls?state=open*) printf "1\\t{"1" * 40}\\n" ;; '
        '*/status?*) printf "Merge gate\\tsuccess\\tStrict lane (x): reviews complete\\n"; '
        f'for i in $(seq 30000); do printf "{noise}"; done ;; esac'
    )
    env = {"FILE": "gate-run.yml", "CONTEXT": "Merge gate", "DEFAULT": "main"}
    code, asked = _bash(tmp_path, _argv("gate-refresh.yml", "refresh"), env, gh)
    assert code == 0
    read = [line for line in asked if "/commits/" in line]
    assert read == [
        f"api --paginate repos/o/r/commits/{'1' * 40}/status?per_page=100 "
        '--jq .statuses[] | "\\(.context)\\t\\(.state)\\t\\(.description)"'
    ]
    assert len([line for line in asked if "dispatches" in line]) == 1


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
        assert "jobs" in _snippet(name), name


LEVEL = {"none": 0, "read": 1, "write": 2}


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.yml")), ids=lambda p: p.name)
def test_every_caller_here_grants_what_each_called_job_asks_for(path: Path) -> None:
    """GitHub refuses to start a call whose caller grants less than a called job asks.

    A job skipped by its ``if:`` still counts: that is why the wake is its own workflow.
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
    status = "Merge gate\\tpending\\tStrict lane (x): waiting for Full checks\\n"
    gh = (
        f'case "$*" in *pulls?state=open*) printf "{pulls}" ;; '
        f'*/commits/*) printf "{status}" ;; *"repos/o/r --jq"*) echo main ;; esac'
    )
    env = {"FILE": "gate-run.yml", "CONTEXT": "Merge gate", "DEFAULT": ""}
    env["GITHUB_EVENT_NAME"] = "schedule"
    code, asked = _bash(tmp_path, _argv("gate-refresh.yml", "refresh"), env, gh)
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
    code, asked = _bash(tmp_path, _argv("gate-refresh.yml", "refresh"), env, gh)
    assert code == 1 and not [line for line in asked if "dispatches" in line]
