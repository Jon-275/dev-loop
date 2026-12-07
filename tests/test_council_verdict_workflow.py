"""dev-loop's council verdict is posted from CI, never with a maintainer's token (0035).

Invariants. The run posts only when it was dispatched on the default branch, the report
is a comment on that pull request by the person who dispatched it, the comment's text
(carriage returns removed) has the hash given, and the pull request's head is the one
given; all four are read from one copy of the comment. Every refusal fails the job and
posts nothing, so the status standing on the head stays. Nothing the comment says is
run. The job holds no secret, checks out only the default branch, and shares
council.yml's concurrency group, so a verdict and the Council status run of the same
pull request never interleave. The job passes on devloop's word, never its exit code.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
FILE = "council-verdict.yml"
HEAD = "c" * 40
BODY = '---\npr: 7\nverdict: "safe"\n---\r\n$(touch pwned) `touch pwned2` ${{ x }}\r\n'
#: The hash the docs tell a maintainer to take: of the text GitHub returns, CRs removed.
SHA = hashlib.sha256((BODY.replace("\r", "") + "\n").encode()).hexdigest()


def _flow() -> dict[Any, Any]:
    """Return the workflow, parsed."""
    loaded: dict[Any, Any] = yaml.safe_load((WORKFLOWS / FILE).read_text(encoding="utf-8"))
    return loaded


def _job() -> dict[str, Any]:
    """Return the workflow's one job."""
    jobs: dict[str, Any] = _flow()["jobs"]
    assert list(jobs) == ["verdict"]
    job: dict[str, Any] = jobs["verdict"]
    return job


def test_only_a_dispatch_starts_it_and_every_input_is_required() -> None:
    flow = _flow()
    on = flow["on"] if "on" in flow else flow[True]
    assert list(on) == ["workflow_dispatch"]
    inputs = on["workflow_dispatch"]["inputs"]
    assert list(inputs) == ["pr", "head", "comment", "sha256"]
    assert all(i["required"] is True and i["type"] == "string" for i in inputs.values())


def test_the_job_may_write_statuses_and_only_read_anything_else() -> None:
    assert _flow()["permissions"] == {}
    job = _job()
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "read",
        "statuses": "write",
    }
    text = (WORKFLOWS / FILE).read_text(encoding="utf-8")
    assert "secrets." not in text and "pull_request_target" not in text


def test_it_runs_one_at_a_time_with_the_council_status_run_of_the_same_pull_request() -> None:
    council = yaml.safe_load((WORKFLOWS / "council.yml").read_text(encoding="utf-8"))
    theirs = council["jobs"]["council"]["concurrency"]
    ours = _job()["concurrency"]
    pr = "${{ github.event.pull_request.number }}"
    assert ours["group"] == theirs["group"].replace(pr, "${{ inputs.pr }}")
    assert ours["cancel-in-progress"] is False is theirs["cancel-in-progress"]


def test_only_the_default_branch_is_checked_out_and_installed() -> None:
    steps = _job()["steps"]
    checkouts = [s for s in steps if "actions/checkout" in s.get("uses", "")]
    assert len(checkouts) == 1
    assert checkouts[0]["with"] == {
        "ref": "${{ github.event.repository.default_branch }}",
        "persist-credentials": False,
    }
    install = next(s for s in steps if s.get("name") == "Install devloop")
    assert install["env"] == {"DEVLOOP": "."}


def test_the_shell_never_posts_a_status_itself() -> None:
    """Only devloop posts, after judging the report: a refusal leaves the head as it is."""
    text = (WORKFLOWS / FILE).read_text(encoding="utf-8")
    assert "state=" not in text and "statuses/" not in text


