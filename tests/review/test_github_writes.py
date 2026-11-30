"""Which GitHub calls may be sent again, and one list of what "may pass" means.

Invariants. A write is sent once unless it is a commit status, the one write that is
safe to repeat, and that is posted in one place. A GraphQL POST is a read only when it
is a query. A URL GitHub's client cannot even send is refused, never retried. The
statuses and waits that mean "try again" are defined once for GitHub; the model APIs'
own list has its own name.
"""

from __future__ import annotations

import ast
import http.client
from pathlib import Path
from typing import Any

import pytest

from devloop.review import feedback as fb
from devloop.review import github as gh
from devloop.review.model import ReviewError

SRC = Path(gh.__file__).resolve().parents[1]
URL = "https://api.github.com/repos/o/r/pulls/7/reviews"


def _retrying(replies: list[gh.Reply]) -> tuple[gh.Http, list[str], list[float]]:
    """Return a retrying client over canned replies (the last repeats), its sends and sleeps."""
    sent, slept = [], []  # type: list[str], list[float]

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        sent.append(method)
        return replies.pop(0) if len(replies) > 1 else replies[0]

    budget = gh.Budget(clock=lambda: 0.0, sleep=slept.append)
    return gh.retrying(send, budget, lambda line: None), sent, slept


@pytest.mark.parametrize(
    "body",
    [
        {"query": "mutation { resolveReviewThread(input: {threadId: 1}) { thread { id } } }"},
        {"query": "  \n mutation M($a: ID!) { x }"},
        {"query": 7},
        {"mutation": "query { x }"},
        "query { x }",
        None,
    ],
    ids=["mutation", "mutation-after-space", "not-text", "no-query", "not-a-record", "none"],
)
def test_a_graphql_post_that_is_not_a_query_is_sent_once(body: object) -> None:
    """A mutation may have been done before its reply was lost."""
    send, sent, slept = _retrying([gh.Reply(502, None)])
    assert send("POST", gh.GITHUB_GRAPHQL, "t", body).status == 502
    assert sent == ["POST"] and slept == []


@pytest.mark.parametrize(
    "query", ["query { x }", "\n  query($n: Int!) { y }", "{ viewer { login } }"]
)
def test_a_graphql_query_is_a_read(query: str) -> None:
    send, sent, slept = _retrying([gh.Reply(502, None), gh.Reply(200, {"data": {}})])
    assert send("POST", gh.GITHUB_GRAPHQL, "t", {"query": query}).status == 200
    assert sent == ["POST", "POST"] and slept == [15.0]


def test_a_url_that_cannot_be_sent_is_refused_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """A space or a control character in it: asking again cannot help."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise http.client.InvalidURL("URL can't contain control characters")

    monkeypatch.setattr(gh._OPENER, "open", refuse)
    slept: list[float] = []
    budget = gh.Budget(clock=lambda: 0.0, sleep=slept.append)
    with pytest.raises(ReviewError, match="not a URL GitHub can be asked") as caught:
        gh.retrying(gh.http, budget)("GET", "https://api.github.com/x y", "t", None)
    assert not isinstance(caught.value, gh.Unavailable) and slept == [] and budget.used == 0


def _assigned(name: str) -> list[str]:
    """Return the source files that assign ``name`` at module level."""
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        targets = [
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign | ast.AnnAssign)
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        ]
        if name in targets:
            found.append(str(path.relative_to(SRC)))
    return found


def test_what_may_pass_is_defined_once_for_github() -> None:
    """One set of statuses and one list of waits; the model APIs' list has its own name."""
    assert _assigned("TRANSIENT_STATUS") == ["review/github.py"]
    assert _assigned("RETRY_WAITS") == ["review/github.py"]
    assert _assigned("MODEL_TRANSIENT_STATUS") == ["review/model.py"]
    assert vars(fb)["TRANSIENT_STATUS"] is gh.TRANSIENT_STATUS
    assert vars(fb)["RETRY_WAITS"] is gh.RETRY_WAITS


def test_a_commit_status_is_posted_in_one_place() -> None:
    """The one write that is sent again after a failure: no second copy of the call."""
    posts = [
        str(path.relative_to(SRC))
        for path in sorted(SRC.rglob("*.py"))
        if "/statuses/{sha}"
        in path.read_text(encoding="utf-8").replace("commits/{sha}/statuses", "")
    ]
    assert posts == ["review/feedback.py"]


def test_a_status_post_is_sent_again_and_says_what_it_posts() -> None:
    sent: list[tuple[str, str, Any]] = []
    slept: list[float] = []

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        sent.append((method, url, body))
        return gh.Reply(502, None) if len(sent) == 1 else gh.Reply(201, {"id": 1})

    body = {"state": "failure", "context": "Merge gate", "description": "x"}
    fb.post_status("o/r", "a" * 40, body, "t", send=send, sleep=slept.append)
    url = f"https://api.github.com/repos/o/r/statuses/{'a' * 40}"
    assert sent == [("POST", url, body), ("POST", url, body)] and slept == [15.0]
