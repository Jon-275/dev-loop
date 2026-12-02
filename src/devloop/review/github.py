"""The GitHub calls a review makes: list threads, find the last review, post a review.

Every request goes through :func:`devloop.github_client.http`: the token goes only to
``https://api.github.com/``, and no redirect is followed.

Reads are tried again within the run's one budget
(:func:`devloop.github_client.retrying`). A write is never sent again blind
(:func:`post_review`). A refusal,
a redirect, an unexpected reply or a failure that outlasts the retries fails the check
(:class:`ReviewError`): a listing that could not be read is never taken for an empty one.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from devloop.github_client import (
    GITHUB_API,
    GITHUB_GRAPHQL,
    RETRY_WAITS,
    TIMEOUT_SECONDS,
    TRANSIENT_STATUS,
    Budget,
    Http,
    Unavailable,
    Unreadable,
    http,
    to_stderr,
)
from devloop.review import markers
from devloop.review.model import (
    BOT_LOGIN,
    MAX_COMMENTS_PER_REVIEW,
    Baseline,
    Provider,
    ReviewError,
    Settings,
    ThreadMark,
    Unconfirmed,
)
from devloop.review.threads import mark_for, retired_threads

#: The most pages of unresolved-thread listings read (100 threads a page).
THREAD_PAGES = 50
#: The most pages of a commit's statuses read to find a reviewer's newest one (100 a page).
STATUS_PAGES = 10
_SHA = re.compile(r"[0-9a-f]{40}")


def _get_all(
    settings: Settings, url: str, what: str, send: Http = http, pages: int = 50
) -> list[Any]:
    """Return every item of a paginated listing, failing the check on any refusal."""
    items: list[Any] = []
    next_url: str | None = url
    limit = pages
    while next_url is not None and pages:
        reply = send("GET", next_url, settings.github_token, None)
        if reply.status >= 400:
            raise ReviewError(f"GitHub refused to list {what} ({reply.status})")
        if not isinstance(reply.data, list):
            raise ReviewError(f"GitHub's listing of {what} has an unexpected shape")
        items += reply.data
        next_url, pages = reply.next_url, pages - 1
    if next_url is not None:
        raise ReviewError(f"GitHub's listing of {what} has more than {limit} pages")
    return items


def _pr_url(settings: Settings, tail: str) -> str:
    """Return the REST URL of the pull request's ``tail`` listing."""
    return f"{GITHUB_API}/repos/{settings.repository}/pulls/{settings.pr_number}/{tail}"


_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        nodes { isResolved comments(first: 1) { nodes { databaseId } } }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""


def open_thread_comment_ids(settings: Settings, send: Http = http) -> set[int]:
    """Return the first-comment ids of the pull request's unresolved review threads.

    The REST API does not say whether a thread is resolved, so this asks GraphQL.

    Raises:
        ReviewError: GitHub refused the listing, its shape is unexpected, or it has
            more than ``THREAD_PAGES`` pages: never read as the whole list.

    """
    owner, _, name = settings.repository.partition("/")
    found: set[int] = set()
    after: str | None = None
    for _ in range(THREAD_PAGES):
        variables = {"owner": owner, "name": name, "number": int(settings.pr_number)}
        query = {"query": _THREADS_QUERY, "variables": {**variables, "after": after}}
        reply = send("POST", GITHUB_GRAPHQL, settings.github_token, query)
        if reply.status >= 400:
            raise ReviewError(f"GitHub refused to list review threads ({reply.status})")
        try:
            threads = reply.data["data"]["repository"]["pullRequest"]["reviewThreads"]
        except (KeyError, TypeError):
            raise ReviewError("GitHub's review-thread listing has an unexpected shape") from None
        for thread in threads.get("nodes") or []:
            if thread.get("isResolved"):
                continue
            for comment in (thread.get("comments") or {}).get("nodes") or []:
                if isinstance(comment.get("databaseId"), int):
                    found.add(comment["databaseId"])
        page = threads.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            return found
        after = page.get("endCursor")
    raise ReviewError(f"GitHub's listing of review threads has more than {THREAD_PAGES} pages")


def known_threads(
    settings: Settings, provider: Provider, reviewers: Mapping[str, str], send: Http = http
) -> set[ThreadMark]:
    """Return this reviewer's earlier threads, and the other reviewers' open threads.

    Only comments by the workflows' own bot carry trusted markers, so a marker someone
    else writes cannot hide a finding. An own thread a repository member marked fixed (an
    ``accepted:`` reply), or with no comment for ``OWN_THREAD_DAYS`` days, is left out, so
    a regression gets a new thread. Another reviewer's thread counts only while unresolved.
    ``reviewers`` maps each devloop reviewer's marker prefix to its name.
    """
    url = f"{_pr_url(settings, 'comments')}?per_page=100"
    comments = _get_all(settings, url, "review comments", send)
    retired = retired_threads(comments, datetime.now(UTC))
    marks: set[ThreadMark] = set()
    others: dict[int, list[ThreadMark]] = {}
    for comment in comments:
        for mark in mark_for(provider, comment, reviewers):
            if mark.reviewer == provider.name:
                if mark.comment_id not in retired:
                    marks.add(mark)
            elif isinstance(comment.get("id"), int):
                others.setdefault(comment["id"], []).append(mark)
    if others:
        unresolved = open_thread_comment_ids(settings, send)
        marks.update(m for cid, found in others.items() if cid in unresolved for m in found)
    return marks