def _fake_bin(tmp_path: Path, comment: dict[str, Any] | None, head: str) -> tuple[Path, Path]:
    """Write a fake gh that answers the comment and the head, and logs every call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    asked = tmp_path / "asked"
    asked.write_text("", encoding="utf-8")
    reply = tmp_path / "comment.json"
    reply.write_text(json.dumps(comment) if comment is not None else "", encoding="utf-8")
    comment_line = f'cat "{reply}"' if comment is not None else "exit 1"
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{asked}"\n'
        'case "$2" in\n'
        f"  */issues/comments/*) {comment_line} ;;\n"
        f"  */pulls/*) echo {head} ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    if shutil.which("sha256sum", path="/usr/bin:/bin") is None:  # macOS; the runner has it
        shim = bin_dir / "sha256sum"
        shim.write_text('#!/bin/sh\nexec shasum -a 256 "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
    return bin_dir, asked


def _comment(**changes: object) -> dict[str, Any]:
    """Return the comment GitHub would answer, by alice on #7, with ``changes``."""
    comment: dict[str, Any] = {
        "id": 99,
        "user": {"login": "alice", "type": "User"},
        "issue_url": "https://api.github.com/repos/o/r/issues/7",
        "html_url": "https://github.com/o/r/pull/7#issuecomment-99",
        "body": BODY,
    }
    comment.update(changes)
    return comment


def _request(
    tmp_path: Path,
    comment: dict[str, Any] | None = None,
    *,
    head_now: str = HEAD,
    unreadable: bool = False,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str, str]:
    """Run the "Check the request" step; return its code, output, error log and gh calls."""
    answer = None if unreadable else _comment() if comment is None else comment
    bin_dir, asked = _fake_bin(tmp_path, answer, head_now)
    output = tmp_path / "output"
    output.write_text("", encoding="utf-8")
    runner = tmp_path / "runner"
    runner.mkdir(exist_ok=True)
    values = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REPOSITORY": "o/r",
        "RUNNER_TEMP": str(runner),
        "PR_NUMBER": "7",
        "HEAD": HEAD,
        "COMMENT": "99",
        "SHA256": SHA,
        "REF": "refs/heads/main",
        "DEFAULT": "main",
        "ACTOR": "alice",
        **(env or {}),
    }
    done = subprocess.run(
        runner_argv(FILE, "verdict", "Check the request"),
        env=values,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, output.read_text(encoding="utf-8"), done.stdout, asked.read_text()


def test_a_report_vouched_for_by_its_dispatcher_is_handed_to_devloop_as_written(
    tmp_path: Path,
) -> None:
    code, output, log, asked = _request(tmp_path)
    report = tmp_path / "runner" / "council-report.md"
    assert code == 0
    assert output == f"report={report}\n"
    assert report.read_text(encoding="utf-8") == BODY.replace("\r", "") + "\n"
    assert not (tmp_path / "pwned").exists() and not (tmp_path / "pwned2").exists()
    assert asked == "api repos/o/r/issues/comments/99\napi repos/o/r/pulls/7 --jq .head.sha\n"
    assert log == f"Report: https://github.com/o/r/pull/7#issuecomment-99 (text sha256 {SHA})\n"


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"REF": "refs/heads/feat"}, "dispatched on refs/heads/feat, not the default branch"),
        ({"PR_NUMBER": "7;id"}, "pr must be a number"),
        ({"PR_NUMBER": ""}, "pr must be a number"),
        ({"COMMENT": "1 2"}, "comment must be a number"),
        ({"HEAD": "C" * 40}, "head must be 40 lowercase hex"),
        ({"HEAD": "c" * 39}, "head must be 40 lowercase hex"),
        ({"SHA256": SHA[:-1]}, "sha256 must be 64 lowercase hex"),
        ({"SHA256": SHA.upper()}, "sha256 must be 64 lowercase hex"),
    ],
)
def test_inputs_that_are_not_what_they_say_ask_github_nothing(
    tmp_path: Path, env: dict[str, str], said: str
) -> None:
    code, output, log, asked = _request(tmp_path, env=env)
    assert code == 1 and output == "" and asked == ""
    assert f"::error title=Council verdict::{said}; nothing was posted" in log


