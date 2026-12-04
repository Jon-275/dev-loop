"""The loop's GitHub side, with a fake ``gh``: what it reads, and each write it sends."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from devloop.run.api import Checks, PullRequest, WorldError
from devloop.run.github import GitHub
from devloop.task_file import Task

TASK = Task("a", "Do A", 2, ("src/*",), "make check")
PR = PullRequest(7, "open", "h" * 40)


class FakeGh:
    """Answers ``gh`` from a table of replies, and keeps every call."""

    def __init__(self, **replies: str) -> None:
        """Keep the replies, keyed by the call's first two words."""
        self.replies = replies
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> str:
        """Return the reply for ``args``; a missing reply is a failure."""
        self.calls.append(list(args))
        key = "_".join(args[:2]).replace("-", "_")
        if key == "api_graphql":
            key = "mutation" if "mutation" in args[3] else "threads"
        if key not in self.replies:
            raise WorldError(f"gh {key} failed")
        return self.replies[key]


def _pr(number: int, state: str, **change: object) -> dict[str, object]:
    """Return one pull request as ``gh pr list --json`` gives it."""
    pr = {
        "number": number,
        "state": state,
        "headRefOid": f"{number:040d}",
        "headRefName": "run/a",
        "baseRefName": "main",
        "isCrossRepository": False,
    }
    return {**pr, **change}


def _find(*prs: dict[str, object]) -> PullRequest | None:
    """Return what find_pr makes of this list."""
    return GitHub("main", "o/r", FakeGh(pr_list=json.dumps(list(prs)))).find_pr(TASK)


def test_no_pull_request_is_none() -> None:
    assert _find() is None


def test_the_open_pull_request_is_the_task_s() -> None:
    assert _find(_pr(3, "CLOSED"), _pr(5, "OPEN"), _pr(4, "MERGED")) == PullRequest(
        5, "open", f"{5:040d}"
    )
    assert _find(_pr(3, "CLOSED"), _pr(4, "MERGED")) == PullRequest(4, "merged", f"{4:040d}")


@pytest.mark.parametrize(
    "change",
    [{"headRefName": "run/ab"}, {"baseRefName": "dev"}, {"isCrossRepository": True}],
)
def test_a_pull_request_from_another_branch_base_or_fork_is_never_the_task_s(
    change: dict[str, object],
) -> None:
    assert _find(_pr(5, "OPEN", **change)) is None


def test_two_open_pull_requests_for_one_task_are_not_judged() -> None:
    with pytest.raises(WorldError, match="more than one open pull request: #5, #6"):
        _find(_pr(5, "OPEN"), _pr(6, "OPEN"))


def test_a_list_that_cannot_be_read_is_a_failure_never_none() -> None:
    with pytest.raises(WorldError):
        GitHub("main", "o/r", FakeGh(pr_list="not json")).find_pr(TASK)
    with pytest.raises(WorldError):
        _find({"number": 1})


def test_open_and_merge_name_the_branch_and_the_head() -> None:
    fake = FakeGh(pr_create="", pr_merge="")
    github = GitHub("main", "o/r", fake)
    github.open_pr(TASK, PR.head)
    github.merge(PR, PR.head)
    assert fake.calls[0][:8] == ["pr", "create", "-R", "o/r", "--base", "main", "--head", "run/a"]
    assert fake.calls[0][8:10] == ["--title", "Do A"]
    assert "Co-Authored-By" not in fake.calls[0][11] and "make check" in fake.calls[0][11]
    assert fake.calls[1] == [
        "pr",
        "merge",
        "7",
        "-R",
        "o/r",
        "--merge",
        "--match-head-commit",
        PR.head,
    ]


def _statuses(*rows: tuple[str, str, str]) -> Checks:
    """Return the checks read from these statuses, newest first."""
    lines = "".join("\t".join(row) + "\n" for row in rows)
    return GitHub("main", "o/r", FakeGh(api___paginate=lines)).checks(PR, PR.head, "Merge gate")


def test_the_newest_gate_status_from_the_workflow_account_counts() -> None:
    bot = "github-actions[bot]"
    assert _statuses() == Checks("pending", "pending")
    assert _statuses(("Merge gate", "success", bot)) == Checks("success", "pending")
    assert _statuses(("Merge gate", "failure", bot), ("Merge gate", "success", bot)).gate == (
        "failure"
    )
    assert _statuses(("Merge gate", "error", bot)).gate == "failure"
    assert _statuses(("Merge gate", "success", "someone")).gate == "pending"
    assert _statuses(("Council review", "success", bot)).council == "success"
    assert _statuses(("Council review", "success", "someone")).council == "pending"


def _threads(*threads: dict[str, object]) -> str:
    """Return a GraphQL reply holding these review threads."""
    nodes = {"pageInfo": {"hasNextPage": False}, "nodes": list(threads)}
    return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": nodes}}}})


