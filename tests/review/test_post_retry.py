"""A review's post is safe to repeat: no batch is sent again blind.

States. A batch is one ``POST .../reviews``; GitHub either stored it or did not, and
the reply either arrived or was lost. Identities. Each batch carries a hidden marker:
a nonce drawn once per post, and its part number. Invariants, after any sequence of
stored and lost posts and failed listings:

- each (nonce, part) is stored at most once, so each comment is stored at most once;
- at most one stored review carries the summary, so the round count rises by at most one;
- the summary is stored only when every other part is (it is posted last);
- a post that returns without error stored every part exactly once.
"""

from __future__ import annotations

import random
import re
import secrets
from collections.abc import Callable
from typing import Any

import pytest
from review_helpers import PROVIDER

from devloop import github_client as hc
from devloop.review import github as gh
from devloop.review.model import BOT_LOGIN, MAX_COMMENTS_PER_REVIEW, ReviewError, Settings

HEAD = "d" * 40
SETTINGS = Settings("k", "t", "o/r", "7", "c" * 40, HEAD)
SUMMARY = (
    f"Summary\n\n<!-- {PROVIDER.summary_marker} findings=3 posted=3 not_posted=0 "
    f"unreviewed=0 base={'c' * 40} -->"
)
NAME = PROVIDER.summary_marker.removesuffix("-review")
MARKER = re.compile(rf"<!-- {re.escape(NAME)}-batch ([0-9a-f]+)\.(\d+) -->")
#: What can happen to one POST: stored or not, and the reply the client sees.
POSTS = ("ok", "lost", "dropped", "502-stored", "502", "429", "422")
#: What can happen to one listing of the reviews.
LISTS = ("ok", "ok", "fail", "lost")


class Hub:
    """A GitHub that stores reviews and follows a script of faults."""

    def __init__(self, posts: list[str], lists: list[str] | None = None) -> None:
        """Take what happens to each POST and each listing in turn (then ``ok``)."""
        self.posts, self.lists = list(posts), list(lists or [])
        self.stored: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.login, self.commit = BOT_LOGIN, HEAD
        #: Called with the seconds a failed request took (a fake clock's ``sleep``).
        self.takes: Callable[[float], None] = lambda seconds: None
        self.failure_seconds = 0.0

    def __call__(self, method: str, url: str, token: str, body: object) -> hc.Reply:
        """Answer one request as the script says."""
        self.calls.append(method)
        if method == "GET":
            fault = self.lists.pop(0) if self.lists else "ok"
            if fault == "ok":
                return hc.Reply(200, list(self.stored))
            self.takes(self.failure_seconds)
            if fault == "lost":
                raise hc.Unavailable("GitHub could not be reached (TimeoutError)")
            return hc.Reply(502, None)
        assert isinstance(body, dict)
        fault = self.posts.pop(0) if self.posts else "ok"
        if fault != "ok":
            self.takes(self.failure_seconds)
        if fault == "422":
            return hc.Reply(422, {})
        if fault in ("ok", "lost", "502-stored"):
            made = {"id": len(self.stored) + 1, "user": {"login": self.login}}
            self.stored.append({**made, **body, "commit_id": self.commit})
        if fault in ("lost", "dropped"):
            raise hc.Unavailable("GitHub could not be reached (TimeoutError)")
        if fault == "ok":
            return hc.Reply(200, {"id": len(self.stored)})
        return hc.Reply(429 if fault == "429" else 502, None)

    def parts(self) -> list[tuple[str, int]]:
        """Return the (nonce, part) of every stored review, in the order stored."""
        found = [MARKER.search(review["body"]) for review in self.stored]
        return [(m.group(1), int(m.group(2))) for m in found if m]


def _budget(retries: int = gh.MAX_RETRIES) -> tuple[gh.Budget, list[float]]:
    """Return a budget on a fake clock, and the sleeps it took."""
    now, slept = [0.0], []  # type: list[float], list[float]

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    return gh.Budget(retries=retries, clock=lambda: now[0], sleep=sleep), slept


def _comments(count: int) -> list[dict[str, Any]]:
    """Return ``count`` inline comments, each with its own text."""
    return [{"path": "a.py", "line": n + 1, "body": f"finding {n}"} for n in range(count)]


def _post(hub: Hub, count: int = 0, retries: int = gh.MAX_RETRIES) -> list[float]:
    """Post a review of ``count`` comments through ``hub``; return the sleeps taken."""
    budget, slept = _budget(retries)
    gh.post_review(SETTINGS, PROVIDER, SUMMARY, _comments(count), hub, budget, lambda line: None)
    return slept


