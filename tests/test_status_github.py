"""Tests for ``devloop status``'s GitHub parts: the pull request, its threads, its checks.

GitHub is faked: every request is recorded, and anything but a read fails the test.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import git
from test_status import HOSTILE, TOKEN, FakeGitHub, project, record, runs_writing_nothing
from test_status import run as run_local

from devloop import notes, status, status_github
from devloop.github_client import STATUS_TIMEOUT, Budget, Reply, Unavailable

__all__ = ["project"]  # the fixture, used by name
HEAD = "b" * 40


def pull(
    number: int = 7, state: str = "open", head: str = HEAD, ref: str = "feat/x", **extra: object
) -> dict[str, Any]:
    """Return one pull request as GitHub lists it."""
    return {
        "number": number,
        "state": state,
        "head": {"sha": head, "ref": ref},
        "html_url": f"https://github.com/own/repo/pull/{number}",
        "draft": False,
        "merged_at": None,
        **extra,
    }


def threads_page(nodes: list[dict[str, Any]], total: int, more: bool = False) -> dict[str, object]:
    """Return one page of review threads as the GraphQL query answers it."""
    page = {"totalCount": total, "pageInfo": {"hasNextPage": more, "endCursor": "c"}}
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {**page, "nodes": nodes}}}}}


def thread(resolved: bool, path: str = "src/x.py", login: str = "bot") -> dict[str, Any]:
    """Return one review thread node."""
    first = {"author": {"login": login}, "url": "https://github.com/own/repo/pull/7#r1"}
    return {
        "isResolved": resolved,
        "isOutdated": False,
        "path": path,
        "line": 3,
        "comments": {"nodes": [first]},
    }


def healthy(**changes: object) -> dict[str, object]:
    """Return GitHub's answers for a branch with one open PR, one open thread, green checks."""
    answers: dict[str, object] = {
        "repos/own/repo/pulls?": [pull()],
        "graphql": threads_page([thread(False), thread(True)], 2),
        f"repos/own/repo/commits/{HEAD}/check-runs": {
            "total_count": 1,
            "check_runs": [{"name": "tests", "status": "completed", "conclusion": "success"}],
        },
        f"repos/own/repo/commits/{HEAD}/status": {"total_count": 0, "statuses": []},
    }
    return {**answers, **changes}


def run(
    root: Path,
    send: FakeGitHub | None = None,
    env: dict[str, str] | None = None,
    *,
    offline: bool = False,
    repo: str | None = None,
) -> status.Status:
    """Collect the status of ``root``; GitHub answers as :func:`healthy` unless told."""
    return run_local(root, send or FakeGitHub(healthy()), env, offline=offline, repo=repo)


# Not read is never healthy ----------------------------------------------------------


@pytest.mark.parametrize(
    ("bad_tasks", "no_token", "bad_note"), list(itertools.product([False, True], repeat=3))
)
def test_every_part_not_read_is_named_has_no_figures_and_exits_3(
    project: Path, monkeypatch: pytest.MonkeyPatch, bad_tasks: bool, no_token: bool, bad_note: bool
) -> None:
    if bad_tasks:
        (project / ".devloop" / "tasks.json").write_text("{", encoding="utf-8")
    if bad_note:

        def broken(*args: object, **kwargs: object) -> notes.Notes:
            raise OSError("disk gone")

        monkeypatch.setattr(notes, "read", broken)
    found = run(project, env={} if no_token else TOKEN)
    data = record(found)
    expected = {
        *(("task", "tasks") if bad_tasks else ()),
        *(("pull_request", "threads", "checks") if no_token else ()),
        *(("note",) if bad_note else ()),
    }
    assert set(data["not_read"]) == expected
    assert data["exit"] == found.exit_code() == (3 if expected else 0)
    lines = status.render(found)
    for name, part in data["parts"].items():
        if name in expected:
            assert part["state"] == "not_read" and part["reason"]
            assert all(part[key] is None for key in status.FIELDS[name])
            assert any(line.startswith(f"{status._TITLES[name]}: not read: ") for line in lines)
        else:
            assert part["state"] in ("read", "absent")
    assert lines[-1].startswith(f"Not read ({len(expected)} of 7") if expected else True


def test_no_token_is_not_read_never_none(project: Path) -> None:
    found = run(project, env={})
    text = "\n".join(status.render(found))
    assert f"Pull request: not read: {status_github.NO_TOKEN}" in text
    assert "Pull request: none" not in text and "Checks on" not in text
    assert found.exit_code() == 3
    assert "$(" not in status_github.NO_TOKEN and "`gh auth token`" in status_github.NO_TOKEN