def _thread(
    thread_id: str, *bodies: str, resolved: bool = False, association: str = "NONE"
) -> dict[str, object]:
    """Return one review thread with these comments; the first one's author is ``association``."""
    comments = [
        {"body": b, "path": "a.py", "author": {"login": "gemini"}, "authorAssociation": association}
        for b in bodies
    ]
    return {"id": thread_id, "isResolved": resolved, "comments": {"nodes": comments}}


REPO = json.dumps({"owner": {"login": "o"}, "name": "r"})


def test_a_review_session_gets_only_the_open_threads(tmp_path: Path) -> None:
    fake = FakeGh(
        repo_view=REPO, threads=_threads(_thread("T1", "x"), _thread("T2", "y", resolved=True))
    )
    handed = GitHub("main", "o/r", fake).write_threads(PR, tmp_path / "threads.json")
    assert handed == {"T1"}
    written = json.loads((tmp_path / "threads.json").read_text())
    assert [t["thread"] for t in written] == ["T1"]
    assert written[0]["comments"][0]["body"] == "x"


def test_only_labelled_replies_to_open_threads_are_posted_once(tmp_path: Path) -> None:
    threads = _threads(
        _thread("T1", "finding"),
        _thread("T2", "finding", "accepted: done before"),
        _thread("T3", "finding", resolved=True),
        _thread("T4", "an owner's thread opened after the session began"),
    )
    fake = FakeGh(repo_view=REPO, threads=threads, mutation="{}")
    replies = [
        {"thread": "T1", "reply": "accepted: fixed, @someone"},
        {"thread": "T2", "reply": "accepted: done before"},
        {"thread": "T3", "reply": "accepted: on a resolved thread"},
        {"thread": "T9", "reply": "accepted: on a thread it was not given"},
        {"thread": "T1", "reply": "fixed it"},
        {"thread": "T1", "reply": "rejected"},  # no colon: not a label rejected() reads
        {"thread": "T1", "reply": "accepted: " + "x" * 2000},
        {"thread": "T4", "reply": "accepted: done"},
    ]
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    handed = frozenset({"T1", "T2", "T3"})
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is True
    sent = [(c[5].removeprefix("thread="), c[3][6:14]) for c in fake.calls if "mutation" in str(c)]
    assert sent == [("T1", "mutation"), ("T1", "mutation"), ("T2", "mutation")]
    bodies = [c[7] for c in fake.calls if len(c) > 7 and c[6] == "-f" and c[7].startswith("body=")]
    assert bodies == ["body=accepted: fixed, `@`someone"]


def test_a_rejected_finding_is_posted_left_open_and_waits_for_the_owner(tmp_path: Path) -> None:
    fake = FakeGh(repo_view=REPO, threads=_threads(_thread("T1", "finding")), mutation="{}")
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": "rejected: no"}]))
    handed = frozenset({"T1"})
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is False
    assert sum("resolveReviewThread" in str(c) for c in fake.calls) == 0


def test_no_replies_file_is_nothing_to_post(tmp_path: Path) -> None:
    fake = FakeGh()
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", frozenset()) is True
    assert fake.calls == []


def test_more_threads_than_one_page_are_not_judged(tmp_path: Path) -> None:
    reply = json.loads(_threads())
    reply["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"]["hasNextPage"] = True
    fake = FakeGh(repo_view=REPO, threads=json.dumps(reply))
    with pytest.raises(WorldError, match="more than 100 review threads"):
        GitHub("main", "o/r", fake).write_threads(PR, tmp_path / "t.json")


def test_a_reply_links_and_mentions_nothing_and_a_maintainer_s_thread_stays_open(
    tmp_path: Path,
) -> None:
    owner = _thread("T1", "do not merge yet", association="OWNER")
    fake = FakeGh(threads=_threads(owner), mutation="{}")
    reply = "accepted: see #12, @x and ![i](https://x.example/a.png) https://y.example"
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": reply}]))
    GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", frozenset({"T1"}))
    bodies = [c[7] for c in fake.calls if len(c) > 7 and c[7].startswith("body=")]
    assert bodies == ["body=accepted: see `#`12, `@`x and (link removed) (link removed)"]
    assert sum("resolveReviewThread" in str(c) for c in fake.calls) == 0


def test_gh_runs_in_the_clone_and_names_its_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devloop.run import github

    seen: list[tuple[list[str], Path | None]] = []

    def fake(args: Sequence[str], cwd: Path | None = None) -> str:
        seen.append((list(args), cwd))
        return "[]"

    monkeypatch.setattr(github, "gh", fake)
    clone = github.for_clone(tmp_path, "main", "git@github.com:o/r.git")
    assert clone.find_pr(TASK) is None
    assert seen[0][1] == tmp_path and seen[0][0][2:4] == ["-R", "o/r"]
    with pytest.raises(WorldError, match="not a repository on github.com"):
        github.for_clone(tmp_path, "main", "/somewhere/else.git")


