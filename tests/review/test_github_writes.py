"""Which GitHub calls may be sent again, and one list of what "may pass" means.

Invariants. A commit status is the only write sent again without first checking whether
it was made, and it is posted in one place. A GraphQL POST is a read only when it is
plainly one query. A request that cannot be put on the wire is refused, never retried.
The statuses and waits that mean "try again" are defined once for GitHub; the model
APIs' own list has its own name and keeps its 408.
"""

from __future__ import annotations

import ast
import http.client
from pathlib import Path
from typing import Any

import pytest
from budgets import work

from devloop import github_client as hc
from devloop.review import feedback as fb
from devloop.review import github as gh
from devloop.review.model import ReviewError

SRC = Path(gh.__file__).resolve().parents[1]
URL = "https://api.github.com/repos/o/r/pulls/7/reviews"


def _retrying(replies: list[hc.Reply]) -> tuple[hc.Http, list[str], list[float]]:
    """Return a retrying client over canned replies (the last repeats), its sends and sleeps."""
    sent, slept = [], []  # type: list[str], list[float]

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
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
        {"query": "query Q { a } mutation M { b }", "operationName": "M"},
        {"query": "query Q { a } mutation M { b }"},
        {"query": "{ a } mutation M { b }"},
        {"query": "query Q { a }", "operationName": "Q"},
        {"query": "queryfoo { x }"},
        {"query": "query A { viewer { login } } query B { viewer { id } }"},
        {"query": "{ a } { b }"},
        {"query": "query A { a } fragment F on User { id }"},
        {"query": "query A { a "},
        {"query": "query A { a # {\n } query B { b } # }"},
        {"query": '{ a # "\n } { b # "\n }'},
        {"query": 'query A { a(x: "}") } query B { b }'},
        {"query": "subscription { x }"},
        {"query": "# note\nquery { x }"},
        {"mutation": "query { x }"},
        "query { x }",
        None,
    ],
    ids=[
        "mutation",
        "mutation-after-space",
        "not-text",
        "two-operations-one-chosen",
        "two-operations",
        "shorthand-then-mutation",
        "an-operation-is-named",
        "a-longer-word",
        "two-queries",
        "two-shorthands",
        "a-fragment-after",
        "never-closed",
        "a-comment-hides-a-brace",
        "a-comment-hides-a-quote",
        "a-brace-in-a-string-then-a-second",
        "subscription",
        "a-comment-first",
        "no-query",
        "not-a-record",
        "none",
    ],
)
def test_a_graphql_post_that_is_not_a_query_is_sent_once(body: object) -> None:
    """A mutation may have been done before its reply was lost."""
    send, sent, slept = _retrying([hc.Reply(502, None)])
    assert send("POST", hc.GITHUB_GRAPHQL, "t", body).status == 502
    assert sent == ["POST"] and slept == []


@pytest.mark.parametrize(
    "query",
    [
        "query { x }",
        "\n  query($n: Int!) { y }",
        "query Named($a: ID!) { z }",
        "{ viewer { id } }",
        'query { a(x: "}{") { b } }\n',
        'query { a(x: "say \\"}\\"") }',
        gh._THREADS_QUERY,
        fb.THREADS_QUERY,
    ],
    ids=[
        "plain",
        "variables",
        "named",
        "shorthand",
        "braces-in-a-string",
        "a-quote-in-a-string",
        "the-review's",
        "the-feedback-loop's",
    ],
)
def test_a_graphql_query_is_a_read(query: str) -> None:
    """Every GraphQL text devloop sends today is one."""
    send, sent, slept = _retrying([hc.Reply(502, None), hc.Reply(200, {"data": {}})])
    assert send("POST", hc.GITHUB_GRAPHQL, "t", {"query": query}).status == 200
    assert sent == ["POST", "POST"] and slept == [15.0]