def test_github_down_is_not_read_after_the_budget_and_nothing_else_is_asked(project: Path) -> None:
    send = FakeGitHub({"": Unavailable("no network")})
    waits: list[float] = []
    budget = Budget(clock=lambda: 0.0, sleep=waits.append)
    src = status.Sources(project, TOKEN, send, budget, say=lambda line: None)
    found = status.collect(src)
    assert [found.parts[p].state for p in ("pull_request", "threads", "checks")] == ["not_read"] * 3
    assert "GitHub could not be read" in str(found.parts["pull_request"].reason)
    assert waits == [15.0, 30.0] and len(send.calls) == 3
    assert found.exit_code() == 3


def test_a_refused_read_is_not_read_with_its_status(project: Path) -> None:
    refused = healthy(**{f"repos/own/repo/commits/{HEAD}/check-runs": Reply(403, {"message": "x"})})
    found = run(project, FakeGitHub(refused))
    assert found.parts["checks"].state == "not_read"
    assert "403" in str(found.parts["checks"].reason)
    assert found.parts["threads"].state == "read"


def test_offline_asks_github_nothing(project: Path) -> None:
    send = FakeGitHub()
    found = run(project, send, offline=True)
    assert send.calls == []
    assert found.parts["pull_request"].reason == "--offline: GitHub was not asked"
    assert found.exit_code() == 3


# The pull request, its threads and its checks -------------------------------------


def test_no_pull_request_is_absent_and_so_are_its_threads_and_checks(project: Path) -> None:
    found = run(project, FakeGitHub({"repos/own/repo/pulls?": []}))
    states = [found.parts[p].state for p in ("pull_request", "threads", "checks")]
    assert states == ["absent"] * 3 and found.exit_code() == 0
    assert found.parts["pull_request"].reason == "no pull request from own:feat/x in own/repo"


def test_the_head_and_repository_are_never_spliced_into_the_url(project: Path) -> None:
    git(project, "checkout", "-q", "-b", "a&state=closed#x")
    send = FakeGitHub({"repos/own/repo/pulls?": []})
    run(project, send)
    assert send.calls[0][1].endswith(
        "pulls?head=own%3Aa%26state%3Dclosed%23x&state=all&per_page=100"
    )


@pytest.mark.parametrize("repo", ["own/na?me=1", "own%2f/x", "o/n#frag", "own/..", "-o/n", "o/n/x"])
def test_a_repository_that_is_not_owner_name_is_not_read(project: Path, repo: str) -> None:
    send = FakeGitHub()
    found = run(project, send, repo=repo)
    assert found.parts["pull_request"].state == "not_read" and send.calls == []
    assert "is not owner/name" in str(found.parts["pull_request"].reason)


def test_a_remote_off_github_is_not_read(project: Path) -> None:
    git(project, "remote", "set-url", "origin", "https://gitlab.com/own/repo.git")
    found = run(project, FakeGitHub())
    assert found.parts["pull_request"].reason == "remote 'origin' is not a repository on github.com"


def test_the_open_pull_request_wins_and_a_foreign_head_is_named(project: Path) -> None:
    answers = healthy(**{"repos/own/repo/pulls?": [pull(9, "closed"), pull(7), pull(3, "closed")]})
    found = run(project, FakeGitHub(answers))
    data = found.parts["pull_request"].data
    assert data["number"] == 7 and data["pr_state"] == "open" and data["found"] == 3
    lines = status.render(found)
    assert "  3 pull requests have this branch as head; shown: this one" in lines
    assert any(line.startswith("  local HEAD ") and HEAD in line for line in lines)


def test_a_merged_pull_request_says_merged(project: Path) -> None:
    answers = healthy(**{"repos/own/repo/pulls?": [pull(4, "closed", merged_at="2026-12-01")]})
    assert run(project, FakeGitHub(answers)).parts["pull_request"].data["pr_state"] == "merged"


def test_threads_are_counted_across_pages(project: Path) -> None:
    pages: Iterator[dict[str, object]] = iter(
        [
            threads_page([thread(False)] * 100, 103, more=True),
            threads_page([thread(True), thread(False), thread(False, login=HOSTILE)], 103),
        ]
    )
    found = run(project, FakeGitHub(healthy(graphql=lambda body: Reply(200, next(pages)))))
    data = found.parts["threads"].data
    assert data["total"] == 103 and data["unresolved"] == 102
    lines = status.render(found)
    assert "Review threads: 102 unresolved of 103" in lines
    assert "  and 97 more (all of them with --json)" in lines