def test_a_rejection_on_github_is_seen_and_a_resolved_one_is_not() -> None:
    threads = _threads(
        _thread("T1", "finding", "accepted: ok"),
        _thread("T2", "finding", "rejected: no", resolved=True),
    )
    assert GitHub("main", "o/r", FakeGh(threads=threads)).rejected(PR) is False
    threads = _threads(_thread("T1", "finding", "rejected: wrong"))
    assert GitHub("main", "o/r", FakeGh(threads=threads)).rejected(PR) is True


@pytest.mark.parametrize(
    "link", ["<img src=//x.example/a.png>", "//x.example/a.png", "ftp://x.example/a"]
)
def test_links_of_every_form_are_dropped(link: str, tmp_path: Path) -> None:
    fake = FakeGh(threads=_threads(_thread("T1", "finding")), mutation="{}")
    reply = f"accepted: see {link}"
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": reply}]))
    GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", frozenset({"T1"}))
    bodies = [c[7] for c in fake.calls if len(c) > 7 and c[7].startswith("body=")]
    assert bodies == ["body=accepted: see (link removed)"]


def test_a_thread_longer_than_one_page_of_comments_is_not_judged() -> None:
    """A rejection past the 50th comment would not be seen: the read stops instead."""
    long = _thread("T1", "finding")
    long["comments"] = {"pageInfo": {"hasNextPage": True}, "nodes": []}
    with pytest.raises(WorldError, match="more than 50 comments"):
        GitHub("main", "o/r", FakeGh(threads=_threads(long))).rejected(PR)


def test_the_same_reply_twice_in_one_file_is_posted_once(tmp_path: Path) -> None:
    """A thread gets one copy of a reply, and is resolved once, however often it is listed."""
    fake = FakeGh(
        threads=_threads(_thread("T1", "finding"), _thread("T2", "finding")), mutation="{}"
    )
    replies = [
        {"thread": "T1", "reply": "rejected: it is right as it is"},
        {"thread": "T1", "reply": "rejected: it is right as it is"},
        {"thread": "T2", "reply": "accepted: fixed"},
        {"thread": "T2", "reply": "accepted: fixed"},
    ]
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    handed = frozenset({"T1", "T2"})
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is False
    sent = [c[5].removeprefix("thread=") for c in fake.calls if "mutation" in str(c)]
    assert sent == ["T1", "T2", "T2"]  # T1's reply; T2's reply and its resolution


def test_an_ssh_host_alias_for_github_is_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Host github-work`` with ``HostName github.com`` is GitHub, as git reaches it."""
    from devloop.run import github

    asked: list[list[str]] = []

    def ssh(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        """Answer ``ssh -G`` as an ssh config with the alias would."""
        asked.append(args)
        return subprocess.CompletedProcess(args, 0, "user git\nhostname github.com\n", "")

    monkeypatch.setattr(github, "gh", lambda args, cwd=None: "[]")
    clone = github.for_clone(tmp_path, "main", "git@github-work:o/r.git", run=ssh)
    assert clone.find_pr(TASK) is None and asked == [["ssh", "-G", "--", "github-work"]]


def test_one_reply_per_thread_and_a_rejected_thread_is_never_resolved(tmp_path: Path) -> None:
    """A rejection anywhere in the file wins its thread; only the first reply is posted."""
    fake = FakeGh(
        threads=_threads(_thread("T1", "finding"), _thread("T2", "finding")), mutation="{}"
    )
    replies = [
        {"thread": "T1", "reply": "accepted: fixed"},
        {"thread": "T1", "reply": "rejected: it is right as it is"},
        {"thread": "T2", "reply": "accepted: fixed"},
        {"thread": "T2", "reply": "accepted: fixed, and more"},
    ]
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    handed = frozenset({"T1", "T2"})
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is False
    bodies = [c[7] for c in fake.calls if len(c) > 7 and c[7].startswith("body=")]
    assert bodies == ["body=rejected: it is right as it is", "body=accepted: fixed"]
    resolved = [c[5] for c in fake.calls if "resolveReviewThread" in str(c)]
    assert resolved == ["thread=T2"]


def test_an_overlong_rejection_is_cut_and_still_rejects(tmp_path: Path) -> None:
    """Never dropped and read as no rejection at all; an overlong acceptance is dropped."""
    fake = FakeGh(
        threads=_threads(_thread("T1", "finding"), _thread("T2", "finding")), mutation="{}"
    )
    replies = [
        {"thread": "T1", "reply": "rejected: " + "x" * 3000},
        {"thread": "T2", "reply": "accepted: " + "x" * 3000},
    ]
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    handed = frozenset({"T1", "T2"})
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is False
    bodies = [c[7] for c in fake.calls if len(c) > 7 and c[7].startswith("body=")]
    assert len(bodies) == 1 and bodies[0].endswith(" (cut)") and len(bodies[0]) == 5 + 2000
    assert not [c for c in fake.calls if "resolveReviewThread" in str(c)]