@pytest.mark.parametrize(
    ("comment", "env", "said"),
    [
        (_comment(user={"login": "bob", "type": "User"}), {}, "was not written by alice"),
        (_comment(), {"ACTOR": "bob"}, "was not written by bob"),
        (_comment(user={"login": "alice", "type": "Bot"}), {}, "was not written by alice"),
        (_comment(user=None), {}, "was not written by alice"),
        (_comment(issue_url="https://api.github.com/repos/o/r/issues/77"), {}, "is not on #7"),
        (_comment(issue_url="https://api.github.com/repos/o/x/issues/7"), {}, "is not on #7"),
        (_comment(body=None), {}, "has no text"),
        (_comment(body=BODY.replace("safe", "sane")), {}, "hashes to"),  # edited after
        (_comment(), {"SHA256": "0" * 64}, "hashes to"),
    ],
)
def test_a_comment_nobody_here_vouched_for_unchanged_is_refused(
    tmp_path: Path, comment: dict[str, Any], env: dict[str, str], said: str
) -> None:
    code, output, log, _ = _request(tmp_path, comment, env=env)
    assert code == 1 and output == ""
    assert said in log and "nothing was posted" in log


def test_a_comment_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    code, output, log, asked = _request(tmp_path, unreadable=True)
    assert code == 1 and output == ""
    assert "comment 99 could not be read" in log
    assert "pulls" not in asked


def test_a_head_that_moved_since_the_dispatch_is_refused(tmp_path: Path) -> None:
    code, output, log, _ = _request(tmp_path, head_now="d" * 40)
    assert code == 1 and output == ""
    assert f"#7's head is no longer {HEAD}" in log


POST_STEP = "Post the council's verdict"


def _post(tmp_path: Path, code: int, written: str) -> tuple[int, str, str]:
    """Run the post step with a fake devloop; return its code, log and devloop's argv."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    output, argv = tmp_path / "output", tmp_path / "argv"
    output.write_text("report=/r/council-report.md\n", encoding="utf-8")
    fake = bin_dir / "devloop"
    fake.write_text(
        f'#!/bin/sh\necho "$@" > "{argv}"\nprintf \'%b\' "{written}" >> "$GITHUB_OUTPUT"\n'
        f"exit {code}\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    done = subprocess.run(
        runner_argv(FILE, "verdict", POST_STEP),
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY": "o/r",
            "PR_NUMBER": "7",
            "REPORT": "/r/council-report.md",
            "RUN_URL": "run",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout, argv.read_text(encoding="utf-8")


@pytest.mark.parametrize(("code", "result"), [(0, "posted"), (1, "posted")])
def test_the_job_passes_when_devloop_posted_a_status(
    tmp_path: Path, code: int, result: str
) -> None:
    status, log, argv = _post(tmp_path, code, f"result={result}\\n")
    assert (status, log) == (0, "")
    assert argv == (
        "council report --post --pr 7 --repo o/r --report /r/council-report.md --run-url run\n"
    )


@pytest.mark.parametrize(
    ("code", "written"),
    [
        (1, ""),
        (0, ""),
        (2, ""),
        (2, "result=could-not-check\\n"),
        (0, "result=not-due\\n"),
        (0, "result=kept\\n"),
        (1, "result=kept\\n"),
    ],
)
def test_the_job_fails_when_devloop_did_not_post(tmp_path: Path, code: int, written: str) -> None:
    """Not due (a fork's pull request on a branch's head) posted nothing: no verdict stands.

    With a report devloop never keeps a status, so "kept" would be a word it did not say.
    """
    status, log, _ = _post(tmp_path, code, written)
    assert status == 1
    assert "::error title=Council verdict::no verdict was posted" in log


def test_the_docs_hash_the_comment_the_way_the_workflow_does() -> None:
    """A maintainer who follows the docs gets the hash the run checks."""
    command = "--jq .body | tr -d '\\r' | sha256sum"
    for doc in ("docs/council.md", "src/devloop/skills/council-review/SKILL.md"):
        assert command in (ROOT / doc).read_text(encoding="utf-8"), doc
    text = (WORKFLOWS / FILE).read_text(encoding="utf-8")
    assert "jq -r '.body' \"$comment\" | tr -d '\\r' > \"$report\"" in text