def _batch_marker(provider: Provider, nonce: str, part: int) -> str:
    """Return the hidden line that names one batch of one post.

    It does not start as a summary marker does (``<!-- <name>-review ``): released
    metrics read every review that holds that text as a summary.
    """
    return markers.batch(provider.summary_marker, nonce, part)


def _was_made(settings: Settings, marker: str, send: Http) -> bool:
    """Return whether the workflow account's review with ``marker`` is on this head.

    Raises:
        ReviewError: GitHub refused the listing; whether the review was made is unknown.

    """
    reviews = _get_all(settings, f"{_pr_url(settings, 'reviews')}?per_page=100", "reviews", send)
    return any(
        (review.get("user") or {}).get("login") == BOT_LOGIN
        and review.get("commit_id") == settings.head_sha
        and str(review.get("body") or "").startswith(marker)
        for review in reviews
    )


def _post_batch(
    settings: Settings,
    payload: Mapping[str, Any],
    marker: str,
    send: Http,
    budget: Budget | None,
    say: Callable[[str], None],
    part: str,
) -> None:
    """Post one batch, and after a failure that may pass, again only if it was not made.

    ``part`` names the batch in the log ("part 2 of 3"). A failure after which GitHub
    may hold the review says so: the review then counts as a round though the check
    failed.

    Raises:
        Unconfirmed: the batch kept failing, GitHub answered with success but not
            with the review it made, or it could not say whether the review was made:
            the review may be on the pull request.
        ReviewError: GitHub refused the batch.

    """
    unknown = "the review may have been posted all the same"
    for wait in (*RETRY_WAITS, None):
        started = budget.clock() if budget else 0.0
        try:
            reply = send("POST", _pr_url(settings, "reviews"), settings.github_token, payload)
        except Unavailable as error:
            failure: ReviewError = error
            what = "no reply"
        except Unreadable as error:
            raise Unconfirmed(f"{error}; {unknown}") from None
        else:
            made = isinstance(reply.data, dict) and isinstance(reply.data.get("id"), int)
            if reply.status in (200, 201) and made:
                return
            if reply.status >= 400 and reply.status not in TRANSIENT_STATUS:
                raise ReviewError(f"GitHub refused the review ({reply.status})")
            if reply.status < 400:  # a success that is not the review GitHub made
                raise Unconfirmed(f"GitHub did not confirm the review ({reply.status}); {unknown}")
            failure = ReviewError(f"GitHub failed to post the review ({reply.status})")
            what = str(reply.status)
        if budget is None:
            raise Unconfirmed(f"{failure}; {unknown}")
        budget.charge(started)
        # Room for the wait, the listing and one more post.
        if wait is None or not budget.allows(wait + TIMEOUT_SECONDS):
            if wait is not None:
                say(f"GitHub did not confirm the review, {part} ({what}); no retry is left")
            raise Unconfirmed(f"{failure}; {unknown}")
        say(
            f"GitHub did not confirm the review, {part} ({what}); "
            f"checking in {wait:.0f} s whether it was made"
        )
        budget.sleep(wait)
        budget.used += 1
        budget.spent += wait
        try:
            made = _was_made(settings, marker, send)
        except ReviewError as error:
            raise Unconfirmed(f"{error}; {unknown}") from None
        if made:
            say(f"The review, {part}, was made; it is not sent again")
            return
        say(f"The review, {part}, was not made; sending it again")
    raise AssertionError("unreachable: the last attempt returns or raises")


def post_review(
    settings: Settings,
    provider: Provider,
    body: str,
    comments: Sequence[Mapping[str, Any]],
    send: Http = http,
    budget: Budget | None = None,
    say: Callable[[str], None] = to_stderr,
) -> None:
    """Post the review on the head commit, with ``comments`` as inline threads.

    Comments go in batches of :data:`MAX_COMMENTS_PER_REVIEW`, one review per batch, so
    no finding is dropped unless a batch fails. The event is ``COMMENT``: a workflow's
    ``GITHUB_TOKEN`` cannot approve pull requests, and the gate is the required check plus
    resolved threads. A batch counts as posted only when GitHub's reply is the review it
    made (a 200 or 201 with its id).

    The batch that carries ``body`` (the summary, which makes the review count as a
    round) is posted last, so a summary on the pull request means every batch is there.

    No batch is sent again blind. Each starts with a hidden marker: a nonce drawn once
    for this post, and the batch's part number. After a 429, a 5xx or a lost reply, and
    while ``budget`` allows, the reviews are listed, and the batch is sent again only if
    the workflow account has no review that starts with that marker on this head.
    Without a budget a batch is sent once.

    Raises:
        ReviewError: GitHub refused a batch, did not confirm it, or could not say
            whether it was made; later batches are not sent.

    """
    batches = [
        list(comments[start : start + MAX_COMMENTS_PER_REVIEW])
        for start in range(0, len(comments), MAX_COMMENTS_PER_REVIEW)
    ] or [[]]
    nonce = secrets.token_hex(8)
    for number in (*range(2, len(batches) + 1), 1):
        text = (
            body if number == 1 else f"{provider.header}: findings, part {number} of {len(batches)}"
        )
        marker = _batch_marker(provider, nonce, number)
        payload = {
            "commit_id": settings.head_sha,
            "event": "COMMENT",
            "body": f"{marker}\n{text}",
            "comments": batches[number - 1],
        }
        part = f"part {number} of {len(batches)}"
        _post_batch(settings, payload, marker, send, budget, say, part)