@pytest.mark.parametrize(
    "answer",
    [
        {"data": {"repository": {"pullRequest": None}}},
        {"data": {"repository": {"pullRequest": {"reviewThreads": {"nodes": []}}}}},
        threads_page([thread(False)], 2),
    ],
    ids=["no pull request", "wrong shape", "count differs"],
)
def test_threads_that_cannot_be_read_whole_are_not_read(project: Path, answer: object) -> None:
    found = run(project, FakeGitHub(healthy(graphql=Reply(200, answer))))
    assert found.parts["threads"].state == "not_read" and found.exit_code() == 3
    assert found.parts["threads"].figures("threads") == {
        "total": None,
        "unresolved": None,
        "open": None,
    }


def test_threads_past_the_page_cap_are_not_read(project: Path) -> None:
    endless = Reply(200, threads_page([thread(False)], 10_000, more=True))
    found = run(project, FakeGitHub(healthy(graphql=endless)))
    assert (
        found.parts["threads"].reason
        == f"the review threads take more than {status_github.PAGES} pages"
    )


def test_checks_are_sorted_and_every_failing_and_pending_one_is_named(project: Path) -> None:
    runs = [
        {"name": "lint", "status": "completed", "conclusion": "failure"},
        {"name": "slow", "status": "in_progress", "conclusion": None},
        {"name": "ok", "status": "completed", "conclusion": "success"},
        {"name": "skip", "status": "completed", "conclusion": "skipped"},
        *({"name": f"c{n}", "status": "completed", "conclusion": "timed_out"} for n in range(6)),
    ]
    statuses = [{"context": "gate", "state": "error"}, {"context": "council", "state": "pending"}]
    answers = healthy(
        **{
            f"repos/own/repo/commits/{HEAD}/check-runs": {"total_count": 10, "check_runs": runs},
            f"repos/own/repo/commits/{HEAD}/status": {"total_count": 2, "statuses": statuses},
        }
    )
    found = run(project, FakeGitHub(answers))
    data = found.parts["checks"].data
    assert data["total"] == 12 and data["passed"] == 1
    assert data["failing"] == [
        "lint (failure)",
        *(f"c{n} (timed_out)" for n in range(6)),
        "gate (error)",
    ]
    assert data["pending"] == ["slow", "council"] and data["other"] == ["skip (skipped)"]
    lines = status.render(found)
    assert f"Checks on {HEAD[:12]}: 8 failing, 2 pending, 1 passed, 1 other, of 12" in lines
    assert any(line.endswith(", and 3 more") for line in lines)
    assert found.exit_code() == 0  # status reports; it does not gate


def test_checks_are_read_to_the_last_page(project: Path) -> None:
    page = [{"name": "x", "status": "completed", "conclusion": "success"}] * 100
    pages = iter([page, [{"name": "y", "status": "completed", "conclusion": "failure"}]])

    def runs(_body: object) -> Reply:
        """Answer the pages in turn."""
        return Reply(200, {"total_count": 101, "check_runs": next(pages)})

    send = FakeGitHub(healthy(**{f"repos/own/repo/commits/{HEAD}/check-runs": runs}))
    found = run(project, send)
    assert found.parts["checks"].data["failing"] == ["y (failure)"]
    assert found.parts["checks"].data["passed"] == 100
    assert sum("check-runs" in url for _, url in send.calls) == 2


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"total_count": 2, "check_runs": []}, "GitHub counts 2 check_runs and listed 0"),
        (
            {"total_count": 10_000, "check_runs": [{"name": "x", "status": "queued"}] * 100},
            f"the check_runs take more than {status_github.PAGES} pages",
        ),
        ({"check_runs": []}, "GitHub's check_runs are not in the expected shape"),
    ],
    ids=["count differs", "past the cap", "wrong shape"],
)
def test_checks_that_cannot_be_read_whole_are_not_read(
    project: Path, answer: object, reason: str
) -> None:
    send = FakeGitHub(healthy(**{f"repos/own/repo/commits/{HEAD}/check-runs": answer}))
    found = run(project, send)
    assert found.parts["checks"].state == "not_read" and found.parts["checks"].reason == reason
    checks = record(found)["parts"]["checks"]
    assert all(checks[key] is None for key in status.FIELDS["checks"])


