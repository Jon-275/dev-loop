"""The loop's GitHub side, with a fake ``gh``: what it reads, and each write it sends."""

from __future__ import annotations

import importlib
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from devloop.run.api import Checks, PullRequest, Status, WorldError
from devloop.run.github import GitHub, render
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


BASE = "b" * 40
#: The ``gh`` call that reads the merge base of the pull request's head with its base.
COMPARE = f"api_repos/o/r/compare/main...{PR.head}"


def _statuses(*rows: tuple[str, ...], merge_base: str = BASE, tier: int = 1) -> Checks:
    """Return the checks read from these statuses, newest first: context, state, author, text."""
    lines = "".join("\t".join((*row, "")[:4]) + "\n" for row in rows)
    fake = FakeGh(api___paginate=lines, **{COMPARE: merge_base + "\n"})
    return GitHub("main", "o/r", fake).checks(PR, PR.head, "Merge gate", tier)


BOT = "github-actions[bot]"


def test_the_newest_gate_status_from_the_workflow_account_counts() -> None:
    bot = BOT
    assert _statuses() == Checks("pending", "pending")
    assert _statuses(("Merge gate", "success", bot)) == Checks("success", "pending")
    assert _statuses(("Merge gate", "failure", bot), ("Merge gate", "success", bot)).gate == (
        "failure"
    )
    assert _statuses(("Merge gate", "error", bot)).gate == "failure"
    assert _statuses(("Merge gate", "success", "someone")).gate == "pending"
    assert _statuses(("Council review", "success", bot)).council == "success"
    assert _statuses(("Council review", "success", "someone")).council == "pending"


def _verdict(said: str = "safe: P0 0, P1 0", pr: int = 7, base: str = BASE, tier: int = 1) -> str:
    """Return a council's verdict as ``devloop council report --post`` writes it."""
    return f"{said} [#{pr} base {base} tier {tier}]"


@pytest.mark.parametrize("state", ["success", "failure"])
def test_a_council_verdict_a_maintainer_posted_for_this_change_counts(state: Status) -> None:
    """The workflow keeps it rather than posting again, so it is the newest status."""
    said = _verdict("safe: P0 0" if state == "success" else "not safe: P0 1")
    rows = [("Council review", state, "owner", said), ("Council review", "pending", BOT)]
    assert _statuses(*rows) == Checks("pending", state)
    assert _statuses(("Merge gate", "success", "owner", said), *rows).gate == "pending"


@pytest.mark.parametrize(
    "said",
    [
        "safe: P0 0, P1 0",  # no binding: posted by hand, or by an older devloop
        _verdict(pr=8),  # another pull request's
        _verdict(base="c" * 40),  # judged against another merge base
        _verdict("council review not required"),  # not a verdict
        _verdict("not safe: P0 1"),  # a failure's words on a success
    ],
)
def test_a_council_status_not_bound_to_this_change_is_never_a_pass(said: str) -> None:
    rows = [("Council review", "success", "owner", said), ("Council review", "success", BOT)]
    assert _statuses(*rows).council == "pending"


@pytest.mark.parametrize(("judged", "change"), [(3, 1), (2, 1), (1, 2), (3, 2)])
def test_a_council_verdict_for_another_tier_is_never_a_pass(judged: int, change: int) -> None:
    """As CI keeps it: a verdict judged at another tier may have summoned other reviewers."""
    row = ("Council review", "success", "owner", _verdict(tier=judged))
    assert _statuses(row, tier=change).council == "pending"
    row = ("Council review", "success", "owner", _verdict(tier=change))
    assert _statuses(row, tier=change).council == "success"


def test_the_newest_council_status_decides_and_a_bad_merge_base_is_not_judged() -> None:
    newer = ("Council review", "pending", BOT, "no council report")
    assert _statuses(newer, ("Council review", "success", "owner", _verdict())).council == (
        "pending"
    )
    with pytest.raises(WorldError, match="merge base"):
        _statuses(("Council review", "success", "owner", _verdict()), merge_base="main")
    fake = FakeGh(api___paginate=f"Merge gate\tsuccess\t{BOT}\n")
    with pytest.raises(WorldError, match="cannot be read"):
        GitHub("main", "o/r", fake).checks(PR, PR.head, "Merge gate", 1)


def _threads(*threads: dict[str, object]) -> str:
    """Return a GraphQL reply holding these review threads."""
    nodes = {"pageInfo": {"hasNextPage": False}, "nodes": list(threads)}
    return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": nodes}}}})


def _thread(
    thread_id: str, *bodies: str, resolved: bool = False, association: str = "NONE"
) -> dict[str, object]:
    """Return one review thread with these comments; the first one's author is ``association``."""
    comments = [
        {
            "id": f"{thread_id}c{n}",
            "body": b,
            "path": "a.py",
            "author": {"login": "gemini"},
            "authorAssociation": association,
        }
        for n, b in enumerate(bodies, 1)
    ]
    return {"id": thread_id, "isResolved": resolved, "comments": {"nodes": comments}}