#: One review this reviewer posted: the review's id, the head it was posted on, its body.
Summary = tuple[int, str, str]


def own_summaries(settings: Settings, provider: Provider, send: Http = http) -> list[Summary]:
    """Return every review the workflows' bot posted here with this reviewer's summary marker.

    Each is one review this reviewer completed and posted: a review's further comment
    batches carry only a ``<name>-batch`` marker, which is not a summary, and a review by any
    other account is left out whatever its
    text says, so nobody but the workflow account can add to this list. Nothing an author
    can do takes one away: they cannot delete or edit the bot's review, and a force push
    leaves it on the pull request.

    Raises:
        ReviewError: GitHub refused the listing; the check fails.

    """
    own: list[Summary] = []
    for review in _get_all(
        settings, f"{_pr_url(settings, 'reviews')}?per_page=100", "reviews", send
    ):
        body = str(review.get("body") or "")
        by_bot = (review.get("user") or {}).get("login") == BOT_LOGIN
        if by_bot and markers.summary_name(body) == provider.summary_marker:
            rid = review.get("id")
            own.append((rid if isinstance(rid, int) else -1, str(review.get("commit_id")), body))
    return own


class History:
    """One reviewer's earlier reviews of one pull request, listed at most once in a run."""

    def __init__(self, settings: Settings, provider: Provider, send: Http = http) -> None:
        """Keep what the listing needs; nothing is read until it is asked for."""
        self._settings, self._provider, self._send = settings, provider, send
        self._own: list[Summary] | None = None

    def own(self) -> list[Summary]:
        """Return the reviewer's posted reviews (:func:`own_summaries`), read once."""
        if self._own is None:
            self._own = own_summaries(self._settings, self._provider, self._send)
        return self._own

    def rounds(self) -> int:
        """Return how many reviews this reviewer has posted on the pull request."""
        return len(self.own())

    def previous(self) -> Baseline | None:
        """Return the last head this reviewer completed (:func:`previous_review`)."""
        return previous_review(self._settings, self._provider, self._send, self.own())


def _newest_status(
    settings: Settings, head: str, context: str, send: Http = http
) -> dict[str, Any] | None:
    """Return the newest ``context`` status on ``head``, or ``None`` when none is found.

    GitHub lists a commit's statuses newest first, so the first match is the newest and
    no later page is read. A head collects statuses from every check that reports on it
    (each reply on a review thread adds several), so the listing can pass one page; at
    most ``STATUS_PAGES`` are read, and a status not found by then counts as none: the
    caller then reviews in full, which is the safe answer.

    Raises:
        ReviewError: GitHub refused a page, or its shape is not a list.

    """
    url: str | None = (
        f"{GITHUB_API}/repos/{settings.repository}/commits/{head}/statuses?per_page=100"
    )
    for _ in range(STATUS_PAGES):
        if url is None:
            break
        reply = send("GET", url, settings.github_token, None)
        if reply.status >= 400:
            raise ReviewError(f"GitHub refused to list commit statuses ({reply.status})")
        if not isinstance(reply.data, list):
            raise ReviewError("GitHub's listing of commit statuses has an unexpected shape")
        for status in reply.data:
            if isinstance(status, dict) and status.get("context") == context:
                return status
        url = reply.next_url
    return None


def previous_review(
    settings: Settings,
    provider: Provider,
    send: Http = http,
    own: Sequence[Summary] | None = None,
) -> Baseline | None:
    """Return the last head this reviewer completed on this pull request, or ``None``.

    That is the newest review by the workflows' bot carrying this reviewer's summary
    marker, when the marker says every file was reviewed and records its base, and the
    newest ``status_context`` status on that head is the bot's ``success``. The author
    can write neither; anything short of all of it gives ``None``, so a full review.
    ``own`` is the reviewer's posted reviews when the run has already listed them.

    Raises:
        ReviewError: GitHub refused a listing; the check fails.

    """
    if own is None:
        own = own_summaries(settings, provider, send)
    if not own:
        return None
    _, head, body = max(own, key=lambda item: item[0])
    found = markers.full_summary(body)
    if not _SHA.fullmatch(head) or found is None or found.name != provider.summary_marker:
        return None
    if not found.complete:  # the newest review was incomplete
        return None
    latest = _newest_status(settings, head, provider.status_context, send)
    if latest is None or latest.get("state") != "success":
        return None
    if (latest.get("creator") or {}).get("login") != BOT_LOGIN:
        return None
    return Baseline(head, found.base)
