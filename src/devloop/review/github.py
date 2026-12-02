"""The GitHub calls a review makes: list threads, find the last review, post a review.

Only the standard library is used. The token goes only in the ``Authorization`` header,
only to ``https://api.github.com/``, and no redirect is followed.

A read (a GET, or a GraphQL query) that fails in passing (a 429, 500, 502, 503 or 504,
or a lost connection) is tried again, within one budget for the whole run
(:func:`retrying`, :class:`Budget`); once that budget's time is used up nothing more is
asked (:class:`Spent`). A write is never sent again blind (:func:`post_review`). A refusal,
a redirect, an unexpected reply or a failure that outlasts the retries fails the check
(:class:`ReviewError`): a listing that could not be read is never taken for an empty one.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.client import HTTPException, HTTPMessage, InvalidURL
from typing import IO, Any

from devloop.review import markers
from devloop.review.model import (
    BOT_LOGIN,
    GITHUB_RETRY_SECONDS,
    MAX_COMMENTS_PER_REVIEW,
    Baseline,
    Provider,
    ReviewError,
    Settings,
    ThreadMark,
    Unconfirmed,
)
from devloop.review.threads import mark_for, retired_threads

GITHUB_API = "https://api.github.com"
GITHUB_GRAPHQL = f"{GITHUB_API}/graphql"
TIMEOUT_SECONDS = 30
#: Waits before each retry of a read that failed in passing: three tries in all.
RETRY_WAITS = (15.0, 30.0)
#: The replies that say "try again": too many requests, or GitHub's own failure.
TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
#: The most retries one run of the review, the feedback loop or the metrics makes over
#: all its calls, and the most time they may take (waits and failed attempts, each
#: charged the time it took). The model's time budget leaves this much free
#: (``parts.MODEL_BUDGET_SECONDS``). Requests that succeed are not counted here: they
#: are part of the job's overhead.
MAX_RETRIES = 6
RETRY_SECONDS = float(GITHUB_RETRY_SECONDS)
#: The same for a short job (the gate, the labels check, the council status, the base
#: check, the settings check): its reads and its status posts (decision 0012).
JOB_RETRIES = 4
JOB_SECONDS = 120.0
#: What a short job keeps back for the status that says it could not check: one retry,
#: and the time of two attempts and the wait between them. With ``JOB_SECONDS`` it fits
#: the 300-second step each of those jobs runs in (``tests/test_budget_step_limits.py``).
CLOSING_RETRIES = 1
CLOSING_SECONDS = 75.0
#: The most pages of unresolved-thread listings read (100 threads a page).
THREAD_PAGES = 50
#: The most pages of a commit's statuses read to find a reviewer's newest one (100 a page).
STATUS_PAGES = 10
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Reply:
    """One GitHub API reply: its status, its JSON body, and the next page's URL."""

    status: int
    data: Any
    next_url: str | None = None


#: Send one request: method, URL, token and JSON body (or ``None``).
Http = Callable[[str, str, str, object], Reply]


#: A URL, method or header that cannot be put on the wire (a space, a control or
#: non-ASCII character). Not a failure that may pass: it is as unsendable the next time.
_UNSENDABLE = "this request cannot be sent to GitHub as written"


class Unavailable(ReviewError):
    """GitHub gave no usable answer, and may give one if asked again.

    It could not be reached, or it answered a 429, 500, 502, 503 or 504 with a body that
    is not JSON (a gateway's error page).
    """


class Spent(ReviewError):
    """The run's time for GitHub's failures is used up, and the request was not sent.

    Not :class:`Unavailable`: nothing was asked, so nothing can have been done, and
    asking again in this run gives the same answer.
    """


