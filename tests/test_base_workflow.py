"""The Base check workflow: a run ends with what devloop posted, or a failed job.

Invariants. The job holds a token that can write a status, so it is pinned whole here.
Only devloop posts pending or success, and the job passes on devloop's word (``result``),
never on an exit code alone. Runs for one pull request wait in a queue of up to 100.
The shell posts one thing, the failure of a run that could not say what it did, and that
text is devloop's own (:func:`devloop.base_check.fallback`): a mark of the event's base
on the event's own head where a check ran, and for a fork never on a commit a branch here
is known to head.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv
from workflow_install import INSTALL
from workflow_retry import GH_API

from devloop import base_check as bc
from devloop.base_record import NONE, Record, write

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
EVENTS = ["opened", "synchronize", "reopened", "ready_for_review", "edited", "labeled", "unlabeled"]
HEAD, BASE, NAMED = "a" * 40, "b" * 40, "c" * 40
POST = (
    "set +e\n"
    'devloop base --pr "$PR_NUMBER" --event "$EVENT" --head "$HEAD_SHA" --base "$BASE_SHA" \\\n'
    '  --base-ref="$BASE_REF" --repo "$GITHUB_REPOSITORY" --run-url "$RUN_URL"\n'
    "code=$?\n"
    "set -e\n"
    'result="$(sed -n \'s/^result=//p\' "$GITHUB_OUTPUT" | tail -n 1)"\n'
    'case "${code}:${result}" in\n'
    "  0:posted | 0:kept | 0:not-due) ;;\n"
    "  *)\n"
    '    echo "::error title=Base check::the status was not judged (exit ${code}, result '
    "'${result}')\"\n"
    '    if [ -z "$result" ]; then\n'
    '      echo "::error title=Base check::devloop reported no result. If it printed no error '
    "above, it is older than this workflow: the devloop input and the workflow must be the same "
    'release"\n'
    "    fi\n"
    "    exit 1\n"
    "    ;;\n"
    "esac\n"
)
REPORT = (
    GH_API + 'full() { case "$1" in *[!0-9a-f]*) return 1 ;; esac; [ "${#1}" -eq 40 ]; }\n'
    'case "$PR_NUMBER" in\n'
    "  ''|*[!0-9]*) echo \"::error title=Base check::PR_NUMBER must be a number\"; exit 1 ;;\n"
    "esac\n"
    'text="Base check could not check this head; see the run [#${PR_NUMBER} none '
    '0000000000000000000000000000000000000000]"\n'
    'on="${SHA:-$HEAD_SHA}"\n'
    'case "$EVENT" in\n'
    "  opened | synchronize | reopened | ready_for_review | labeled | unlabeled)\n"
    '    if full "$BASE_SHA"; then\n'
    "      # The event's base commit and branch as one digest, as devloop writes it:\n"
    "      # a later run that knows both reads the branch's tip and settles it.\n"
    "      # The step has no pipefail: cut decides the pipe's status, so the digest is\n"
    "      # checked. With none, a bare failure would forget that a check ran on this\n"
    "      # base: the head gets the record that only a push clears.\n"
    """      at="$(printf '%s\\n%s' "$BASE_SHA" "$BASE_REF" | shasum -a 256 | cut -c1-40)"\n"""
    '      if full "$at"; then\n'
    "        text=\"could not settle a base this head's checks ran against: re-run the job "
    '[#${PR_NUMBER} at ${at}]"\n'
    "      else\n"
    "        echo \"::error title=Base check::could not compute the digest of this event's base: "
    'only a push to the pull request clears its Base check"\n'
    '        text="checks ran against bases that cannot stand for one another: update the branch '
    '[#${PR_NUMBER} tip 0000000000000000000000000000000000000000]"\n'
    "      fi\n"
    '      on="$HEAD_SHA"\n'
    "    fi\n"
    "    ;;\n"
    "esac\n"
    'if ! full "$on"; then echo "::error title=Base check::no head commit"; exit 1; fi\n'
    'if [ "$HEAD_REPO" != "$GITHUB_REPOSITORY" ]; then\n'
    "  # A fork's pull request: never on a commit that a branch here heads. A read\n"
    "  # that fails posts: a failure grants nothing.\n"
    '  heads="$(gh_api "repos/${GITHUB_REPOSITORY}/commits/${on}/branches-where-head" '
    '--jq length)" || heads=0\n'
    '  if [ "$heads" != "0" ]; then\n'
    '    echo "::notice title=Base check::No status written: a branch here heads that commit"\n'
    "    exit 0\n"
    "  fi\n"
    "fi\n"
    'gh_api "repos/${GITHUB_REPOSITORY}/statuses/${on}" -f state=failure \\\n'
    '  -f "context=Base check" \\\n'
    '  -f "description=${text}" \\\n'
    '  -f "target_url=${RUN_URL}"\n'
)
#: The whole job, word for word.
BASE_JOB: dict[str, Any] = {
    "name": "Base check run",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 10,
    "permissions": {"contents": "read", "pull-requests": "read", "statuses": "write"},
    # One at a time for a pull request, and no waiting run dropped.
    "concurrency": {
        "group": "devloop-base-${{ github.repository }}-${{ github.event.pull_request.number }}",
        "queue": "max",
    },
    "env": {
        "GITHUB_TOKEN": "${{ github.token }}",
        "GH_TOKEN": "${{ github.token }}",
        "PR_NUMBER": "${{ github.event.pull_request.number }}",
        "EVENT": "${{ github.event.action }}",
        "HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
        "BASE_SHA": "${{ github.event.pull_request.base.sha }}",
        "BASE_REF": "${{ github.event.pull_request.base.ref }}",
        "HEAD_REPO": "${{ github.event.pull_request.head.repo.full_name }}",
        "RUN_URL": (
            "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"
        ),
    },
    "steps": [
        {
            "name": "Check out the default branch (the code that judges)",
            "uses": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "with": {
                "ref": "${{ github.event.repository.default_branch }}",
                "persist-credentials": False,
            },
        },
        {
            "uses": "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d",
            "with": {"version": "0.13.7", "python-version": "3.12.14", "enable-cache": False},
        },
        {
            "name": "Install devloop",
            "timeout-minutes": 4,
            "env": {"DEVLOOP": "${{ inputs.devloop }}"},
            "run": INSTALL,
        },
        {
            "name": "Post the Base check status for the head",
            "id": "base",
            "timeout-minutes": 5,
            "run": POST,
        },
        {
            "name": "Report a run that could not check",
            "if": "failure() || cancelled()",
            "env": {"SHA": "${{ steps.base.outputs.sha }}"},
            "run": REPORT,
        },
    ],
}


def _flow(name: str) -> dict[Any, Any]:
    """Return a workflow file, parsed."""
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def test_the_base_job_is_exactly_the_job_written_above() -> None:
    """Called, never triggered; one input; one job; no secret; nothing skipped by a condition."""
    workflow = _flow("base.yml")
    triggers = workflow["on"] if "on" in workflow else workflow[True]
    assert set(workflow) - {"on", True} == {"name", "permissions", "jobs"}  # no other key
    assert set(triggers) == {"workflow_call"}
    assert set(triggers["workflow_call"]["inputs"]) == {"devloop"}
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"] == {"base": BASE_JOB}
    text = (WORKFLOWS / "base.yml").read_text(encoding="utf-8")
    assert "secrets" not in text and "state=pending" not in text and "state=success" not in text
    assert text.count("state=") == 1 and text.count("/statuses/") == 1


def test_dev_loops_own_caller_is_exactly_this_and_nothing_else_names_the_status() -> None:
    """Every event that runs a check, and ``edited``; no secret; the gate last, bound by name.

    The run-name names only the pull request's number: the merge gate binds the base
    job's check run to this file and number through it (decision 0033). The last job
    wakes the gate once the status is posted; the base.yml call is what shows the run is
    the default branch's.
    """
    asked = BASE_JOB["permissions"]
    flow = _flow("base-trusted.yml")
    assert list(flow["jobs"]) == ["base", "gate"]
    assert flow == {
        "name": "Base status",
        "run-name": "Base status #${{ github.event.pull_request.number }}",
        "on": {"pull_request_target": {"types": EVENTS}},
        "permissions": {"contents": "read"},
        "jobs": {
            "base": {
                "uses": "./.github/workflows/base.yml",
                "permissions": asked,
                "with": {"devloop": "."},
            },
            "gate": {
                "needs": ["base"],
                "if": "always()",
                "uses": "./.github/workflows/gate-bound.yml",
                "permissions": {
                    "actions": "read",
                    "checks": "read",
                    "contents": "read",
                    "pull-requests": "read",
                    "statuses": "write",
                },
                "with": {"devloop": "."},
            },
        },
    }
    assert sorted(EVENTS) == sorted(bc.EVENTS)  # the command knows exactly the events sent
    callers = [
        path.name
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        if "/base.yml" in path.read_text(encoding="utf-8") and path.name != "base.yml"
    ]
    assert callers == ["base-trusted.yml"]


def _post(tmp_path: Path, code: int, written: str) -> tuple[int, str]:
    """Run the post step with a fake devloop that writes ``written`` and exits ``code``."""
    bin_dir, output = tmp_path / "bin", tmp_path / "output"
    bin_dir.mkdir(exist_ok=True)
    output.write_text("", encoding="utf-8")
    fake = bin_dir / "devloop"
    fake.write_text(
        f'#!/bin/sh\nprintf \'%b\' "{written}" >> "$GITHUB_OUTPUT"\nexit {code}\n', encoding="utf-8"
    )
    fake.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_OUTPUT": str(output), "PR_NUMBER": "7"}
    env |= {"EVENT": "edited", "HEAD_SHA": HEAD, "BASE_SHA": BASE, "RUN_URL": "run"}
    env |= {"BASE_REF": "main"}
    done = subprocess.run(
        runner_argv("base.yml", "base", "Post the Base check status for the head", POST),
        env={**env, "GITHUB_REPOSITORY": "o/r"},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout


@pytest.mark.parametrize("result", ["posted", "kept", "not-due"])
def test_the_job_passes_only_when_devloop_says_what_it_did(tmp_path: Path, result: str) -> None:
    assert _post(tmp_path, 0, f"sha={HEAD}\\nresult={result}\\n") == (0, "")


@pytest.mark.parametrize(
    ("code", "written"),
    [
        (1, ""),
        (0, ""),
        (2, ""),
        (2, "result=could-not-check\\n"),
        (0, "result=could-not-check\\n"),
        (1, "result=posted\\n"),
        (2, "result=kept\\n"),
        (0, "result=posted\\nresult=could-not-check\\n"),
    ],
)
def test_the_job_fails_when_devloop_did_not_say_so(tmp_path: Path, code: int, written: str) -> None:
    """Unlike the council's, no exit but 0 passes: a posted failure is 0 here."""
    status, said = _post(tmp_path, code, written)
    assert status == 1 and f"the status was not judged (exit {code}, " in said


