"""The review's GitHub client: where the token goes, and which calls are tried again.

Invariants. The token goes only to ``https://api.github.com/`` and no redirect is
followed. A read (a GET, or a GraphQL query) is tried again after a 429, 500, 502, 503
or 504, or a lost connection, and after nothing else; a write is sent once. One budget
bounds the retries of a whole run, by count and by time. With no failure, no request is
added.
"""

from __future__ import annotations

import io
import urllib.error
import urllib.request
import urllib.response
from collections.abc import Callable, Mapping, Sequence
from email.message import Message
from http.client import IncompleteRead
from pathlib import Path
from typing import Any

import pytest
from budgets import work
from review_helpers import PROVIDER

from devloop import github_client as hc
from devloop.review import command, feedback, parts
from devloop.review import github as gh
from devloop.review.model import JOB_OVERHEAD_SECONDS, Provider, ReviewError, Settings

SETTINGS = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)
URL = "https://api.github.com/repos/o/r/pulls/7/reviews?per_page=100"
OK = hc.Reply(200, [{"id": 1}])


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


def _client(replies: list[Any], took: float = 0.0) -> tuple[hc.Http, Clock, list[str], list[str]]:
    """Return a retrying client over canned ``replies`` (a ``ReviewError`` is raised)."""
    clock, sent, said = Clock(), [], []  # type: Clock, list[str], list[str]

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        sent.append(f"{method} {url}")
        clock.now += took
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, ReviewError):
            raise reply
        assert isinstance(reply, hc.Reply)
        return reply

    budget = hc.Budget(clock=clock, sleep=clock.sleep)
    return hc.retrying(send, budget, said.append), clock, sent, said


