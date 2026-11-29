"""The review's GitHub client: where the token goes, and which calls are tried again.

Invariants. The token goes only to ``https://api.github.com/`` and no redirect is
followed. A read (a GET, or a GraphQL query) is tried again after a 429, a 5xx or a lost
connection; a write is sent once. One budget bounds the retries of a whole run, by count
and by time. With no failure, no request is added.
"""

from __future__ import annotations

import urllib.error
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any

import pytest
from review_helpers import PROVIDER

from devloop.review import command, parts
from devloop.review import github as gh
from devloop.review.model import JOB_OVERHEAD_SECONDS, ReviewError, Settings

SETTINGS = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)
URL = "https://api.github.com/repos/o/r/pulls/7/reviews?per_page=100"
OK = gh.Reply(200, [{"id": 1}])


class Clock:
    """A clock that only moves when the code sleeps or a request takes time."""

    def __init__(self) -> None:
        """Start at zero with no sleeps taken."""
        self.now, self.slept = 0.0, []  # type: tuple[float, list[float]]

    def __call__(self) -> float:
        """Return the time now."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Record a sleep and move the clock."""
        self.slept.append(seconds)
        self.now += seconds


def _client(replies: list[Any], took: float = 0.0) -> tuple[gh.Http, Clock, list[str], list[str]]:
    """Return a retrying client over canned ``replies`` (a ``ReviewError`` is raised)."""
    clock, sent, said = Clock(), [], []  # type: Clock, list[str], list[str]

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        sent.append(f"{method} {url}")
        clock.now += took
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, ReviewError):
            raise reply
        assert isinstance(reply, gh.Reply)
        return reply

    budget = gh.Budget(clock=clock, sleep=clock.sleep)
    return gh.retrying(send, budget, said.append), clock, sent, said


@pytest.mark.parametrize(
    "url",
    ["https://evil.example/x", "http://api.github.com/x", "https://api.github.com.evil.example/x"],
)
def test_the_token_is_never_sent_outside_the_github_api(url: str) -> None:
    """A next-page link is a URL GitHub's reply chose: it is checked like any other."""
    with pytest.raises(ReviewError, match="outside https://api.github.com/"):
        gh.http("GET", url, "secret-token")


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_never_followed_and_never_read_as_a_reply(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Followed, a redirected POST becomes a GET whose 200 would read as "posted"."""
    handlers: list[object] = getattr(gh._OPENER, "handlers")  # noqa: B009 - untyped
    assert any(isinstance(handler, gh._NoRedirect) for handler in handlers)

    def redirected(*args: object, **kwargs: object) -> None:
        raise urllib.error.HTTPError(URL, status, "moved", Message(), None)

    monkeypatch.setattr(gh._OPENER, "open", redirected)
    with pytest.raises(ReviewError, match=f"redirect \\({status}\\)"):
        gh.http("POST", URL, "t", {})


@pytest.mark.parametrize("fault", [gh.Reply(502, None), gh.Reply(429, None), ReviewError("lost")])
def test_a_read_that_fails_in_passing_is_tried_again(fault: gh.Reply | ReviewError) -> None:
    """Twice more, after 15 and 30 s, and the reply is the one a clean read gives."""
    send, clock, sent, said = _client([fault, fault, OK])
    assert send("GET", URL, "t", None) == OK
    assert len(sent) == 3 and clock.slept == [15.0, 30.0]
    assert said[0].startswith("GitHub is unavailable (") and "attempt 1 of 3" in said[0]
    assert "retrying in 15 s" in said[0] and "attempt 2 of 3" in said[1]


def test_a_graphql_query_is_a_read() -> None:
    send, _, sent, _ = _client([gh.Reply(503, None), OK])
    assert send("POST", gh.GITHUB_GRAPHQL, "t", {"query": "q"}) == OK and len(sent) == 2


@pytest.mark.parametrize("status", [401, 403, 404, 422])
def test_a_refusal_is_not_tried_again(status: int) -> None:
    send, clock, sent, _ = _client([gh.Reply(status, None)])
    assert send("GET", URL, "t", None).status == status
    assert len(sent) == 1 and clock.slept == []


@pytest.mark.parametrize("fault", [gh.Reply(502, None), ReviewError("lost")])
def test_a_write_is_sent_once(fault: gh.Reply | ReviewError) -> None:
    """GitHub may have made the review before the reply was lost: never sent again blind."""
    send, clock, sent, _ = _client([fault])
    if isinstance(fault, ReviewError):
        with pytest.raises(ReviewError):
            send("POST", URL, "t", {})
    else:
        assert send("POST", URL, "t", {}).status == 502
    assert len(sent) == 1 and clock.slept == []


def test_a_read_that_keeps_failing_fails_as_it_did() -> None:
    send, _, sent, _ = _client([gh.Reply(502, None)])
    assert send("GET", URL, "t", None).status == 502 and len(sent) == 3
    lost, _, sent, _ = _client([ReviewError("GitHub could not be reached (URLError)")])
    with pytest.raises(ReviewError, match="could not be reached"):
        lost("GET", URL, "t", None)
    assert len(sent) == 3


def test_a_clean_run_sends_nothing_more() -> None:
    send, clock, sent, said = _client([OK])
    for _ in range(5):
        send("GET", URL, "t", None)
    assert len(sent) == 5 and clock.slept == [] and said == []


def test_one_budget_bounds_the_retries_of_a_whole_run() -> None:
    """Six retries, then a failing read fails at once: no sleep, no further request."""
    send, clock, sent, _ = _client([gh.Reply(502, None)])
    for _ in range(3):
        send("GET", URL, "t", None)
    assert len(sent) == 9 and len(clock.slept) == gh.MAX_RETRIES == 6
    assert send("GET", URL, "t", None).status == 502
    assert len(sent) == 10 and len(clock.slept) == 6


def test_the_budget_is_also_a_time() -> None:
    """A retry runs only if its wait and one more request still fit."""
    send, clock, sent, _ = _client([gh.Reply(502, None)], took=30.0)
    send("GET", URL, "t", None)
    send("GET", URL, "t", None)
    assert clock.now <= gh.RETRY_SECONDS
    assert all(wait in gh.RETRY_WAITS for wait in clock.slept) and len(sent) >= 3
    before = len(sent)
    send("GET", URL, "t", None)
    assert len(sent) == before + 1  # nothing fits any more: one request, no retry


def test_the_model_s_time_leaves_room_for_the_retries() -> None:
    """The job fits the model's worst case and every GitHub retry the budget allows."""
    job = parts.JOB_TIMEOUT_MINUTES * 60
    assert parts.MODEL_BUDGET_SECONDS + gh.RETRY_SECONDS + JOB_OVERHEAD_SECONDS == job
    worst = gh.MAX_RETRIES * (max(gh.RETRY_WAITS) + gh.TIMEOUT_SECONDS)
    assert worst >= gh.RETRY_SECONDS  # the time bound, not the count, is what holds


@pytest.mark.parametrize(
    "reply",
    [gh.Reply(200, {}), gh.Reply(200, []), gh.Reply(307, {"id": 1}), gh.Reply(204, None)],
    ids=["no-id", "a-list", "a-redirect", "no-content"],
)
def test_a_review_counts_as_posted_only_when_github_says_it_made_one(reply: gh.Reply) -> None:
    with pytest.raises(ReviewError, match="did not confirm the review"):
        gh.post_review(SETTINGS, PROVIDER, "S", [], lambda *a: reply)
    gh.post_review(SETTINGS, PROVIDER, "S", [], lambda *a: gh.Reply(201, {"id": 5}))


def test_the_listing_of_open_threads_has_an_end() -> None:
    """A cursor that never ends fails the check; it is never read as the whole list."""
    page = {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "nodes": [],
                        "pageInfo": {"hasNextPage": True, "endCursor": "same"},
                    }
                }
            }
        }
    }
    sent: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        sent.append(url)
        return gh.Reply(200, page)

    with pytest.raises(ReviewError, match="more than 50 pages"):
        gh.open_thread_comment_ids(SETTINGS, send)
    assert len(sent) == gh.THREAD_PAGES == 50


