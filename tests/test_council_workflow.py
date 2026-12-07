"""The Council review workflow: a run ends with a status, a failed job, or "not due".

Invariants. The job holds a token that can write a status, so it is pinned whole here:
an edit to a shell line, the environment or any other key fails a test. Only devloop
posts pending or a verdict. The job passes on devloop's word (its ``result`` output),
never on an exit code alone, since a crash exits 1 as pending does. The shell posts one
status, the failure of a run that broke, and never when devloop already wrote its own.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv
from test_gate_workflow import _find_head
from workflow_install import INSTALL
from workflow_retry import GH_API

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
#: dev-loop's own caller runs no job on a draft, or on an edit that keeps the base.
DRAFT_AND_TITLE_SKIP = (
    "${{ !github.event.pull_request.draft"
    " && (github.event.action != 'edited' || github.event.changes.base != null) }}"
)
FIND_HEAD = (
    GH_API + 'case "$PR_NUMBER" in\n'
    "  ''|*[!0-9]*) echo \"::error title=Council review::PR_NUMBER must be a number\"; exit 1 ;;\n"
    "esac\n"
    "# The head as it is now, not as the event saw it: a run that waited its turn\n"
    "# judges the current head, and a failure must be reported on that commit.\n"
    'sha="$(gh_api "repos/${GITHUB_REPOSITORY}/pulls/${PR_NUMBER}" --jq .head.sha)"\n'
    'case "$sha" in\n'
    "  *[!0-9a-f]*|'') echo \"::error title=Council review::no head commit\"; exit 1 ;;\n"
    "esac\n"
    'echo "sha=${sha}" >> "$GITHUB_OUTPUT"\n'
)
#: The council job's first step, run as the runner runs it.
HEAD_ARGV = runner_argv("council.yml", "council", "Find the head commit", FIND_HEAD)
POST = (
    "set +e\n"
    'devloop council report --post --pr "$PR_NUMBER" --repo "$GITHUB_REPOSITORY" \\\n'
    '  --run-url "$RUN_URL"\n'
    "code=$?\n"
    "set -e\n"
    'result="$(sed -n \'s/^result=//p\' "$GITHUB_OUTPUT" | tail -n 1)"\n'
    'case "${code}:${result}" in\n'
    "  0:posted | 0:kept | 0:not-due | 1:posted | 1:kept) ;;\n"
    "  *)\n"
    '    echo "::error title=Council review::the status was not judged (exit ${code}, result '
    "'${result}')\"\n"
    '    if [ -z "$result" ]; then\n'
    '      echo "::error title=Council review::devloop reported no result. A devloop older than '
    'this workflow reports none: the devloop input and the workflow must be the same release"\n'
    "    fi\n"
    "    exit 1\n"
    "    ;;\n"
    "esac\n"
)
REPORT = (
    GH_API + 'gh_api "repos/${GITHUB_REPOSITORY}/statuses/${SHA}" -f state=failure \\\n'
    '  -f "context=Council review" \\\n'
    '  -f "description=Council review could not run; re-run the job" \\\n'
    '  -f "target_url=${RUN_URL}"\n'
)
#: The council's whole job, word for word.
COUNCIL_JOB: dict[str, Any] = {
    "name": "Council review run",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 10,
    "permissions": {"contents": "read", "pull-requests": "read", "statuses": "write"},
    # One evaluation of a pull request at a time; a run is never stopped part-way.
    "concurrency": {
        "group": (
            "devloop-council-${{ github.repository }}-${{ github.event.pull_request.number }}"
        ),
        "cancel-in-progress": False,
    },
    "env": {
        "GITHUB_TOKEN": "${{ github.token }}",
        "GH_TOKEN": "${{ github.token }}",
        "PR_NUMBER": "${{ github.event.pull_request.number }}",
        "RUN_URL": (
            "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"
        ),
    },
    "steps": [
        {"name": "Find the head commit", "id": "head", "run": FIND_HEAD},
        {
            "name": "Check out the default branch (the settings and role cards that judge)",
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
            "env": {"DEVLOOP": "${{ inputs.devloop }}"},
            "run": INSTALL,
        },
        {
            "name": "Post the Council review status for the head",
            "id": "council",
            "timeout-minutes": 5,
            "run": POST,
        },
        {
            "name": "Report a run that could not check",
            "if": (
                "failure() && steps.council.outputs.result != 'could-not-check' && "
                "(steps.council.outputs.sha != '' || steps.head.outputs.sha != '')"
            ),
            "env": {"SHA": "${{ steps.council.outputs.sha || steps.head.outputs.sha }}"},
            "run": REPORT,
        },
    ],
}


def _workflow() -> dict[Any, Any]:
    """Return ``council.yml``, parsed."""
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / "council.yml").read_text(encoding="utf-8"))
    return data


def test_the_council_job_is_exactly_the_job_written_above() -> None:
    """Called, never triggered; one input; one job; no secret."""
    workflow = _workflow()
    triggers = workflow["on"] if "on" in workflow else workflow[True]
    assert set(triggers) == {"workflow_call"}
    assert set(triggers["workflow_call"]["inputs"]) == {"devloop"}
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"] == {"council": COUNCIL_JOB}
    assert "secrets" not in (WORKFLOWS / "council.yml").read_text(encoding="utf-8")


def test_the_workflow_never_marks_a_head_pending_or_passed_itself() -> None:
    """Only devloop does, after it has seen that a status is due for this head."""
    text = (WORKFLOWS / "council.yml").read_text(encoding="utf-8")
    assert "state=pending" not in text and "state=success" not in text
    assert text.count("state=") == 1 and text.count("statuses/") == 1


def _post(tmp_path: Path, code: int, written: str) -> tuple[int, str]:
    """Run the post step with a fake devloop that writes ``written`` and exits ``code``."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    output = tmp_path / "output"
    output.write_text("sha=" + "a" * 40 + "\n", encoding="utf-8")  # what an earlier line wrote
    fake = bin_dir / "devloop"
    fake.write_text(
        f'#!/bin/sh\nprintf \'%b\' "{written}" >> "$GITHUB_OUTPUT"\nexit {code}\n', encoding="utf-8"
    )
    fake.chmod(0o755)
    done = subprocess.run(
        runner_argv("council.yml", "council", "Post the Council review status for the head", POST),
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY": "o/r",
            "PR_NUMBER": "7",
            "RUN_URL": "run",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout


@pytest.mark.parametrize(
    ("code", "result"),
    [(0, "posted"), (0, "kept"), (0, "not-due"), (1, "posted"), (1, "kept")],
)
def test_the_job_passes_when_devloop_says_a_status_stands(
    tmp_path: Path, code: int, result: str
) -> None:
    """Exit 1 with a result is pending or a failed verdict: a status, not a broken run."""
    assert _post(tmp_path, code, f"result={result}\\n") == (0, "")


@pytest.mark.parametrize(
    ("code", "written"),
    [
        (1, ""),  # a traceback: exit 1 and no word
        (0, ""),
        (2, ""),
        (2, "result=could-not-check\\n"),  # devloop wrote its own failure on the head
        (137, ""),
        (0, "result=could-not-check\\n"),
        (2, "result=posted\\n"),
        (0, "result=\\n"),
        (0, "other=posted\\n"),
        (0, "result=posted\\nresult=could-not-check\\n"),  # the last word counts
    ],
)
def test_the_job_fails_when_devloop_did_not_say_so(tmp_path: Path, code: int, written: str) -> None:
    """A crash exits 1 as pending does, so the code alone never passes the job."""
    status, said = _post(tmp_path, code, written)
    assert status == 1
    assert f"::error title=Council review::the status was not judged (exit {code}, " in said
    # The hint about an older devloop is for a run that said nothing, not for one that did.
    assert ("must be the same release" in said) is (
        "result=" not in written or written == "result=\\n"
    )


def test_a_broken_run_writes_one_failure_on_the_head(tmp_path: Path) -> None:
    """The last step's one call: a failure, under the status's own name, on the commit given."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    asked = tmp_path / "asked"
    fake = bin_dir / "gh"
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{asked}"\n', encoding="utf-8")
    fake.chmod(0o755)
    done = subprocess.run(
        runner_argv("council.yml", "council", "Report a run that could not check", REPORT),
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "GITHUB_REPOSITORY": "o/r",
            "SHA": "b" * 40,
            "RUN_URL": "run",
        },
        capture_output=True,
        check=False,
    )
    assert done.returncode == 0
    assert asked.read_text(encoding="utf-8") == (
        f"api repos/o/r/statuses/{'b' * 40} -f state=failure -f context=Council review "
        "-f description=Council review could not run; re-run the job -f target_url=run\n"
    )


def test_devloop_judges_again_the_failure_this_workflow_writes() -> None:
    """The shell's text must not read as a council's verdict, or it would stay for ever."""
    from devloop.council_report import bound
    from devloop.council_status import COULD_NOT_CHECK

    for text in ("Council review could not run; re-run the job", COULD_NOT_CHECK):
        assert bound(text) is None
    assert "description=Council review could not run; re-run the job" in REPORT


def test_the_last_result_devloop_wrote_is_the_one_that_counts(tmp_path: Path) -> None:
    assert _post(tmp_path, 0, "result=could-not-check\\nresult=posted\\n") == (0, "")


def test_the_head_a_failure_is_reported_on_is_read_fresh(tmp_path: Path) -> None:
    sha = "0123456789abcdef" * 2 + "01234567"
    assert _find_head(tmp_path, "7", f"echo {sha}", HEAD_ARGV) == (
        0,
        f"sha={sha}\n",
        "api repos/o/r/pulls/7 --jq .head.sha\n",
    )


@pytest.mark.parametrize("number", ["", "7;id", "x", "-1", "7 8"])
def test_a_number_that_is_not_a_number_asks_github_nothing(tmp_path: Path, number: str) -> None:
    """The number reaches a URL, so it is checked first."""
    code, output, asked = _find_head(tmp_path, number, "echo " + "a" * 40, HEAD_ARGV)
    assert code == 1 and output == "" and asked == ""


@pytest.mark.parametrize("gh", ["exit 1", "echo", "echo null", "echo 'a b'", "echo ABC; exit 1"])
def test_a_head_that_cannot_be_read_is_a_failed_job_with_no_output(tmp_path: Path, gh: str) -> None:
    """No head, no status: the last step has nothing to report on."""
    code, output, _ = _find_head(tmp_path, "7", gh, HEAD_ARGV)
    assert code != 0 and output == ""


def _flow(name: str) -> dict[Any, Any]:
    """Return a workflow file, parsed."""
    loaded: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return loaded


def test_every_caller_shown_runs_when_a_pull_request_s_base_changes() -> None:
    """The snippet in the workflow, the one in the docs and dev-loop's own caller agree."""
    root = WORKFLOWS.parents[1]
    types = "types: [opened, synchronize, reopened, ready_for_review, edited]"
    assert types in (WORKFLOWS / "council.yml").read_text(encoding="utf-8")
    assert types in (WORKFLOWS / "council-trusted.yml").read_text(encoding="utf-8")
    assert types in (root / "docs" / "council.md").read_text(encoding="utf-8")
    from devloop.council import caller_warnings

    assert caller_warnings(root) == []


def test_dev_loops_own_council_caller_is_exactly_this() -> None:
    """The whole file: no secret, no other job, no other trigger, no wider permission.

    Not ``labeled``: a label changes nothing the council judges. ``edited`` is there
    because a change of base changes the files judged; it also fires for a new title or
    description, where devloop posts nothing new.
    """
    asked = _flow("council.yml")["jobs"]["council"]["permissions"]
    assert _flow("council-trusted.yml") == {
        "name": "Council status",
        "on": {
            "pull_request_target": {
                "types": ["opened", "synchronize", "reopened", "ready_for_review", "edited"]
            }
        },
        "permissions": {"contents": "read"},
        "jobs": {
            "council": {
                "if": DRAFT_AND_TITLE_SKIP,
                "uses": "./.github/workflows/council.yml",
                "permissions": asked,  # exactly what the called job asks for
                "with": {"devloop": "."},
            }
        },
    }
    assert asked == {"contents": "read", "pull-requests": "read", "statuses": "write"}
    assert "secrets" not in (WORKFLOWS / "council-trusted.yml").read_text(encoding="utf-8")


def test_only_one_workflow_calls_the_council_and_only_two_jobs_hold_secrets() -> None:
    """However the call is written: by path or by ``owner/repo@ref``, in either suffix."""
    callers, keyed = [], []
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in loaded["jobs"].items():
            if "/council.y" in str(job.get("uses", "")):
                callers.append(path.name)
            if "secrets" in job:
                keyed.append(f"{path.name}:{name}")
    assert callers == ["council-trusted.yml"]
    # The weekly settings check holds a read-only Administration token, used only for
    # the report's GET calls (settings-check.yml); no other job holds a secret.
    assert keyed == ["review-trusted.yml:gemini", "settings-weekly.yml:settings"]
    assert "/council.y" in "Jon-275/dev-loop/.github/workflows/council.yml@main"


def test_nothing_in_dev_loop_waits_for_the_council_status() -> None:
    """The gate counts only the workflows' own statuses: a council's verdict would never pass it."""
    from devloop.config import load_config

    config = load_config(WORKFLOWS.parents[1] / "devloop.toml")
    assert "Council review" not in config.gate.statuses
    assert "Council review" not in config.labels.wait_for


def test_the_docs_say_what_a_pending_council_status_does_not_mean() -> None:
    """Whole sentences, so none can be turned round with its words still there."""
    root = WORKFLOWS.parents[1]
    text = (root / "docs" / "council.md").read_text(encoding="utf-8")
    section = " ".join(text.split("## In dev-loop itself", 1)[1].split("\n## ", 1)[0].split())
    for sentence in [
        "A pending `Council review` means a council review is owed on this head and none is "
        "recorded.",
        "It blocks the merge: `main` requires the status (decision 0010).",
        "`Merge gate` does not count it.",
        'The job named "Council review run" passing means the status was written, not that a '
        "council reviewed anything.",
        "Not fixed: when GitHub itself moves a pull request to another base (its base "
        "branch was deleted after a merge), it has sent `edited` each time we looked "
        "(three pull requests here), but its documentation does not say so: if no run "
        "starts, re-run the job.",
        "A verdict that says it judged this change is kept whoever posted it; after a run "
        "that could not read the change, a verdict for this pull request is left whatever "
        "base and tier it names; a role card changed at the same tier does not drop a "
        "verdict; two pull requests on one commit "
        "share the status, and each one's run replaces the other's verdict with its own "
        "status; a run that times out or is cancelled writes "
        "nothing; and where the tier needs no council the status is a pass whatever a posted "
        'report says, a "not safe" one included.',
        "No status is written for a pull request that was open before the workflow existed, "
        "until its next push; for one whose base branch does not have the workflow; or for a "
        "fork's pull request on a commit that a branch here heads.",
    ]:
        assert sentence in section, sentence
    assert "not proof of the review: read the report." in " ".join(text.split())
    contributing = " ".join((root / "CONTRIBUTING.md").read_text(encoding="utf-8").split())
    assert "merged when the required checks pass and every comment is settled." in contributing
    assert "`Council review` is one of them" in contributing


def _starts(condition: str, action: str, draft: bool, base_changed: bool = False) -> bool:
    """Return whether the caller's ``if`` starts the council job for this event.

    The expression is read with the meaning GitHub gives it: ``!``, ``&&``, ``||``, and a
    missing ``changes.base`` is ``null``.
    """
    text = condition.removeprefix("${{").removesuffix("}}").strip()
    for github, python in (
        ("!github.event.pull_request.draft", "not draft"),
        ("github.event.action", "action"),
        ("github.event.changes.base != null", "base_changed"),
        ("&&", "and"),
        ("||", "or"),
        ("'", '"'),
    ):
        text = text.replace(github, python)
    names = {"draft": draft, "action": action, "base_changed": base_changed}
    started: bool = eval(text, {"__builtins__": {}}, names)  # noqa: S307 - a fixed text
    return started


@pytest.mark.parametrize(
    "action", ["opened", "synchronize", "reopened", "ready_for_review", "edited"]
)
def test_council_review_is_posted_on_every_event_that_changes_what_it_judges(
    action: str,
) -> None:
    """The required status: posted on every ready event that changes the head or base.

    Skipped only on a draft (which cannot merge, and is judged on ``ready_for_review``)
    and on an edit of the title or description, which keeps the head and the base.
    """
    condition = _flow("council-trusted.yml")["jobs"]["council"]["if"]
    assert _starts(condition, action, draft=False, base_changed=True)
    assert not _starts(condition, action, draft=True, base_changed=True)
    assert _starts(condition, action, draft=False) is (action != "edited")
    assert "ready_for_review" in _on_types("council-trusted.yml")


def _on_types(name: str) -> list[str]:
    """Return the ``pull_request_target`` types a workflow starts on."""
    trigger = _flow(name)
    types: list[str] = (trigger.get("on") or trigger[True])["pull_request_target"]["types"]
    return types


def test_a_caller_that_skips_drafts_must_run_when_one_is_made_ready(tmp_path: Path) -> None:
    from devloop.council import caller_warnings

    flows = tmp_path / ".github" / "workflows"
    flows.mkdir(parents=True)
    caller = (WORKFLOWS / "council-trusted.yml").read_text(encoding="utf-8")
    (flows / "c.yml").write_text(caller, encoding="utf-8")
    assert caller_warnings(tmp_path) == []
    (flows / "c.yml").write_text(caller.replace("ready_for_review, ", ""), encoding="utf-8")
    (warning,) = caller_warnings(tmp_path)
    assert "skips drafts but has no `ready_for_review`" in warning
    unskipped = caller.replace("ready_for_review, ", "").replace("pull_request.draft", "x")
    (flows / "c.yml").write_text(unskipped, encoding="utf-8")
    assert caller_warnings(tmp_path) == []  # no skip, no need for the event


@pytest.mark.parametrize(
    "skip",
    [
        "${{ !github.event['pull_request']['draft'] }}",
        "${{ !github.event['pull_request' ]['draft'] }}",
        "${{ !github.event[ 'pull_request' ][ 'draft' ] }}",
        "${{ github.event.pull_request.draft == false }}",
    ],
)
def test_any_spelling_of_a_draft_skip_needs_ready_for_review(tmp_path: Path, skip: str) -> None:
    from devloop.council import caller_warnings

    flows = tmp_path / ".github" / "workflows"
    flows.mkdir(parents=True)
    caller = (WORKFLOWS / "council-trusted.yml").read_text(encoding="utf-8")
    caller = caller.replace("ready_for_review, ", "")
    head, _, tail = caller.partition("jobs:\n")
    gate = f"  ready:\n    if: {skip}\n    runs-on: ubuntu-24.04\n    steps: [{{run: 'true'}}]\n"
    unskipped = tail.replace("!github.event.pull_request.draft", "true").replace(
        "  council:\n", "  council:\n    needs: ready\n", 1
    )
    (flows / "c.yml").write_text(head + "jobs:\n" + gate + unskipped, encoding="utf-8")
    (warning,) = caller_warnings(tmp_path)
    assert "skips drafts" in warning


def _caller_with(tmp_path: Path, jobs: str, needs: str) -> list[str]:
    """Return the warnings for council-trusted.yml with no draft skip and no ready event.

    ``jobs`` are added before the council job, and the council job gets ``needs``.
    """
    from devloop.council import caller_warnings

    flows = tmp_path / ".github" / "workflows"
    flows.mkdir(parents=True, exist_ok=True)
    caller = (WORKFLOWS / "council-trusted.yml").read_text(encoding="utf-8")
    head, _, tail = caller.replace("ready_for_review, ", "").partition("jobs:\n")
    tail = tail.replace("!github.event.pull_request.draft", "true")
    tail = tail.replace("  council:\n", f"  council:\n{needs}", 1)
    (flows / "c.yml").write_text(head + "jobs:\n" + jobs + tail, encoding="utf-8")
    return caller_warnings(tmp_path)


SKIP = (
    "    if: ${{ !github.event.pull_request.draft }}\n    runs-on: x\n    steps: [{run: 'true'}]\n"
)
PLAIN = "    runs-on: x\n    steps: [{run: 'true'}]\n"


def test_a_draft_skip_in_a_job_the_council_does_not_need_is_not_a_skip(tmp_path: Path) -> None:
    """The council runs on drafts here; another job that skips them needs no event."""
    assert _caller_with(tmp_path, f"  other:\n{SKIP}", "") == []
    assert _caller_with(tmp_path, f"  other:\n{SKIP}  plain:\n{PLAIN}", "    needs: plain\n") == []


@pytest.mark.parametrize(
    "needs",
    [
        "    needs: [plain, first]\n",
        "    needs:\n      - plain\n      - 'first'\n",
        "    needs:\n    - plain\n    - first\n",
        "    needs: [\n      plain, first ]\n",
    ],
)
def test_a_draft_skip_in_a_job_the_council_needs_at_any_depth_counts(
    tmp_path: Path, needs: str
) -> None:
    jobs = f"  ready:\n{SKIP}  first:\n    needs: ready\n{PLAIN}  plain:\n{PLAIN}"
    (warning,) = _caller_with(tmp_path, jobs, needs)
    assert "skips drafts" in warning


@pytest.mark.parametrize("needs", ["    needs: missing\n", "    needs: [\n      plain ]\n"])
def test_a_need_that_cannot_be_read_reads_the_whole_file(tmp_path: Path, needs: str) -> None:
    """A name not found, or a shape the reader does not know: one warning too many."""
    (warning,) = _caller_with(tmp_path, f"  other:\n{SKIP}  plain:\n{PLAIN}", needs)
    assert "skips drafts" in warning


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("  c:\n    runs-on: x\n", []),
        ("  c:\n    needs: a\n", ["a"]),
        ("  c:\n    needs: [a, 'b']\n", ["a", "b"]),
        ("  c:\n    needs:\n      - a\n      - b\n    runs-on: x\n", ["a", "b"]),
        ('  c:\n    needs:\n    - a\n    - "b"\n    runs-on: x\n', ["a", "b"]),
        ("  c:\n    needs: [\n      a, b ]\n", None),
        ("  c:\n    needs: [a,\n      b]\n", None),
        ("  c:\n    needs:\n    runs-on: x\n", None),
    ],
)
def test_needs_reads_each_shape_or_says_it_cannot(text: str, names: list[str] | None) -> None:
    from devloop.council import _needs

    assert _needs(text) == names