@pytest.mark.parametrize(
    "url",
    ["https://evil.example/x", "http://api.github.com/x", "https://api.github.com.evil.example/x"],
)
def test_the_token_is_never_sent_outside_the_github_api(url: str) -> None:
    """A next-page link is a URL GitHub's reply chose: it is checked like any other."""
    with pytest.raises(ReviewError, match="outside https://api.github.com/"):
        hc.http("GET", url, "secret-token")


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_is_never_followed_and_never_read_as_a_reply(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Followed, a redirected POST becomes a GET whose 200 would read as "posted"."""
    handlers: list[object] = getattr(hc._OPENER, "handlers")  # noqa: B009 - untyped
    assert any(isinstance(handler, hc._NoRedirect) for handler in handlers)

    def redirected(*args: object, **kwargs: object) -> None:
        raise urllib.error.HTTPError(URL, status, "moved", Message(), None)

    monkeypatch.setattr(hc._OPENER, "open", redirected)
    with pytest.raises(ReviewError, match=f"redirect \\({status}\\)"):
        hc.http("POST", URL, "t", {})


class _Wire(urllib.request.BaseHandler):
    """The network, faked below every other handler: canned replies, no socket."""

    #: Before the real HTTPS handler, which is then never reached.
    handler_order = 100

    def __init__(self, replies: list[tuple[int, bytes | io.BytesIO, str] | OSError]) -> None:
        """Take ``(status, body, Location)`` replies or errors, in order; the last repeats."""
        self.replies, self.asked = replies, []  # type: list[tuple[int, bytes | io.BytesIO, str] | OSError], list[str]

    def https_open(self, req: urllib.request.Request) -> urllib.response.addinfourl:
        """Record the request and return the next canned reply."""
        self.asked.append(f"{req.get_method()} {req.full_url}")
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, OSError):
            raise reply
        status, body, location = reply
        headers = Message()
        if location:
            headers["Location"] = location
        data = io.BytesIO(body) if isinstance(body, bytes) else body
        answer = urllib.response.addinfourl(data, headers, req.full_url, status)
        setattr(answer, "msg", "reply")  # noqa: B010 - what the real response carries
        return answer


def _wired(
    monkeypatch: pytest.MonkeyPatch, *replies: tuple[int, bytes | io.BytesIO, str] | OSError
) -> _Wire:
    """Put the client's own redirect rule over a fake network, and return the network."""
    wire = _Wire(list(replies))
    monkeypatch.setattr(hc, "_OPENER", urllib.request.build_opener(hc._NoRedirect, wire))
    return wire


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_redirect_makes_one_request_whatever_it_points_at(
    monkeypatch: pytest.MonkeyPatch, status: int, method: str
) -> None:
    """Through the real handlers: the place the redirect names is never asked."""
    there = "https://api.github.com/elsewhere"
    wire = _wired(monkeypatch, (status, b"", there), (200, b'{"id": 1}', ""))
    with pytest.raises(ReviewError, match=f"redirect \\({status}\\)"):
        hc.http(method, URL, "t", None if method == "GET" else {})
    assert wire.asked == [f"{method} {URL}"]


class _CutOff(io.BytesIO):
    """A reply whose body stops arriving: the headers came, the read fails."""

    def read(self, size: int | None = -1) -> bytes:
        """Fail as a dropped connection does part-way through a body."""
        raise IncompleteRead(b"")


@pytest.mark.parametrize(
    "fault",
    [
        (502, b"<html>bad gateway</html>", ""),
        urllib.error.URLError("reset"),
        TimeoutError(),
        (502, _CutOff(), ""),
        (200, _CutOff(), ""),
    ],
    ids=["a-gateway-page", "a-lost-connection", "a-timeout", "a-cut-off-502", "a-cut-off-200"],
)
def test_the_real_client_retries_a_read(
    monkeypatch: pytest.MonkeyPatch, fault: tuple[int, bytes | io.BytesIO, str] | OSError
) -> None:
    """``client()`` itself, over a fake network: a failure that may pass, then the listing."""
    wire = _wired(monkeypatch, fault, (200, b'[{"id": 1}]', ""))
    clock = Clock()
    send = hc.client(hc.Budget(clock=clock, sleep=clock.sleep))
    assert send("GET", URL, "t", None) == OK
    assert len(wire.asked) == 2 and clock.slept == [15.0]


@pytest.mark.parametrize(
    ("reply", "url", "asked", "error"),
    [
        ((302, b"", "https://api.github.com/x"), URL, 1, "redirect"),
        ((200, b"<html>", ""), URL, 1, "not JSON"),
        ((200, b"[]", ""), "https://evil.example/next", 0, "outside"),
        ((404, _CutOff(), ""), URL, 1, "cut off"),
    ],
    ids=["a-redirect", "a-200-that-is-not-json", "a-url-outside-the-api", "a-cut-off-refusal"],
)
def test_what_cannot_pass_is_not_tried_again(
    monkeypatch: pytest.MonkeyPatch,
    reply: tuple[int, bytes | io.BytesIO, str],
    url: str,
    asked: int,
    error: str,
) -> None:
    """Final at once: no wait, no retry used, and no "unavailable" line in the log."""
    wire, clock, said = _wired(monkeypatch, reply), Clock(), []  # type: _Wire, Clock, list[str]
    budget = hc.Budget(clock=clock, sleep=clock.sleep)
    with pytest.raises(ReviewError, match=error) as caught:
        hc.retrying(hc.http, budget, said.append)("GET", url, "t", None)
    assert not isinstance(caught.value, hc.Unavailable)
    assert len(wire.asked) == asked and clock.slept == [] and said == [] and budget.used == 0


def test_a_success_that_is_not_json_has_its_own_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """For a write it leaves unknown what GitHub did, so the post can say so."""
    _wired(monkeypatch, (201, b"<html>", ""))
    with pytest.raises(hc.Unreadable, match=r"reply \(201\) is not JSON"):
        hc.http("POST", URL, "t", {})
    _wired(monkeypatch, (404, b"<html>", ""))
    with pytest.raises(ReviewError) as caught:
        hc.http("GET", URL, "t")
    assert type(caught.value) is ReviewError


def test_the_gate_s_reads_do_not_retry_a_redirect_either(monkeypatch: pytest.MonkeyPatch) -> None:
    """``feedback.request`` shares the sender: a redirect is final there too."""
    wire, slept = _wired(monkeypatch, (301, b"", "https://api.github.com/x")), []  # type: _Wire, list[float]
    with pytest.raises(feedback.FeedbackError, match="redirect"):
        feedback.request("GET", URL, "t", budget=work(slept.append))
    assert len(wire.asked) == 1 and slept == []


@pytest.mark.parametrize(
    "fault",
    [*(hc.Reply(status, None) for status in (429, 500, 502, 503, 504)), hc.Unavailable("lost")],
)
def test_a_read_that_fails_in_passing_is_tried_again(fault: hc.Reply | ReviewError) -> None:
    """Twice more, after 15 and 30 s, and the reply is the one a clean read gives."""
    send, clock, sent, said = _client([fault, fault, OK])
    assert send("GET", URL, "t", None) == OK
    assert len(sent) == 3 and clock.slept == [15.0, 30.0]
    assert said[0].startswith("GitHub is unavailable (") and "attempt 1 of 3" in said[0]
    assert "retrying in 15 s" in said[0] and "attempt 2 of 3" in said[1]


def test_a_graphql_query_is_a_read() -> None:
    send, _, sent, _ = _client([hc.Reply(503, None), OK])
    assert send("POST", hc.GITHUB_GRAPHQL, "t", {"query": "query { x }"}) == OK and len(sent) == 2


@pytest.mark.parametrize("status", [401, 403, 404, 422, 501, 505])
def test_a_refusal_is_not_tried_again(status: int) -> None:
    send, clock, sent, _ = _client([hc.Reply(status, None)])
    assert send("GET", URL, "t", None).status == status
    assert len(sent) == 1 and clock.slept == []


@pytest.mark.parametrize("fault", [hc.Reply(502, None), hc.Unavailable("lost")])
def test_a_write_is_sent_once(fault: hc.Reply | ReviewError) -> None:
    """GitHub may have made the review before the reply was lost: never sent again blind."""
    send, clock, sent, _ = _client([fault])
    if isinstance(fault, ReviewError):
        with pytest.raises(ReviewError):
            send("POST", URL, "t", {})
    else:
        assert send("POST", URL, "t", {}).status == 502
    assert len(sent) == 1 and clock.slept == []


def test_a_read_that_keeps_failing_fails_as_it_did() -> None:
    send, _, sent, _ = _client([hc.Reply(502, None)])
    assert send("GET", URL, "t", None).status == 502 and len(sent) == 3
    lost, _, sent, _ = _client([hc.Unavailable("GitHub could not be reached (URLError)")])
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
    send, clock, sent, said = _client([hc.Reply(502, None)])
    for _ in range(3):
        send("GET", URL, "t", None)
    assert len(sent) == 9 and len(clock.slept) == hc.MAX_RETRIES == 6
    assert said[-1].startswith("GitHub is unavailable (") and len(said) == 6
    assert send("GET", URL, "t", None).status == 502
    assert len(sent) == 10 and len(clock.slept) == 6
    assert said[-1] == (
        "GitHub is unavailable (502); this run's retries are used up "
        "(6 of 6 retries, 135 s of 180 s)"
    )


def test_the_budget_is_also_a_time() -> None:
    """A retry runs only if its wait and one more request still fit."""
    send, clock, sent, _ = _client([hc.Reply(502, None)], took=30.0)
    send("GET", URL, "t", None)
    send("GET", URL, "t", None)
    assert clock.now <= hc.RETRY_SECONDS
    assert all(wait in hc.RETRY_WAITS for wait in clock.slept) and len(sent) >= 3
    before = len(sent)
    with pytest.raises(hc.Spent, match="165 s of 180 s"):  # an attempt that fails would not fit
        send("GET", URL, "t", None)
    assert len(sent) == before and clock.now <= hc.RETRY_SECONDS  # so nothing is sent


def test_the_model_s_time_leaves_room_for_the_retries() -> None:
    """The job fits the model's worst case and every GitHub retry the budget allows."""
    job = parts.JOB_TIMEOUT_MINUTES * 60
    assert parts.MODEL_BUDGET_SECONDS + hc.RETRY_SECONDS + JOB_OVERHEAD_SECONDS == job
    worst = hc.MAX_RETRIES * (max(hc.RETRY_WAITS) + hc.TIMEOUT_SECONDS)
    assert worst >= hc.RETRY_SECONDS  # the time bound, not the count, is what holds


@pytest.mark.parametrize(
    "reply",
    [hc.Reply(200, {}), hc.Reply(200, []), hc.Reply(307, {"id": 1}), hc.Reply(204, None)],
    ids=["no-id", "a-list", "a-redirect", "no-content"],
)
def test_a_review_counts_as_posted_only_when_github_says_it_made_one(reply: hc.Reply) -> None:
    with pytest.raises(ReviewError, match="did not confirm the review"):
        gh.post_review(SETTINGS, PROVIDER, "S", [], lambda *a: reply)
    gh.post_review(SETTINGS, PROVIDER, "S", [], lambda *a: hc.Reply(201, {"id": 5}))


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

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        sent.append(url)
        return hc.Reply(200, page)

    with pytest.raises(ReviewError, match="more than 50 pages"):
        gh.open_thread_comment_ids(SETTINGS, send)
    assert len(sent) == gh.THREAD_PAGES == 50


def test_every_github_call_of_a_review_goes_through_the_one_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reads before the model, the reads after it and the post share one budget."""
    made: list[hc.Http] = []
    used: list[str] = []
    budgets: list[hc.Budget] = []
    posted_with: list[object] = []

    def client(budget: hc.Budget) -> hc.Http:
        budgets.append(budget)

        def send(method: str, url: str, token: str, body: object) -> hc.Reply:
            used.append(f"{method} {url.removeprefix(hc.GITHUB_API)}".split("?")[0])
            if url == hc.GITHUB_GRAPHQL:
                threads = {"nodes": [], "pageInfo": {"hasNextPage": False}}
                found = {"repository": {"pullRequest": {"reviewThreads": threads}}}
                return hc.Reply(200, {"data": found})
            return hc.Reply(201, {"id": 1}) if method == "POST" else hc.Reply(200, [])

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
    real_post = gh.post_review

    def post_review(
        settings: Settings,
        provider: Provider,
        body: str,
        comments: Sequence[Mapping[str, Any]],
        send: hc.Http,
        budget: hc.Budget,
    ) -> None:
        posted_with.append(budget)
        real_post(settings, provider, body, comments, send, budget)

    monkeypatch.setattr(hc, "client", client)
    monkeypatch.setattr(gh, "post_review", post_review)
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
    assert len(made) == 1 and len(budgets) == 1 and posted_with[0] is budgets[0]
    assert sorted(set(used)) == [
        "GET /repos/o/r/pulls/7/comments",
        "GET /repos/o/r/pulls/7/reviews",
        "POST /graphql",
        "POST /repos/o/r/pulls/7/reviews",
    ]


def test_the_gate_s_reads_retry_a_lost_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real sender: a connection lost once is asked again after 15 s."""
    wire = _wired(monkeypatch, urllib.error.URLError("reset"), (200, b'[{"id": 1}]', ""))
    slept: list[float] = []
    assert feedback.request("GET", URL, "t", budget=work(slept.append)) == OK
    assert len(wire.asked) == 2 and slept == [15.0]