def _posted(fake: FakeGh) -> list[str]:
    """Return the bodies of the replies ``fake`` was asked to post."""
    return [c[7].removeprefix("body=") for c in fake.calls if len(c) > 7 and "mutation" in c[3]]


def _resolved(fake: FakeGh) -> int:
    """Return how many threads ``fake`` was asked to resolve."""
    return sum("resolveReviewThread" in str(c) for c in fake.calls)


REPO = json.dumps({"owner": {"login": "o"}, "name": "r"})


def test_a_review_session_gets_only_the_open_threads(tmp_path: Path) -> None:
    fake = FakeGh(
        repo_view=REPO, threads=_threads(_thread("T1", "x"), _thread("T2", "y", resolved=True))
    )
    handed = GitHub("main", "o/r", fake).write_threads(PR, tmp_path / "threads.json")
    assert handed == {"T1": "T1c1"}  # each thread's last comment when it was handed
    written = json.loads((tmp_path / "threads.json").read_text())
    assert [t["thread"] for t in written] == ["T1"]
    assert written[0]["comments"][0]["body"] == "x"


def test_a_rejected_finding_is_posted_left_open_and_waits_for_the_owner(tmp_path: Path) -> None:
    fake = FakeGh(repo_view=REPO, threads=_threads(_thread("T1", "finding")), mutation="{}")
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": "rejected: no"}]))
    handed = {"T1": "T1c1"}
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is False
    assert sum("resolveReviewThread" in str(c) for c in fake.calls) == 0


def test_no_replies_file_is_nothing_to_post(tmp_path: Path) -> None:
    fake = FakeGh()
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", {}) is True
    assert fake.calls == []


