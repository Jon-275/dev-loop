"""``feedback.request`` is the one retry loop with the feedback loop's contract on top.

Invariants. There is one loop (``github.retrying``); ``request`` adds only its contract:
a reply of 400 or more, or no reply, is a ``FeedbackError``. A read is tried three
times; a write is sent once unless its caller says it is safe to repeat, which only
the commit status does. Each retry is a line on standard error, never on standard
output. A listing that never ends is an error, not a list.
"""

from __future__ import annotations

from typing import Any

import pytest

from devloop.council_status import Api
from devloop.review import feedback as fb
from devloop.review import github as gh

URL = "https://api.github.com/repos/o/r/pulls/7/comments?per_page=100"


def _sender(*replies: gh.Reply | Exception) -> tuple[gh.Http, list[str]]:
    """Return a sender over canned replies (the last repeats) and the methods it was sent."""
    left, sent = list(replies), []  # type: list[gh.Reply | Exception], list[str]

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        sent.append(method)
        # A listing with no limit would ask for ever: fail the test instead of hanging.
        assert len(sent) <= 2000, "asked 2,000 times: nothing stops this listing"
        reply = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    return send, sent


def test_a_read_that_fails_in_passing_is_tried_again() -> None:
    send, sent = _sender(gh.Reply(502, None), gh.Unavailable("lost"), gh.Reply(200, [1]))
    slept: list[float] = []
    assert fb.request("GET", URL, "t", send=send, sleep=slept.append).data == [1]
    assert sent == ["GET"] * 3 and slept == [15.0, 30.0]


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            gh.Reply(502, None),
            "GitHub refused GET https://api.github.com/repos/o/r/pulls/7/comments (502)",
        ),
        (
            gh.Unavailable("GitHub could not be reached (TimeoutError)"),
            "GitHub could not be read: GitHub could not be reached (TimeoutError)",
        ),
    ],
    ids=["a-502", "no-reply"],
)
def test_a_read_that_keeps_failing_is_an_error_with_the_same_words(
    reply: gh.Reply | Exception, message: str
) -> None:
    send, sent = _sender(reply)
    slept: list[float] = []
    with pytest.raises(fb.FeedbackError) as caught:
        fb.request("GET", URL, "t", send=send, sleep=slept.append)
    assert str(caught.value) == message and len(sent) == 3 and slept == [15.0, 30.0]


@pytest.mark.parametrize("status", [401, 403, 404, 422, 501])
def test_a_refusal_is_final_at_once(status: int) -> None:
    send, sent = _sender(gh.Reply(status, {}))
    with pytest.raises(fb.FeedbackError, match=f"\\({status}\\)"):
        fb.request("GET", URL, "t", send=send, sleep=lambda seconds: None)
    assert sent == ["GET"]


@pytest.mark.parametrize("method", ["POST", "PATCH", "PUT", "DELETE"])
def test_a_write_is_sent_once(method: str) -> None:
    """GitHub may have done it before the reply was lost: a comment would be made twice."""
    for fault in (gh.Reply(502, None), gh.Unavailable("lost")):
        send, sent = _sender(fault)
        slept: list[float] = []
        with pytest.raises(fb.FeedbackError):
            fb.request(method, URL, "t", {"body": "x"}, send=send, sleep=slept.append)
        assert sent == [method] and slept == []


def test_only_the_status_post_says_it_may_be_sent_again() -> None:
    send, sent = _sender(gh.Unavailable("lost"), gh.Reply(502, None), gh.Reply(201, {"id": 1}))
    slept: list[float] = []
    fb.post_status("o/r", "a" * 40, {"state": "success"}, "t", send=send, sleep=slept.append)
    assert sent == ["POST"] * 3 and slept == [15.0, 30.0]


def test_a_graphql_query_is_tried_again_and_a_mutation_is_not() -> None:
    send, sent = _sender(gh.Reply(502, None), gh.Reply(200, {"data": {"x": 1}}))
    assert fb.graphql("t", "query { x }", {}, send=send, sleep=lambda seconds: None) == {"x": 1}
    assert sent == ["POST", "POST"]
    send, sent = _sender(gh.Reply(502, None))
    with pytest.raises(fb.FeedbackError):
        fb.graphql("t", "mutation { x }", {}, send=send, sleep=lambda seconds: None)
    assert sent == ["POST"]


def test_there_is_one_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """``request`` goes through ``github.retrying``: it has no loop of its own to drift."""
    used: list[bool] = []
    real = gh.retrying

    def spy(send: gh.Http, budget: gh.Budget, *, repeat: bool = False) -> gh.Http:
        used.append(repeat)
        return real(send, budget, repeat=repeat)

    monkeypatch.setattr(fb, "retrying", spy)
    send, _ = _sender(gh.Reply(200, []))
    fb.request("GET", URL, "t", send=send, sleep=lambda seconds: None)
    fb.post_status("o/r", "a" * 40, {}, "t", send=send, sleep=lambda seconds: None)
    assert used == [False, True]


def test_each_retry_is_said_on_standard_error_only(capsys: pytest.CaptureFixture[str]) -> None:
    send, _ = _sender(gh.Reply(502, None), gh.Reply(200, []))
    fb.request("GET", URL, "t", send=send, sleep=lambda seconds: None)
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == "GitHub is unavailable (502, attempt 1 of 3); retrying in 15 s\n"


def _comments(more: bool) -> dict[str, object]:
    """Return one page of a thread's comments."""
    return {"nodes": [{"id": "C"}], "pageInfo": {"hasNextPage": more, "endCursor": "c"}}


