"""``devloop size`` fails closed on every doubt about a pull request (decision 0030, scope).

A pull request is measured or not judged (exit 3): labels that cannot be read for one
over the limit, a re-run's stale payload labels, a head that is not a merge, a merge
that is not this pull request's, and an event other than ``pull_request`` or
``pull_request_target`` unless it is known to carry none. A run of such an event
(``push``, ``schedule`` and a few more) passes: there is nothing to measure.
``--merge REV`` measures that merge, not HEAD.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import MergeRepo, git, lines, pr_event
from test_size import CFG, FakeApi, _on_pr_branch

from devloop import github, size
from devloop.cli import main
from devloop.config import PR, Config

FIRST = {"GITHUB_RUN_ATTEMPT": "1"}
APPROVED = ("large-pr-approved",)
NOT_JUDGED = "devloop size: not judged: "
OTHER = (
    "devloop size measures pull_request and pull_request_target, not {}: only push, "
    "schedule, workflow_dispatch, release and create are known to carry no pull request."
)
HELP = (
    "Re-run the job once the GitHub API can be read (it needs GITHUB_TOKEN with "
    "pull-requests: read), or push or relabel to start a new run."
)


# 1. Unreadable labels -------------------------------------------------------------------


def test_unreadable_labels_over_the_limit_are_not_judged(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(500)})
    payload = Path(pr_event(repo))
    data = json.loads(payload.read_text(encoding="utf-8"))
    del data["pull_request"]["labels"]
    payload.write_text(json.dumps(data), encoding="utf-8")
    code, out = size.run("pull_request", str(payload), repo, CFG, FIRST)
    assert code == 3
    assert out[-1].startswith(f"{NOT_JUDGED}the labels could not be read (")
    assert out[-1].endswith(f"the size is over the limit (500 of 100), so the check fails. {HELP}")
    assert "passes" not in "\n".join(out)


def test_unreadable_labels_within_the_limit_still_pass(merge_repo: MergeRepo) -> None:
    """Labels are read only over the limit, where they matter."""
    repo = merge_repo({"a.py": lines(5)})
    code, out = size.run("pull_request", pr_event(repo), repo, CFG, {})
    assert code == 0
    assert out[-1].startswith("Within the limit: 5 of 100")


# 2. A re-run's payload labels --------------------------------------------------------


@pytest.mark.parametrize("attempt", ["2", "", None])
def test_a_rerun_does_not_trust_the_payload_labels(
    merge_repo: MergeRepo, attempt: str | None
) -> None:
    repo = merge_repo({"a.py": lines(500)})
    env = {} if attempt is None else {"GITHUB_RUN_ATTEMPT": attempt}
    code, out = size.run("pull_request", pr_event(repo, APPROVED), repo, CFG, env)
    assert code == 3
    assert out[-1].startswith(f"{NOT_JUDGED}the labels could not be read (")
    assert "a re-run does not refresh them" in out[-1]
    assert out[-1].endswith(HELP)


def test_the_first_attempt_trusts_the_payload_labels(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(500)})
    code, out = size.run("pull_request", pr_event(repo, APPROVED), repo, CFG, FIRST)
    assert code == 0
    assert "has the `large-pr-approved` label" in out[-1]


def test_current_labels_reads_the_payload_only_on_the_first_attempt(tmp_path: Path) -> None:
    payload = tmp_path / "event.json"
    pr = {"number": 7, "labels": [{"name": "large-pr-approved"}]}
    payload.write_text(json.dumps({"pull_request": pr}), encoding="utf-8")
    env = {"GITHUB_TOKEN": "tok", "GITHUB_REPOSITORY": "o/r"}
    first, _ = github.current_labels(str(payload), {**env, **FIRST}, send=FakeApi(403))
    assert first == {"large-pr-approved"}
    names, source = github.current_labels(
        str(payload), {**env, "GITHUB_RUN_ATTEMPT": "2"}, send=FakeApi(403)
    )
    assert names is None
    assert "run attempt 2" in source and "a re-run does not refresh them" in source
    api = FakeApi([[{"name": "now"}]])
    assert github.current_labels(str(payload), {**env, "GITHUB_RUN_ATTEMPT": "2"}, send=api)[0] == {
        "now"
    }


# 3. A head that is not a merge ---------------------------------------------------------


def test_a_head_that_is_not_a_merge_is_not_judged(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text(lines(5), encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "one")
    code, out = size.run("pull_request", pr_event(tmp_path, head="HEAD"), tmp_path, CFG, FIRST)
    assert code == 3
    assert out == [
        f"{NOT_JUDGED}HEAD is not a merge ref, so the pull request was not measured. "
        "Check out GitHub's merge ref for the pull request (actions/checkout does so on "
        "pull_request)."
    ]


# 4. A merge that is not this pull request's ------------------------------------------


def test_a_merge_of_another_head_is_not_judged(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(5)})
    payload = pr_event(repo, head="HEAD^1")  # names main, not the merged branch
    code, out = size.run("pull_request", payload, repo, CFG, FIRST)
    assert code == 3
    second = git(repo, "rev-parse", "HEAD^2").strip()
    named = git(repo, "rev-parse", "HEAD^1").strip()
    assert out == [
        f"{NOT_JUDGED}HEAD is a merge, but not this pull request's: its second parent is "
        f"{second}, the event's pull request head is {named}, so the pull request was not "
        "measured. Check out GitHub's merge ref for this pull request."
    ]


def test_a_head_that_shares_only_a_prefix_is_not_judged(merge_repo: MergeRepo) -> None:
    """The whole sha is compared: a head that differs after its first characters is another."""
    repo = merge_repo({"a.py": lines(5)})
    second = git(repo, "rev-parse", "HEAD^2").strip()
    other = second[:12] + ("0" if second[12] != "0" else "1") * (len(second) - 12)
    payload = Path(pr_event(repo))
    data = json.loads(payload.read_text(encoding="utf-8"))
    data["pull_request"]["head"]["sha"] = other
    payload.write_text(json.dumps(data), encoding="utf-8")
    code, out = size.run("pull_request", str(payload), repo, CFG, FIRST)
    assert code == 3
    assert "is a merge, but not this pull request's" in out[0]


def test_a_payload_with_no_head_is_not_judged(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(5)})
    code, out = size.run("pull_request", pr_event(repo, head=None), repo, CFG, FIRST)
    assert code == 3
    assert out == [
        f"{NOT_JUDGED}the event names no pull request head commit, so the merge cannot be "
        "checked as this pull request's."
    ]


def test_a_pull_request_event_with_no_payload_is_not_judged(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(5)})
    code, out = size.run("pull_request", None, repo, CFG, FIRST)
    assert code == 3
    assert out[0].startswith(f"{NOT_JUDGED}the event names no pull request head commit")


# 5. pull_request_target ----------------------------------------------------------------


def test_pull_request_target_is_measured(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(500)})
    code, out = size.run("pull_request_target", pr_event(repo), repo, CFG, FIRST)
    assert code == 1
    assert out[0].startswith("Counted: 500 changed lines")


# 6. Other events -----------------------------------------------------------------------


def test_another_event_that_carries_a_pull_request_is_not_judged(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(5)})
    code, out = size.run("pull_request_review", pr_event(repo), repo, CFG, FIRST)
    assert code == 3
    assert out == [NOT_JUDGED + OTHER.format("pull_request_review")]


def test_an_event_with_no_pull_request_still_passes(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.py": lines(500)})
    payload = repo / ".git" / "push.json"
    payload.write_text(json.dumps({"ref": "refs/heads/main"}), encoding="utf-8")
    code, out = size.run("push", str(payload), repo, CFG, FIRST)
    assert (code, out) == (0, ["devloop size: not a pull request (push); nothing to do."])


def test_an_issue_comment_on_a_pull_request_is_not_judged(merge_repo: MergeRepo) -> None:
    """``issue_comment`` carries its pull request as ``issue.pull_request``."""
    repo = merge_repo({"a.py": lines(500)})
    payload = repo / ".git" / "comment.json"
    issue = {"number": 7, "pull_request": {"url": "https://api.github.com/repos/o/r/pulls/7"}}
    payload.write_text(json.dumps({"issue": issue}), encoding="utf-8")
    code, out = size.run("issue_comment", str(payload), repo, CFG, FIRST)
    assert code == 3
    assert out == [NOT_JUDGED + OTHER.format("issue_comment")]


def test_an_issue_comment_on_an_issue_is_not_judged_either(merge_repo: MergeRepo) -> None:
    """Only events known to carry no pull request pass; issue_comment is not one."""
    repo = merge_repo({"a.py": lines(500)})
    payload = repo / ".git" / "comment.json"
    payload.write_text(json.dumps({"issue": {"number": 7}}), encoding="utf-8")
    assert size.run("issue_comment", str(payload), repo, CFG, FIRST)[0] == 3


LISTED = {
    "workflow_run": {"workflow_run": {"pull_requests": [{"number": 7}]}},
    "check_suite": {"check_suite": {"pull_requests": [{"number": 7}]}},
    "check_run": {"check_run": {"pull_requests": [{"number": 7}]}},
    "merge_group": {"merge_group": {"head_ref": "refs/heads/gh-readonly-queue/main/pr-7-abc"}},
    "pull_request_review_comment": {"comment": {"id": 1}},
    "deployment": {"deployment": {"ref": "main"}},
}


@pytest.mark.parametrize("event", sorted(LISTED))
def test_an_event_not_known_to_carry_no_pull_request_is_not_judged(
    merge_repo: MergeRepo, event: str
) -> None:
    """An event that is not measured and not known to carry no pull request is not judged.

    ``workflow_run`` and the check events list their pull requests; ``merge_group`` names
    its own only in ``head_ref``.
    """
    repo = merge_repo({"a.py": lines(500)})
    payload = repo / ".git" / "event.json"
    payload.write_text(json.dumps(LISTED[event]), encoding="utf-8")
    code, out = size.run(event, str(payload), repo, CFG, FIRST)
    assert (code, out) == (3, [NOT_JUDGED + OTHER.format(event)])


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch", "release", "create"])
def test_an_event_known_to_carry_no_pull_request_passes(merge_repo: MergeRepo, event: str) -> None:
    repo = merge_repo({"a.py": lines(500)})
    payload = repo / ".git" / "event.json"
    payload.write_text(json.dumps({"ref": "refs/heads/main"}), encoding="utf-8")
    code, out = size.run(event, str(payload), repo, CFG, FIRST)
    assert (code, out) == (0, [f"devloop size: not a pull request ({event}); nothing to do."])


def test_a_known_event_whose_payload_carries_a_pull_request_is_not_judged(
    merge_repo: MergeRepo,
) -> None:
    repo = merge_repo({"a.py": lines(500)})
    code, out = size.run("push", pr_event(repo), repo, CFG, FIRST)
    assert code == 3
    assert out == [
        f"{NOT_JUDGED}devloop size measures pull_request and pull_request_target, not "
        "push, and this event carries a pull request."
    ]


@pytest.mark.parametrize("event", ["push", "schedule"])
@pytest.mark.parametrize("unreadable", ["missing", "not json", "not an object"])
def test_another_event_whose_payload_cannot_be_read_is_not_judged(
    merge_repo: MergeRepo, event: str, unreadable: str
) -> None:
    """Whether the event carries a pull request is unknown, so it is not judged."""
    repo = merge_repo({"a.py": lines(500)})
    payload: str | None = None
    if unreadable != "missing":
        path = repo / ".git" / "event.json"
        path.write_text("{not json" if unreadable == "not json" else "[]", encoding="utf-8")
        payload = str(path)
    code, out = size.run(event, payload, repo, CFG, FIRST)
    assert code == 3
    assert out == [
        f"{NOT_JUDGED}the event payload could not be read, so whether this "
        f"{event} carries a pull request is unknown."
    ]


# 7. Local runs -------------------------------------------------------------------------


def test_a_local_run_never_reads_labels(
    merge_repo: MergeRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object) -> tuple[set[str] | None, str]:
        raise AssertionError("a local run read labels")

    monkeypatch.setattr(size, "current_labels", refuse)
    repo = _on_pr_branch(merge_repo({"a.py": lines(500)}))
    code, _ = size.run("", None, repo, CFG, {}, base="main^1")
    assert code == 1


# 8. The exit code over every combination ------------------------------------------------

EVENTS = ("pull_request", "pull_request_target", "pull_request_review", "push")
HEADS = ("this merge", "not a merge", "another merge", "no head")
LABELS = (
    "api approves",
    "api has none",
    "payload approves, attempt 1",
    "payload has none, attempt 1",
    "payload approves, attempt 2",
    "unreadable",
)


def _expected(event: str, head: str, over: bool, labels: str) -> int:
    """Return the exit code the invariants in the design give, worked out on their own."""
    if event == "push":
        return 0
    if event == "pull_request_review" or head != "this merge":
        return 3
    if not over or labels in ("api approves", "payload approves, attempt 1"):
        return 0
    if labels in ("api has none", "payload has none, attempt 1"):
        return 1
    return 3


@pytest.fixture()
def two_merges(merge_repo: MergeRepo) -> Path:
    """Return a repo whose HEAD merges ``pr`` (50 lines) and ``refs/x/other`` merges another."""
    repo = merge_repo({"a.py": lines(50)})
    git(repo, "checkout", "-q", "-b", "other", "main^1")
    (repo / "b.py").write_text(lines(50, "other"), encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "other")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "other merge", "other")
    git(repo, "update-ref", "refs/x/other", "HEAD")
    git(repo, "reset", "-q", "--hard", "HEAD^1")
    return repo


def test_the_exit_code_over_every_combination(
    two_merges: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = two_merges
    api: dict[str, object] = {}

    def read(event_path: str | None, env: dict[str, str]) -> tuple[set[str] | None, str]:
        answer = api["answer"]
        send = FakeApi(answer if isinstance(answer, (int, list)) else 403)
        return github.current_labels(event_path, {**env, "GITHUB_REPOSITORY": "o/r"}, send)

    monkeypatch.setattr(size, "current_labels", read)
    seen = []
    for event, head, over, labels in itertools.product(EVENTS, HEADS, (False, True), LABELS):
        named = APPROVED if "payload approves" in labels else ()
        payload = Path(pr_event(repo, named, head=None if head == "no head" else "HEAD^2"))
        if labels == "unreadable":
            data = json.loads(payload.read_text(encoding="utf-8"))
            del data["pull_request"]["labels"]
            payload.write_text(json.dumps(data), encoding="utf-8")
        if event == "push":
            payload.write_text(json.dumps({"ref": "refs/heads/main"}), encoding="utf-8")
        api["answer"] = {"api approves": [[{"name": APPROVED[0]}]], "api has none": [[]]}.get(
            labels, 403
        )
        env = {"GITHUB_TOKEN": "tok", "GITHUB_RUN_ATTEMPT": "2" if "attempt 2" in labels else "1"}
        merge = {"this merge": "HEAD", "not a merge": "HEAD^1", "another merge": "refs/x/other"}
        cfg = replace(CFG, pr=PR(max_lines=10 if over else 100))
        code, _ = size.run(event, str(payload), repo, cfg, env, merge=merge.get(head, "HEAD"))
        seen.append(((event, head, over, labels), code, _expected(event, head, over, labels)))
    wrong = [case for case in seen if case[1] != case[2]]
    assert wrong == []
    assert {code for _, code, _ in seen} == {0, 1, 3}


def test_the_merge_counted_is_the_one_checked_even_if_the_ref_moves(
    two_merges: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The range is the commit the check resolved, not the ref name read again later."""
    repo = two_merges
    git(repo, "update-ref", "refs/x/pr", "HEAD")
    real = size.measure

    def moved(root: Path, config: Config, revs: tuple[str, str] | None = None) -> size.Size | None:
        git(repo, "update-ref", "refs/x/pr", "refs/x/other")
        return real(root, config, revs)

    monkeypatch.setattr(size, "measure", moved)
    code, out = size.run("pull_request", pr_event(repo), repo, CFG, FIRST, merge="refs/x/pr")
    assert code == 0
    assert any(line.endswith("  a.py") for line in out)
    assert not any("b.py" in line for line in out)