@pytest.mark.parametrize(
    "error",
    [
        http.client.InvalidURL("URL can't contain control characters"),
        UnicodeEncodeError("ascii", "é", 0, 1, "ordinal not in range"),
        ValueError("Invalid header value"),
    ],
    ids=["a-space-in-the-url", "a-letter-outside-ascii", "a-newline-in-a-header"],
)
def test_a_request_that_cannot_be_sent_is_refused_not_retried(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Asking again cannot help, and it never escapes as a traceback."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(hc._OPENER, "open", refuse)
    slept: list[float] = []
    budget = gh.Budget(clock=lambda: 0.0, sleep=slept.append)
    with pytest.raises(
        ReviewError, match="this request cannot be sent to GitHub as written"
    ) as caught:
        gh.retrying(hc.http, budget)("GET", "https://api.github.com/x y", "t", None)
    assert not isinstance(caught.value, hc.Unavailable) and slept == [] and budget.used == 0


def _trees() -> list[tuple[str, ast.Module]]:
    """Return every source file, parsed."""
    return [
        (str(path.relative_to(SRC)), ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(SRC.rglob("*.py"))
    ]


def _stores(name: str) -> list[str]:
    """Return the files that bind ``name`` anywhere: a plain, tuple or annotated assignment."""
    return [
        file
        for file, tree in _trees()
        if any(
            isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Store)
            for node in ast.walk(tree)
        )
    ]


def test_what_may_pass_is_defined_once_for_github() -> None:
    """One set of statuses and one list of waits, whatever a second one were called."""
    assert _stores("TRANSIENT_STATUS") == ["github_client.py"]
    assert _stores("RETRY_WAITS") == ["review/github.py"]
    assert _stores("MODEL_TRANSIENT_STATUS") == ["review/model.py"]
    for name, home in (("TRANSIENT_STATUS", hc), ("RETRY_WAITS", gh)):  # feedback's is github's
        assert vars(fb).get(name, getattr(home, name)) is getattr(home, name)
    # A list under another name would still have to say 502: only these two files do.
    with_502 = [
        file
        for file, tree in _trees()
        if any(isinstance(node, ast.Constant) and node.value == 502 for node in ast.walk(tree))
    ]
    assert with_502 == ["github_client.py", "review/model.py"]


def test_a_commit_status_is_posted_in_one_place() -> None:
    """No call sends a POST through ``request`` but the two in ``feedback`` itself."""
    posts = []
    for file, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            called = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            called = node.func.id if isinstance(node.func, ast.Name) else called
            first = node.args[0]
            if called == "request" and isinstance(first, ast.Constant) and first.value != "GET":
                posts.append(file)
    assert posts == ["review/feedback.py", "review/feedback.py"]  # post_status and graphql
    urls = [file for file, _ in _trees() if "/statuses/{sha}" in (SRC / file).read_text()]
    assert urls == ["review/feedback.py"]


def test_a_status_post_is_sent_again_and_says_what_it_posts() -> None:
    sent: list[tuple[str, str, Any]] = []
    slept: list[float] = []

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        sent.append((method, url, body))
        return hc.Reply(502, None) if len(sent) == 1 else hc.Reply(201, {"id": 1})

    body = {"state": "failure", "context": "Merge gate", "description": "x"}
    fb.post_status("o/r", "a" * 40, body, "t", send=send, budget=work(slept.append))
    url = f"https://api.github.com/repos/o/r/statuses/{'a' * 40}"
    assert sent == [("POST", url, body), ("POST", url, body)] and slept == [15.0]


@pytest.mark.parametrize(
    ("repo", "sha"),
    [
        ("o/r", "abc123"),
        ("o/r", "a" * 39 + "?"),
        ("o/r", "../../../../repos/x/y/statuses/" + "a" * 40),
        ("o/r/x", "a" * 40),
        ("o", "a" * 40),
        ("o/r?x=1", "a" * 40),
        ("o/r\n", "a" * 40),
        ("o/..", "a" * 40),
        ("../r", "a" * 40),
        ("o/r", "A" * 40),
        ("o/r", "a" * 65),
    ],
)
def test_a_status_goes_only_to_a_repository_s_commit(repo: str, sha: str) -> None:
    """Nothing but ``owner/name`` and a full commit can be put in the status's URL."""

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        raise AssertionError(f"sent to {url}")

    with pytest.raises(fb.FeedbackError, match="a repository .* and a full commit"):
        fb.post_status(repo, sha, {}, "t", send=send, budget=work())


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_the_model_apis_keep_their_own_list(status: int) -> None:
    """A model request that timed out (408) is tried again; a GitHub 408 is not."""
    from devloop.review.http import ModelError, is_retryable_status
    from devloop.review.providers import _gemini_transient, _openai_transient

    error = ModelError(status, {}, {})
    assert is_retryable_status(error) and _gemini_transient(error) and _openai_transient(error)
    assert (status in hc.TRANSIENT_STATUS) == (status != 408)


@pytest.mark.parametrize(("repo", "sha"), [("my.org/re.po_x", "a" * 40), ("o/.github", "b" * 64)])
def test_a_dotted_name_and_a_sha_256_commit_are_posted(repo: str, sha: str) -> None:
    """What GitHub allows in a name, and the longer commit id the gate also takes."""
    sent: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        sent.append(url)
        return hc.Reply(201, {"id": 1})

    fb.post_status(repo, sha, {}, "t", send=send, budget=work())
    assert sent == [f"https://api.github.com/repos/{repo}/statuses/{sha}"]


def test_a_certificate_failure_is_a_connection_that_may_come_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is a ``ValueError`` too, but not a request that cannot be sent."""
    import ssl

    def refuse(*args: object, **kwargs: object) -> None:
        raise ssl.SSLCertVerificationError("certificate verify failed")

    monkeypatch.setattr(hc._OPENER, "open", refuse)
    with pytest.raises(hc.Unavailable, match="SSLCertVerificationError"):
        hc.http("GET", "https://api.github.com/x", "t")