def _threads(more: bool, comments_more: bool = False, count: int = 1) -> gh.Reply:
    """Return one page of ``count`` review threads, each with its first page of comments."""
    nodes = [{"id": f"T{n}", "comments": _comments(comments_more)} for n in range(count)]
    page = {"nodes": nodes, "pageInfo": {"hasNextPage": more, "endCursor": "p"}}
    return gh.Reply(200, {"data": {"repository": {"pullRequest": {"reviewThreads": page}}}})


def _more_comments(more: bool) -> gh.Reply:
    """Return a further page of one thread's comments."""
    return gh.Reply(200, {"data": {"node": {"comments": _comments(more)}}})


def _list(*replies: gh.Reply) -> tuple[list[dict[str, Any]], int]:
    """List a pull request's threads over canned replies; return them and the requests made."""
    send, sent = _sender(*replies)
    threads = fb.pr_threads("t", "o", "r", 7, send=send, sleep=lambda seconds: None)
    return threads, len(sent)


def test_a_thread_listing_that_never_ends_is_an_error() -> None:
    send, sent = _sender(_threads(more=True))
    with pytest.raises(fb.TooLong, match="more than 50 pages of review threads"):
        fb.pr_threads("t", "o", "r", 7, send=send, sleep=lambda seconds: None)
    assert len(sent) == 50


def test_a_comment_listing_that_never_ends_is_an_error() -> None:
    send, sent = _sender(_threads(more=False, comments_more=True), _more_comments(more=True))
    with pytest.raises(fb.TooLong, match="more than 50 pages of comments"):
        fb.pr_threads("t", "o", "r", 7, send=send, sleep=lambda seconds: None)
    assert len(sent) == 50  # the thread's page, which carries the first, and 49 more


def test_a_listing_that_ends_at_the_limit_is_read_whole() -> None:
    """Exactly 50 pages of threads, and a thread with exactly 50 pages of comments."""
    threads, asked = _list(*[_threads(more=True)] * 49, _threads(more=False))
    assert len(threads) == 50 and asked == 50
    pages = [_more_comments(more=True)] * 48 + [_more_comments(more=False)]
    threads, asked = _list(_threads(more=False, comments_more=True), *pages)
    assert asked == 50 and len(threads) == 1 and len(threads[0]["comments"]) == 50


def test_the_two_limits_do_not_multiply() -> None:
    """A hundred threads with two more pages of comments each: one ceiling for the listing."""
    more = [_more_comments(more=True), _more_comments(more=False)] * 100
    send, sent = _sender(_threads(more=True, comments_more=True, count=100), *more)
    with pytest.raises(fb.TooLong, match="more than 200 requests to list"):
        fb.pr_threads("t", "o", "r", 7, send=send, sleep=lambda seconds: None)
    assert len(sent) == fb.MAX_THREAD_REQUESTS == 200


def test_a_file_listing_that_never_ends_is_an_error() -> None:
    """One file a page, for ever: the count never reaches GitHub's limit, the pages do."""
    page = gh.Reply(200, [{"filename": "a.py"}], "https://api.github.com/next")
    send, sent = _sender(page)
    with pytest.raises(fb.TooLong, match="more than 31 pages of files"):
        Api("t", "o/r", send=send, sleep=lambda seconds: None).files(7)
    assert len(sent) == 31


def test_a_file_listing_of_thirty_full_pages_less_one_file_is_read_whole() -> None:
    full = gh.Reply(200, [{"filename": "a.py"}] * 100, "https://api.github.com/next")
    last = gh.Reply(200, [{"filename": "a.py"}] * 99)
    send, sent = _sender(*[full] * 29, last)
    assert len(Api("t", "o/r", send=send, sleep=lambda seconds: None).files(7)) == 2999
    assert len(sent) == 30


def test_the_listing_of_closed_pull_requests_has_an_end() -> None:
    """Closed, never merged, all recent: without a limit the next page is asked for ever."""
    recent = {"number": 1, "merged_at": None, "updated_at": "9999-01-01T00:00:00Z"}
    send, sent = _sender(gh.Reply(200, [recent], "https://api.github.com/next"))
    with pytest.raises(fb.TooLong, match="closed pull requests has more than 50 pages"):
        fb.recent_merged_prs("t", "o/r", send=send, sleep=lambda seconds: None)
    assert len(sent) == 50
    send, sent = _sender(
        *[gh.Reply(200, [recent], "https://api.github.com/next")] * 49, gh.Reply(200, [recent])
    )
    assert fb.recent_merged_prs("t", "o/r", send=send, sleep=lambda seconds: None) == []
    assert len(sent) == 50


@pytest.mark.parametrize(
    ("pages", "found", "asked"),
    [
        ([gh.Reply(200, [])], [], 1),
        ([gh.Reply(200, {"message": "not a list"})], [], 1),
        (
            [
                gh.Reply(
                    200,
                    [{"number": 3, "merged_at": "x", "updated_at": "9999-01-01T00:00:00Z"}],
                    "https://api.github.com/next",
                ),
                gh.Reply(200, [], "https://api.github.com/next"),
            ],
            [3],
            2,
        ),
    ],
    ids=["no-closed-pull-request", "a-reply-that-is-no-list", "an-empty-second-page"],
)
def test_a_listing_of_closed_pull_requests_that_ends_is_not_too_long(
    pages: list[gh.Reply], found: list[int], asked: int
) -> None:
    """An empty page is the end of the list, whatever next page it names."""
    send, sent = _sender(*pages)
    assert fb.recent_merged_prs("t", "o/r", send=send, sleep=lambda seconds: None) == found
    assert len(sent) == asked