def _report(tmp_path: Path, heads: str = "0", **env: str) -> tuple[int, str, str]:
    """Run the last step against a fake ``gh``; return its exit, its output and the calls."""
    bin_dir, asked = tmp_path / "bin", tmp_path / "asked"
    bin_dir.mkdir(exist_ok=True)
    asked.write_text("", encoding="utf-8")
    fake = bin_dir / "gh"
    read = f'[ "{heads}" = fail ] && exit 1; echo "{heads}"'
    script = (
        f'#!/bin/sh\necho "$@" >> "{asked}"\ncase "$*" in *branches-where-head*) {read} ;; esac\n'
    )
    fake.write_text(script, encoding="utf-8")
    fake.chmod(0o755)
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GITHUB_REPOSITORY": "o/r", "RUN_URL": "run"}
    base |= {"PR_NUMBER": "7", "EVENT": "labeled", "HEAD_SHA": HEAD, "BASE_SHA": BASE}
    base |= {"BASE_REF": "main"}
    done = subprocess.run(
        runner_argv("base.yml", "base", "Report a run that could not check", REPORT),
        env={**base, "HEAD_REPO": "o/r", "SHA": NAMED, **env},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout, asked.read_text(encoding="utf-8")


def _posted(on: str, text: str) -> str:
    """Return the one call that posts ``text`` as a failure on commit ``on``."""
    return (
        f"api repos/o/r/statuses/{on} -f state=failure -f context=Base check "
        f"-f description={text} -f target_url=run\n"
    )


@pytest.mark.parametrize("event", EVENTS)
@pytest.mark.parametrize(
    "base", [BASE, "main", "", "g" * 40], ids=["commit", "name", "none", "not-hex"]
)
def test_the_last_step_posts_what_devloop_s_fallback_says(
    tmp_path: Path, event: str, base: str
) -> None:
    """A mark on the event's own head where a check ran; else could not check, on the head named.

    That failure names only the pull request (``none``).
    """
    marked = event != "edited" and base == BASE
    for ref in ("main", "release/1.x", "a#b$(touch x);`id`&z=1", "-x"):  # the author's choice
        text = bc.fallback(7, event, base, ref) if marked else bc.unrecorded(bc.COULD_NOT, 7)
        code, _, asked = _report(tmp_path, EVENT=event, BASE_SHA=base, BASE_REF=ref)
        assert (code, asked) == (0, _posted(HEAD if marked else NAMED, text)), ref
        assert ref not in asked or ref == "main"  # the name itself is never written
    text = bc.fallback(7, event, base, "main") if marked else bc.unrecorded(bc.COULD_NOT, 7)
    assert _report(tmp_path, EVENT=event, BASE_SHA=base, SHA="")[2] == _posted(HEAD, text)
    assert not (tmp_path / "x").exists() and not Path("x").exists()  # nothing in the name ran


@pytest.mark.parametrize("event", bc.JUDGED)
def test_a_digest_that_cannot_be_made_marks_the_head_for_a_push_not_a_bare_failure(
    tmp_path: Path, event: str
) -> None:
    """No shasum: the pipe's status is cut's, so the step checks the digest itself.

    A bare failure would forget that a check ran on this base, and a later run could
    settle an older record to a pass; the record that only a push clears cannot.
    """
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "shasum").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (tmp_path / "bin" / "shasum").chmod(0o755)
    code, said, asked = _report(tmp_path, EVENT=event)
    assert (code, asked) == (0, _posted(HEAD, write(bc.MIXED, Record(7, NONE))))
    assert "::error title=Base check::could not compute the digest" in said


@pytest.mark.parametrize(
    ("heads", "posts"),
    [("0", True), ("2", False), ("fail", True)],
    ids=["free", "headed", "unread"],
)
def test_a_fork_s_failure_never_lands_on_a_commit_a_branch_here_heads(
    tmp_path: Path, heads: str, posts: bool
) -> None:
    code, said, asked = _report(tmp_path, heads, HEAD_REPO="stranger/r")
    assert code == 0 and asked.count("branches-where-head") in (1, 3)  # one read, or its retries
    assert (f"statuses/{HEAD}" in asked) is posts
    assert ("No status written" in said) is not posts


@pytest.mark.parametrize(
    "env", [{"PR_NUMBER": "7; rm"}, {"HEAD_SHA": "x", "SHA": ""}, {"HEAD_SHA": "g" * 40, "SHA": ""}]
)
def test_the_last_step_posts_nothing_it_cannot_name(tmp_path: Path, env: dict[str, str]) -> None:
    code, _, asked = _report(tmp_path, EVENT="edited", **env)
    assert code == 1 and asked == ""