class Unreadable(ReviewError):
    """GitHub answered a request with success, and the reply is not JSON.

    For a read this is final. For a write it leaves unknown what GitHub did.
    """


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follow no redirect: the token goes where it was sent and nowhere else."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        """Return no request to follow, so the redirect reaches the caller as an error."""
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http(method: str, url: str, token: str, body: object = None) -> Reply:
    """Send one request to the GitHub API and return its reply; a 4xx or 5xx is a reply too.

    The URL must be GitHub's API: a next-page link is a URL a reply chose, and the token
    is not sent wherever it says. A redirect is not followed: followed, a POST would
    become a GET whose reply says nothing about the write.

    Raises:
        Unavailable: GitHub could not be reached, or its reply to a request that may
            yet succeed (a 2xx cut off, or a 429, 500, 502, 503 or 504) was cut off or
            is not JSON.
        ReviewError: the URL is outside GitHub's API or cannot be sent as written,
            GitHub answered with a redirect, or any other reply was cut off or is not
            JSON.

    """
    if not url.startswith(f"{GITHUB_API}/"):
        raise ReviewError(f"refusing to send the token outside {GITHUB_API}/")
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
            status, raw, link = response.status, response.read(), response.headers.get("Link")
    except urllib.error.HTTPError as error:
        if 300 <= error.code < 400:
            raise ReviewError(f"GitHub answered with a redirect ({error.code})") from None
        try:
            status, raw, link = error.code, error.read(), None
        except (OSError, HTTPException) as cut:
            # The status arrived: only one that may pass is worth asking again.
            kind = Unavailable if error.code in TRANSIENT_STATUS else ReviewError
            raise kind(
                f"GitHub's reply ({error.code}) was cut off ({type(cut).__name__})"
            ) from None
    except InvalidURL:
        raise ReviewError(_UNSENDABLE) from None
    except (urllib.error.URLError, OSError, HTTPException) as error:
        # Before ValueError: a certificate failure is both, and may pass.
        raise Unavailable(f"GitHub could not be reached ({type(error).__name__})") from None
    except ValueError:
        raise ReviewError(_UNSENDABLE) from None
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        kind = (
            Unavailable
            if status in TRANSIENT_STATUS
            else Unreadable
            if status < 300
            else ReviewError
        )
        raise kind(f"GitHub's reply ({status}) is not JSON") from None
    found = _NEXT.search(link or "")
    return Reply(status, data, found.group(1) if found else None)


@dataclass
class Budget:
    """What one run may spend on GitHub's failures: a count of retries, and a time.

    One is made where a command starts and passed to every call of that run. Charged
    to it: every wait, and the time of every attempt that failed in passing. Two rules
    keep ``spent`` within ``seconds``, each attempt taken to last ``TIMEOUT_SECONDS``
    at most: a retry starts only when its wait and one more failed attempt still fit
    (:meth:`allows`), and a call's first attempt is sent only when one failed attempt
    still fits (:meth:`admits`).
    """

    retries: int = MAX_RETRIES
    seconds: float = RETRY_SECONDS
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    #: A reserve sends every call's first attempt, whatever is spent: the status that
    #: says a run could not check is always tried.
    reserve: bool = False
    used: int = field(default=0, init=False)
    spent: float = field(default=0.0, init=False)

    def allows(self, wait: float) -> bool:
        """Return whether one more retry fits: its wait, and a request that times out."""
        return self.used < self.retries and self.spent + wait + TIMEOUT_SECONDS <= self.seconds

    def charge(self, started: float) -> None:
        """Charge an attempt that failed in passing, started at ``started``.

        The work pays what it took (the timeout is per socket operation, so a slow
        GitHub leaves fewer retries); the reserve pays ``TIMEOUT_SECONDS`` at most.
        """
        took = self.clock() - started
        self.spent += min(took, TIMEOUT_SECONDS) if self.reserve else took

    def admits(self) -> bool:
        """Return whether a call's first attempt may be sent: a failed one still fits."""
        return self.reserve or self.spent + TIMEOUT_SECONDS <= self.seconds

    def state(self) -> str:
        """Return what is used, for a notice: counts and seconds only."""
        return f"{self.used} of {self.retries} retries, {self.spent:.0f} s of {self.seconds:.0f} s"


@dataclass(frozen=True)
class JobBudget:
    """A short job's two budgets: one for its work, one kept back for its last word.

    ``work`` pays for every read and status post of the run. ``closing`` pays only for
    what a run does once it could not check: the failure status, and a read that
    decides whether to post it. So a run whose work used up its time still reports.
    """

    work: Budget
    closing: Budget

    def closed(self) -> JobBudget:
        """Return the budgets of a run that could not check: everything on the reserve."""
        return JobBudget(self.closing, self.closing)


def job_reads(
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep
) -> Budget:
    """Return a short job's budget for its work (``JOB_RETRIES``, ``JOB_SECONDS``)."""
    return Budget(JOB_RETRIES, JOB_SECONDS, clock, sleep)


def job_budget(
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep
) -> JobBudget:
    """Return one short job's budgets: its work, and the reserve for its closing status."""
    closing = Budget(CLOSING_RETRIES, CLOSING_SECONDS, clock, sleep, reserve=True)
    return JobBudget(job_reads(clock, sleep), closing)


def _to_stderr(line: str) -> None:
    """Print a retry notice to standard error, where the job log shows it.

    A runner reads workflow commands there too: only statuses and counts are printed.
    """
    print(line, file=sys.stderr)