@pytest.mark.parametrize("seed", range(300))
def test_after_any_faults_nothing_is_stored_twice(seed: int) -> None:
    """The end state, whatever was lost: no part twice, one summary at most, summary last."""
    rng = random.Random(seed)
    count = rng.choice([0, 1, MAX_COMMENTS_PER_REVIEW + 1, 2 * MAX_COMMENTS_PER_REVIEW + 1])
    total = max(1, -(-count // MAX_COMMENTS_PER_REVIEW))
    hub = Hub(
        [rng.choice(POSTS) for _ in range(rng.randrange(8))],
        [rng.choice(LISTS) for _ in range(rng.randrange(6))],
    )
    # As a run has it: one budget for the reads and the post, part-used by the reads,
    # and failed requests that take time.
    budget, _ = _budget(rng.randrange(gh.MAX_RETRIES + 1))
    budget.spent = rng.choice([0.0, 0.0, 45.0, 120.0])
    start = budget.spent
    hub.takes, hub.failure_seconds = budget.sleep, rng.choice([0.0, 1.0, float(hc.TIMEOUT_SECONDS)])
    send = gh.retrying(hub, budget, lambda line: None)
    try:
        gh.post_review(
            SETTINGS, PROVIDER, SUMMARY, _comments(count), send, budget, lambda line: None
        )
        posted = True
    except ReviewError:
        posted = False
    assert budget.used <= budget.retries
    # At most one failed request after the last retry the budget allowed.
    assert budget.spent <= max(start, gh.RETRY_SECONDS) + hc.TIMEOUT_SECONDS
    parts = hub.parts()
    assert len(parts) == len(hub.stored) == len(set(parts))
    assert len({nonce for nonce, _ in parts}) <= 1
    texts = [c["body"] for review in hub.stored for c in review["comments"]]
    assert len(texts) == len(set(texts))
    summaries = [review for review in hub.stored if review["body"].endswith(SUMMARY[-60:])]
    assert len(summaries) <= 1
    if summaries:
        assert {part for _, part in parts} == set(range(1, total + 1))
        hub.lists.clear()
        hub.takes = lambda seconds: None
        assert len(gh.own_summaries(SETTINGS, PROVIDER, hub)) == 1
    if posted:
        assert len(summaries) == 1 and len(texts) == count


def test_a_clean_post_adds_no_request_and_puts_the_summary_last() -> None:
    hub = Hub([])
    assert _post(hub, MAX_COMMENTS_PER_REVIEW + 1) == []
    assert hub.calls == ["POST", "POST"]
    first, last = hub.stored
    assert first["body"].endswith("part 2 of 2") and len(first["comments"]) == 1
    assert last["body"].endswith(SUMMARY) and len(last["comments"]) == MAX_COMMENTS_PER_REVIEW
    assert [part for _, part in hub.parts()] == [2, 1]


@pytest.mark.parametrize("fault", ["lost", "502-stored"])
def test_a_review_github_made_is_not_sent_again(fault: str) -> None:
    """The reply was lost, the review was made: one listing finds it, and no second POST."""
    hub = Hub([fault])
    assert _post(hub) == [15.0]
    assert hub.calls == ["POST", "GET"] and len(hub.stored) == 1


@pytest.mark.parametrize("fault", ["dropped", "502", "429"])
def test_a_review_github_did_not_make_is_sent_again(fault: str) -> None:
    hub = Hub([fault])
    assert _post(hub) == [15.0]
    assert hub.calls == ["POST", "GET", "POST"] and len(hub.stored) == 1


def test_when_the_listing_fails_nothing_is_sent_again() -> None:
    """Not knowing whether the review was made is a failed check, never a second review."""
    hub = Hub(["lost"], ["fail"])
    with pytest.raises(ReviewError, match="refused to list reviews.*may have been posted"):
        _post(hub)
    assert hub.calls == ["POST", "GET"] and len(hub.stored) == 1


@pytest.mark.parametrize(("login", "commit"), [("someone", HEAD), (BOT_LOGIN, "e" * 40)])
def test_only_the_workflow_s_review_on_this_head_counts_as_made(login: str, commit: str) -> None:
    """A marker in anyone else's review, or on another commit, is not this batch."""
    hub = Hub(["lost"])
    hub.login, hub.commit = login, commit
    _post(hub)
    assert hub.calls == ["POST", "GET", "POST"]


def test_a_post_that_keeps_failing_fails_the_check() -> None:
    hub = Hub(["502"] * 9)
    with pytest.raises(ReviewError, match=r"failed to post the review \(502\).*may have been"):
        _post(hub)
    assert hub.calls.count("POST") == 3 and hub.stored == []


def test_the_run_s_budget_bounds_the_post_too() -> None:
    hub = Hub(["dropped"])
    with pytest.raises(ReviewError, match="could not be reached"):
        _post(hub, retries=0)
    assert hub.calls == ["POST"]


@pytest.mark.parametrize("status", [401, 403, 404, 422])
def test_a_refused_post_is_final_at_once(status: int) -> None:
    calls: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        calls.append(method)
        return hc.Reply(status, {})

    budget, slept = _budget()
    with pytest.raises(ReviewError, match=f"refused the review \\({status}\\)"):
        gh.post_review(SETTINGS, PROVIDER, SUMMARY, [], send, budget)
    assert calls == ["POST"] and slept == []


def test_without_a_budget_a_post_is_sent_once() -> None:
    hub = Hub(["dropped"])
    with pytest.raises(ReviewError, match="may have been posted"):
        gh.post_review(SETTINGS, PROVIDER, SUMMARY, [], hub)
    assert hub.calls == ["POST"]


def test_each_post_draws_its_own_nonce() -> None:
    hub = Hub([])
    _post(hub, MAX_COMMENTS_PER_REVIEW + 1)
    _post(hub, MAX_COMMENTS_PER_REVIEW + 1)
    nonces = [nonce for nonce, _ in hub.parts()]
    assert nonces[0] == nonces[1] != nonces[2] == nonces[3] and len(nonces[0]) == 16


def test_the_retry_is_said_in_the_log_and_taken_from_the_budget() -> None:
    """One retry and its 15 seconds, from the budget the reads share."""
    said: list[str] = []
    budget, _ = _budget()
    gh.post_review(SETTINGS, PROVIDER, SUMMARY, [], Hub(["lost"]), budget, said.append)
    assert said == [
        "GitHub did not confirm the review, part 1 of 1 (no reply); "
        "checking in 15 s whether it was made",
        "The review, part 1 of 1, was made; it is not sent again",
    ]
    assert budget.used == 1 and budget.spent == 15.0


def test_the_log_says_when_a_post_is_sent_again_and_when_no_retry_is_left() -> None:
    said: list[str] = []
    budget, _ = _budget(retries=1)
    with pytest.raises(ReviewError, match="may have been posted"):
        gh.post_review(SETTINGS, PROVIDER, SUMMARY, [], Hub(["dropped"] * 2), budget, said.append)
    assert [line.split(" (")[0].split("; ")[-1] for line in said] == [
        "GitHub did not confirm the review, part 1 of 1",
        "sending it again",
        "GitHub did not confirm the review, part 1 of 1",
    ]
    assert said[-1].endswith("(no reply); no retry is left")


def test_a_refusal_does_not_say_the_review_may_be_there() -> None:
    with pytest.raises(ReviewError) as caught:
        _post(Hub(["422"]))
    assert str(caught.value) == "GitHub refused the review (422)"


def test_the_post_s_retries_fit_the_run_s_seconds() -> None:
    """Failed posts take time too: a retry starts only if a listing and a post still fit."""
    hub = Hub(["dropped"] * 9)
    budget, slept = _budget()
    budget.spent = 45.0  # what the run's reads used
    hub.takes, hub.failure_seconds = budget.sleep, float(hc.TIMEOUT_SECONDS)
    with pytest.raises(ReviewError):
        gh.post_review(SETTINGS, PROVIDER, SUMMARY, [], gh.retrying(hub, budget), budget, print)
    assert hub.calls == ["POST", "GET", "POST"]
    assert budget.spent == 45.0 + 30.0 + 15.0 + 30.0 <= gh.RETRY_SECONDS


def test_a_marker_quoted_inside_another_review_is_not_this_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a review that starts with the marker is the batch: a quote of it is not."""
    monkeypatch.setattr(secrets, "token_hex", lambda size: "ab" * size)
    marker = f"<!-- {NAME}-batch {'ab' * 8}.1 -->"
    hub = Hub(["dropped"])
    hub.stored.append(
        {"id": 9, "user": {"login": BOT_LOGIN}, "commit_id": HEAD, "body": f"quoted: {marker}\n"}
    )
    _post(hub)
    assert hub.calls == ["POST", "GET", "POST"] and len(hub.parts()) == 2


def test_the_log_names_the_part() -> None:
    said: list[str] = []
    budget, _ = _budget()
    comments = _comments(MAX_COMMENTS_PER_REVIEW + 1)
    gh.post_review(SETTINGS, PROVIDER, SUMMARY, comments, Hub(["lost"]), budget, said.append)
    assert said[-1] == "The review, part 2 of 2, was made; it is not sent again"


def test_no_reader_released_or_current_takes_a_batch_marker_for_another_marker() -> None:
    """Releases v0.4.0 to v0.13.0 read a review holding ``<!-- <name>-review `` as a summary.

    A project whose metrics run one of those, with reviews from this devloop, must not
    read each comment batch as one: the batch marker does not start that way.
    """
    from devloop import metrics
    from devloop.review import feedback, markers

    marker = gh._batch_marker(PROVIDER, "ab" * 8, 2)
    released_summary = re.compile(r"<!-- ([a-z][a-z0-9-]*)-review ")
    readers = [
        released_summary,
        metrics.SUMMARY_RE,
        metrics.USAGE_RE,
        feedback.MARKER_RE,
    ]
    assert [reader.pattern for reader in readers if reader.search(marker)] == []
    assert markers.findings(marker) == [] and markers.usage_of(marker) is None
    assert markers.summary_name(marker) is None and markers.full_summary(marker) is None
    assert MARKER.fullmatch(marker) is not None


def test_a_post_that_times_out_late_is_charged_the_time_it_took() -> None:
    """The review's budget is work, not a reserve: a 45 s failure costs 45 s."""
    hub = Hub(["lost"])
    budget, _ = _budget()
    hub.takes, hub.failure_seconds = budget.sleep, 45.0
    gh.post_review(SETTINGS, PROVIDER, SUMMARY, [], hub, budget, lambda line: None)
    assert hub.calls == ["POST", "GET"]
    assert budget.spent == 45.0 + 15.0