def test_every_github_call_of_a_review_goes_through_the_one_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reads before the model, the reads after it and the post share one budget."""
    made: list[gh.Http] = []
    used: list[str] = []

    def client() -> gh.Http:
        def send(method: str, url: str, token: str, body: object) -> gh.Reply:
            used.append(f"{method} {url.removeprefix(gh.GITHUB_API)}".split("?")[0])
            if url == gh.GITHUB_GRAPHQL:
                threads = {"nodes": [], "pageInfo": {"hasNextPage": False}}
                found = {"repository": {"pullRequest": {"reviewThreads": threads}}}
                return gh.Reply(200, {"data": found})
            return gh.Reply(201, {"id": 1}) if method == "POST" else gh.Reply(200, [])

        made.append(send)
        return send

    def run_review(
        settings: Settings, provider: object, policy: object, **steps: Callable[..., object]
    ) -> str:
        steps["previous"]()
        steps["rounds"]()
        steps["known"]()
        steps["post"]("body", [])
        from devloop.review.model import ThreadMark

        steps["is_open"](ThreadMark("Testbot", comment_id=3))
        return "done"

    (tmp_path / "devloop.toml").write_text('[framework]\nversion = "0.3"\n', encoding="utf-8")
    monkeypatch.setattr(gh, "client", client)
    monkeypatch.setattr(command, "run_review", run_review)
    env = {
        "GEMINI_API_KEY": "k",
        "GITHUB_TOKEN": "t",
        "GITHUB_REPOSITORY": "o/r",
        "PR_NUMBER": "7",
        "BASE_SHA": "c" * 40,
        "HEAD_SHA": "d" * 40,
    }
    assert command.review("gemini", tmp_path, env=env) == 0
    assert len(made) == 1
    assert sorted(set(used)) == [
        "GET /repos/o/r/pulls/7/comments",
        "GET /repos/o/r/pulls/7/reviews",
        "POST /graphql",
        "POST /repos/o/r/pulls/7/reviews",
    ]