def test_a_detached_head_has_no_branch_to_look_up(project: Path) -> None:
    git(project, "checkout", "-q", "--detach")
    send = FakeGitHub()
    found = run(project, send)
    assert found.parts["branch"].data["detached"] is True and send.calls == []
    assert found.parts["pull_request"].reason == "HEAD is detached: there is no branch to look up"


def test_text_from_github_is_escaped_and_cut(project: Path) -> None:
    runs = [{"name": HOSTILE, "status": "completed", "conclusion": "failure"}]
    answers = healthy(
        **{f"repos/own/repo/commits/{HEAD}/check-runs": {"total_count": 1, "check_runs": runs}}
    )
    found = run(project, FakeGitHub(answers))
    lines = status.render(found)
    shown = "\n".join(lines)
    assert not set(shown) & set("\x1b\u202e\r")
    assert "evil\\x1b[31m\\u202e\\nNote 9 of 9" in shown
    assert not any(line.startswith("Note 9") for line in lines)


def test_status_writes_nothing_when_it_reads_github(project: Path) -> None:
    runs_writing_nothing(project, FakeGitHub(healthy()), offline=False)


def test_a_thread_comment_that_is_not_a_record_is_not_read(project: Path) -> None:
    for bad in ("not a record", {"author": "not a record", "url": "u"}):
        node = thread(False)
        node["comments"]["nodes"] = [bad]
        found = run(project, FakeGitHub(healthy(graphql=threads_page([node], 1))))
        assert found.parts["threads"].state == "not_read" and found.exit_code() == 3


def test_a_listed_pull_request_of_another_branch_is_not_read(project: Path) -> None:
    send = FakeGitHub(healthy(**{"repos/own/repo/pulls?": [pull(9, ref="someone-else")]}))
    found = run(project, send)
    assert found.parts["pull_request"].state == "not_read"
    assert "whose head is another branch" in str(found.parts["pull_request"].reason)
    assert not any("check-runs" in url for _, url in send.calls)


def test_a_hundred_pull_requests_with_this_head_are_not_read(project: Path) -> None:
    many = [pull(n, "closed") for n in range(1, 101)]
    found = run(project, FakeGitHub(healthy(**{"repos/own/repo/pulls?": many})))
    assert found.parts["pull_request"].state == "not_read"
    assert "more than one page" in str(found.parts["pull_request"].reason)


def test_status_uses_its_own_budget_and_sender_not_the_jobs() -> None:
    from devloop import github_client as hc

    src = status.Sources(Path("."), {})
    budget = src.budget
    assert (budget.retries, budget.seconds) == (hc.STATUS_RETRIES, hc.STATUS_SECONDS) == (1, 45.0)
    assert budget.timeout == hc.STATUS_TIMEOUT == 14.0 and src.send is hc.status_http


def test_status_http_sends_with_status_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from devloop import github_client as hc

    seen: list[float] = []

    def opener(request: object, timeout: float) -> None:
        seen.append(timeout)
        raise OSError("no network")

    monkeypatch.setattr(hc._OPENER, "open", opener)
    with pytest.raises(hc.Unavailable):
        hc.status_http("GET", f"{hc.GITHUB_API}/x", "t0ken")
    assert seen == [hc.STATUS_TIMEOUT]


@pytest.mark.parametrize(
    "took",
    [0.05, 0.5, STATUS_TIMEOUT, STATUS_TIMEOUT + 0.05],  # a real timeout ends a little late
    ids=["fast", "slow", "timeout", "past-timeout"],
)
def test_with_github_down_status_retries_once_and_gives_up_within_45_s(
    project: Path, took: float
) -> None:
    from devloop import github_client as hc

    now = [0.0]
    waits: list[float] = []

    def down(method: str, url: str, token: str, body: object) -> Reply:
        """Fail as a real attempt does: after ``took`` seconds."""
        now[0] += took
        raise Unavailable("no network")

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    budget = hc.status_reads(clock=lambda: now[0], sleep=sleep)
    src = status.Sources(project, TOKEN, down, budget, say=lambda line: None)
    found = status.collect(src)
    assert waits == [15.0] and budget.used == 1  # the owner's one retry really happens
    assert now[0] == pytest.approx(2 * took + 15.0) and now[0] <= hc.STATUS_SECONDS
    assert found.parts["pull_request"].state == "not_read" and found.exit_code() == 3