@pytest.mark.parametrize("kind", ["not utf-8", "a folder"])
def test_a_replies_file_that_cannot_be_read_is_a_world_error(tmp_path: Path, kind: str) -> None:
    """An unreadable replies file stops the loop as not judged, never as a crash."""
    fake = FakeGh(threads=_threads(_thread("T1", "finding")), mutation="{}")
    path = tmp_path / "replies.json"
    if kind == "a folder":
        path.mkdir()
    else:
        path.write_bytes(b'[{"thread": "T1", "reply": "accepted: \xff"}]')
    with pytest.raises(WorldError, match="cannot be read"):
        GitHub("main", "o/r", fake).replies(PR, path, {"T1": "T1c1"})
    assert not [c for c in fake.calls if "mutation" in str(c)]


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
    GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", {"T1": "T1c1"})
    text = "see #12, @x and ![i](https://x.example/a.png) https://y.example"
    assert _posted(fake) == [f"accepted:\n\n```text\n{text}\n```"]
    assert _resolved(fake) == 0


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
    "text",
    [
        "see [details][d]\n\n[d]: /owner/repo/issues/1",  # a reference link
        "see [details](/owner/repo/issues/1) and ![i](//x.example/a.png)",  # inline links
        "see <https://x.example/a> and https://y.example, www.z.example, a@b.example",
        "<img src=//x.example/a.png> <a href=x>y</a>, @someone #12",
        "List<str> a//b ``` and ````` close early?\n```\n[d]: /x\n~~~",  # no fence ends it
        "rejected://evil",
    ],
)
def test_a_reply_renders_no_link_and_its_label_reads_back(text: str, tmp_path: Path) -> None:
    """The reply is the label, then the text whole in one fence longer than any it holds."""
    for label in ("accepted", "rejected"):
        fake = FakeGh(threads=_threads(_thread("T1", "finding")), mutation="{}")
        reply = f"{label}: {text}"
        (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": reply}]))
        GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", {"T1": "T1c1"})
        [body] = _posted(fake)
        head, fence, rest = body.partition("\n\n")[2].partition("text\n")
        assert body.startswith(f"{label}:\n\n") and set(head) == {"`"} and len(head) >= 3
        assert rest == f"{text}\n{head}" and head not in text and fence
        html = importlib.import_module("markdown").markdown(body, extensions=["fenced_code"])
        assert "<a" not in html and "<img" not in html
        posted = _threads(_thread("T1", "finding", body))
        assert GitHub("main", "o/r", FakeGh(threads=posted)).rejected(PR) is (label == "rejected")


def test_a_thread_longer_than_one_page_of_comments_is_not_judged() -> None:
    """A rejection past the 50th comment would not be seen: the read stops instead."""
    long = _thread("T1", "finding")
    long["comments"] = {"pageInfo": {"hasNextPage": True}, "nodes": []}
    with pytest.raises(WorldError, match="more than 50 comments"):
        GitHub("main", "o/r", FakeGh(threads=_threads(long))).rejected(PR)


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
    handed = {"T1": "T1c1", "T2": "T2c1"}
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is False
    [body] = _posted(fake)
    assert body.endswith(" (cut)\n```") and body.startswith("rejected:")
    assert len(body.split("\n")[3]) == 2000 - len("rejected: ")
    assert _resolved(fake) == 0


def test_only_labelled_replies_to_open_threads_are_posted_once(tmp_path: Path) -> None:
    threads = _threads(
        _thread("T1", "finding"),
        _thread("T2", "finding", render("accepted: done before")),
        _thread("T3", "finding", resolved=True),
        _thread("T5", "finding"),
    )
    fake = FakeGh(repo_view=REPO, threads=threads, mutation="{}")
    replies = [
        {"thread": "T1", "reply": "accepted: fixed, @someone"},
        {"thread": "T2", "reply": "accepted: done before"},  # there already: not again
        {"thread": "T3", "reply": "accepted: on a resolved thread"},
        {"thread": "T5", "reply": "rejected"},  # no colon: not a label rejected() reads
    ]
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    handed = {"T1": "T1c1", "T2": "T2c1", "T3": "T3c1", "T5": "T5c1"}
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", handed) is True
    sent = [(c[5].removeprefix("thread="), c[3][6:14]) for c in fake.calls if "mutation" in str(c)]
    assert sent == [("T1", "mutation"), ("T1", "mutation"), ("T2", "mutation")]
    assert _posted(fake) == [render("accepted: fixed, @someone")]


@pytest.mark.parametrize(
    ("replies", "said"),
    [
        (
            [
                {"thread": "T1", "reply": "accepted: fixed"},
                {"thread": "T1", "reply": "rejected: no"},
            ],
            "two replies to 'T1'",
        ),
        ([{"thread": "T9", "reply": "accepted: done"}], "replies to 'T9', not handed to it"),
        ([{"thread": "T1"}], "not a thread and a text"),
        ([["T1", "accepted: done"]], "not a thread and a text"),
    ],
)
def test_a_replies_file_with_a_stray_or_a_second_reply_is_refused_whole(
    tmp_path: Path, replies: list[object], said: str
) -> None:
    """Nothing is posted: an acceptance would resolve a thread a rejection then misses."""
    fake = FakeGh(threads=_threads(_thread("T1", "finding")), mutation="{}")
    (tmp_path / "replies.json").write_text(json.dumps(replies))
    with pytest.raises(WorldError, match=said):
        GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", {"T1": "T1c1"})
    assert not [c for c in fake.calls if "mutation" in str(c)]


def test_a_posted_reply_a_reviewer_answered_since_is_not_posted_again_nor_resolved(
    tmp_path: Path,
) -> None:
    """After a crash, the reviewer corrected and reopened the thread: it waits for a round."""
    said = "accepted: fixed"
    threads = _threads(_thread("T1", "finding", render(said), "no: it misses the other caller"))
    fake = FakeGh(repo_view=REPO, threads=threads, mutation="{}")
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": said}]))
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", {"T1": "T1c1"})
    assert not [c for c in fake.calls if "mutation" in str(c)]


def test_a_reopened_thread_gets_a_new_reply_that_repeats_the_last_round_s(
    tmp_path: Path,
) -> None:
    """The earlier copy is before the comment the session was handed: it is not this one."""
    said = "accepted: fixed"
    threads = _threads(_thread("T1", "finding", render(said), "no: it misses the other caller"))
    fake = FakeGh(threads=threads, mutation="{}")
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": said}]))
    github = GitHub("main", "o/r", fake)
    assert github.replies(PR, tmp_path / "replies.json", {"T1": "T1c3"})
    assert _posted(fake) == [render(said)] and _resolved(fake) == 1


def test_a_reply_s_line_ends_are_posted_as_github_keeps_them() -> None:
    """GitHub stores a body's line ends as newlines: a copy posted before must match."""
    posted = render("accepted: one\r\ntwo\rthree\n")
    assert posted == "accepted:\n\n```text\none\ntwo\nthree\n```" and "\r" not in posted


@pytest.mark.parametrize("last", ["T1c1", ""])
def test_a_reply_posted_before_a_crash_is_not_posted_twice(last: str, tmp_path: Path) -> None:
    """With the comment handed, or none known (a ledger written before), it is resolved only."""
    said = "accepted: fixed"
    fake = FakeGh(threads=_threads(_thread("T1", "finding", render(said))), mutation="{}")
    (tmp_path / "replies.json").write_text(json.dumps([{"thread": "T1", "reply": said}]))
    assert GitHub("main", "o/r", fake).replies(PR, tmp_path / "replies.json", {"T1": last})
    assert _posted(fake) == [] and _resolved(fake) == 1