# 9 and 10. --merge REV -----------------------------------------------------------------


def _unrelated_head(repo: Path) -> None:
    """Keep ``repo``'s merge as ``refs/x/pr`` and check out an unrelated commit instead."""
    git(repo, "update-ref", "refs/x/pr", "HEAD")
    git(repo, "checkout", "-q", "--orphan", "trusted")
    git(repo, "rm", "-rf", "-q", ".")
    (repo / "devloop.toml").write_text(
        '[framework]\nversion = "0.1"\n\n[pr]\nmax_lines = 10\n', encoding="utf-8"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "trusted")


def test_merge_option_measures_that_merge_not_head(
    merge_repo: MergeRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = merge_repo({"a.py": lines(50)})
    payload = pr_event(repo)
    _unrelated_head(repo)
    monkeypatch.setenv("GITHUB_EVENT_PATH", payload)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    argv = ["size", "--root", str(repo), "--event", "pull_request_target", "--merge", "refs/x/pr"]
    assert main(argv) == 1
    assert "Counted: 50 changed lines" in capsys.readouterr().out


def test_merge_option_checks_the_payload_head_on_that_merge(
    merge_repo: MergeRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = merge_repo({"a.py": lines(50)})
    payload = pr_event(repo, head="HEAD^1")
    _unrelated_head(repo)
    monkeypatch.setenv("GITHUB_EVENT_PATH", payload)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    argv = ["size", "--root", str(repo), "--event", "pull_request_target", "--merge", "refs/x/pr"]
    assert main(argv) == 3
    assert "refs/x/pr is a merge, but not this pull request's" in capsys.readouterr().out


@pytest.mark.parametrize("rev", ["-x", "--output=/tmp/p", ""])
def test_merge_option_that_looks_like_an_option_is_refused(merge_repo: MergeRepo, rev: str) -> None:
    repo = merge_repo({"a.py": lines(5)})
    code, out = size.run("pull_request", pr_event(repo), repo, CFG, FIRST, merge=rev)
    assert (code, out) == (2, [f"devloop size: {rev!r} is not a revision"])