#: How a GraphQL document that is one query starts: ``query`` with an optional name and
#: variables, or the bare ``{`` shorthand.
_QUERY_START = re.compile(r"\s*(query\b[^{]*)?\{")
#: What makes a document not plainly one query: a write, or a ``#`` comment, which
#: could hide a brace from the count below.
_WRITES = re.compile(r"\b(mutation|subscription)\b|#")


def _ends_with_its_first_operation(text: str, start: int) -> bool:
    """Return whether nothing follows the block that opens just before ``start``.

    Braces inside a quoted string are not counted. A document that never closes its
    block, or has anything after it (a second operation, a fragment), is not one query.
    """
    depth, quoted, skip = 1, False, False
    for index in range(start, len(text)):
        char = text[index]
        if skip:
            skip = False
        elif quoted:
            skip, quoted = char == "\\", char != '"'
        elif char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if not depth:
                return not text[index + 1 :].strip()
    return False


def _is_query(body: object) -> bool:
    """Return whether a GraphQL request body is plainly one query, which only reads.

    Anything else is treated as a write, which is sent once: a body that is not a
    record, one that names an operation to run (``operationName``), a text that does
    not start with a query or has anything after its first operation, or one that has
    a comment or the word ``mutation`` or ``subscription`` anywhere in it. These rules can call a
    harmless query a write; the cost is a retry not made. GitHub may have done a write
    before its reply was lost.
    """
    if not isinstance(body, dict) or body.get("operationName") is not None:
        return False
    text = body.get("query")
    if not isinstance(text, str) or _WRITES.search(text):
        return False
    opened = _QUERY_START.match(text)
    return opened is not None and _ends_with_its_first_operation(text, opened.end())


def retrying(
    send: Http,
    budget: Budget,
    say: Callable[[str], None] = _to_stderr,
    *,
    repeat: bool = False,
) -> Http:
    """Return ``send`` with reads tried again after a failure that may pass.

    A read is a GET, or a POST to the GraphQL endpoint whose body is a query
    (:func:`_is_query`); a mutation is a write. A read is tried again after
    ``RETRY_WAITS`` on a reply in ``TRANSIENT_STATUS``
    or on :class:`Unavailable`, while ``budget`` allows; then the last reply is returned,
    or the last error raised, as with no retries at all. Any other reply is returned at
    once, and any other error (a refused URL, a redirect) is raised at once. Once the
    budget's time is used up (:meth:`Budget.admits`) a read is not sent at all:
    :class:`Spent` is raised, which is a failed read like any other.

    A write is sent once and its reply returned as it is: GitHub may have made the
    review before the reply was lost, so sending it again could post it twice. With
    ``repeat``, the caller says every call through this sender is safe to send again,
    and a write is tried like a read: only a commit status is
    (:func:`devloop.review.feedback.post_status`).
    """

    def call(method: str, url: str, token: str, body: object) -> Reply:
        """Send a write once; try a read again within the shared budget."""
        read = method == "GET" or (url == GITHUB_GRAPHQL and _is_query(body))
        if not read and not repeat:
            return send(method, url, token, body)
        if not budget.admits():
            raise Spent(
                "GitHub was not asked: this run's time for its failures is used up "
                f"({budget.state()})"
            )
        tries = len(RETRY_WAITS) + 1
        for attempt, wait in enumerate((*RETRY_WAITS, None), start=1):
            started = budget.clock()
            reply, lost = None, None
            try:
                reply = send(method, url, token, body)
            except Unavailable as error:
                lost = error
            if reply is not None and reply.status not in TRANSIENT_STATUS:
                return reply
            budget.charge(started)
            what = "no reply" if reply is None else str(reply.status)
            if wait is None or not budget.allows(wait):
                if wait is not None:
                    say(
                        f"GitHub is unavailable ({what}); this run's retries are used up "
                        f"({budget.state()})"
                    )
                if lost is not None:
                    raise lost
                assert reply is not None
                return reply
            say(
                f"GitHub is unavailable ({what}, attempt {attempt} of {tries}); "
                f"retrying in {wait:.0f} s "
                f"(retry {budget.used + 1} of {budget.retries} in this run)"
            )
            budget.sleep(wait)
            budget.used += 1
            budget.spent += wait
        raise AssertionError("unreachable: the last attempt returns or raises")

    return call


def client(budget: Budget | None = None) -> Http:
    """Return the sender one review run uses for every GitHub call: one budget for all."""
    return retrying(http, Budget() if budget is None else budget)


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
    say: Callable[[str], None] = _to_stderr,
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
