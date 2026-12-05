"""The one way devloop's Python talks to GitHub's API: one request, its retries, its budget.

Only the standard library is used. The token goes only in the ``Authorization`` header,
only to ``https://api.github.com/``, and no redirect is followed (:func:`http`). It
imports nothing from the review package; a command that uses it may still load the
review's modules for other things (the gate's reader does, through ``feedback``). No
other module opens a connection but the exceptions ``tests/test_one_sender.py`` names.

A read (a GET, or a GraphQL query) that fails in passing (a 429, 500, 502, 503 or 504,
or a lost connection) is tried again, within one budget for the whole run
(:func:`retrying`, :class:`Budget`); once that budget's time is used up nothing more is
asked (:class:`Spent`). A write is sent once, unless its caller says it may be repeated.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import HTTPException, HTTPMessage, InvalidURL
from typing import IO, Any

from devloop.errors import ReviewError

GITHUB_API = "https://api.github.com"
GITHUB_GRAPHQL = f"{GITHUB_API}/graphql"
TIMEOUT_SECONDS = 30
#: The replies that say "try again": too many requests, or GitHub's own failure.
TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
#: Waits before each retry of a read that failed in passing: three tries in all.
RETRY_WAITS = (15.0, 30.0)
#: The most retries one run of the review, the feedback loop or the metrics makes over
#: all its calls, and the most time they may take (waits and failed attempts, each
#: charged the time it took). The model's time budget leaves this much free
#: (``parts.MODEL_BUDGET_SECONDS``). Requests that succeed are not counted here: they
#: are part of the job's overhead.
MAX_RETRIES = 6
RETRY_SECONDS = 180.0
#: The same for a short job (the gate, the labels check, the council status, the base
#: check, the settings check): its reads and its status posts (decision 0012).
JOB_RETRIES = 4
JOB_SECONDS = 120.0
#: What a short job keeps back for the status that says it could not check: one retry,
#: and the time of two attempts and the wait between them. With ``JOB_SECONDS`` it fits
#: the 300-second step each of those jobs runs in (``tests/test_budget_step_limits.py``).
CLOSING_RETRIES = 1
CLOSING_SECONDS = 75.0
#: ``devloop status``, run at a session's start: one retry and 45 s, so a session with
#: no network is told "not read" soon (the owner's answer, decision 0012).
STATUS_RETRIES = 1
STATUS_SECONDS = 45.0
#: Status's limit on each socket operation of an attempt: so an attempt, the 15 s wait
#: and the one retry fit in ``STATUS_SECONDS`` together, with 2 s for an attempt that runs
#: past its timeout, as a real one does (decision 0012, How to apply).
STATUS_TIMEOUT = 14.0
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')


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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follow no redirect: a request goes only where it was sent.

    Shared by every urllib sender (this client and the model sender, ``review/http.py``).
    """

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


_OPENER = urllib.request.build_opener(NoRedirect)


def http(
    method: str, url: str, token: str, body: object = None, timeout: float = TIMEOUT_SECONDS
) -> Reply:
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
        with _OPENER.open(request, timeout=timeout) as response:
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
    keep ``spent`` within ``seconds``, each attempt taken to last ``timeout`` at most
    (the sender's: ``TIMEOUT_SECONDS``, unless it sends with a shorter one): a retry
    starts only when its wait and one more failed attempt still fit (:meth:`allows`),
    and a call's first attempt is sent only when one failed attempt still fits
    (:meth:`admits`).
    """

    retries: int = MAX_RETRIES
    seconds: float = RETRY_SECONDS
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    #: A reserve sends every call's first attempt, whatever is spent: the status that
    #: says a run could not check is always tried.
    reserve: bool = False
    #: The sender's limit on each socket operation: what one failed attempt may cost.
    timeout: float = TIMEOUT_SECONDS
    used: int = field(default=0, init=False)
    spent: float = field(default=0.0, init=False)

    def allows(self, wait: float) -> bool:
        """Return whether one more retry fits: its wait, and a request that times out."""
        return self.used < self.retries and self.spent + wait + self.timeout <= self.seconds

    def charge(self, started: float) -> None:
        """Charge an attempt that failed in passing, started at ``started``.

        The work pays what it took (the timeout is per socket operation, so a slow
        GitHub leaves fewer retries); the reserve pays ``timeout`` at most.
        """
        took = self.clock() - started
        self.spent += min(took, self.timeout) if self.reserve else took

    def admits(self) -> bool:
        """Return whether a call's first attempt may be sent: a failed one still fits."""
        return self.reserve or self.spent + self.timeout <= self.seconds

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


def status_reads(
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep
) -> Budget:
    """Return ``devloop status``'s budget, for a sender with ``STATUS_TIMEOUT``."""
    return Budget(STATUS_RETRIES, STATUS_SECONDS, clock, sleep, timeout=STATUS_TIMEOUT)


def status_http(method: str, url: str, token: str, body: object = None) -> Reply:
    """Send one request as :func:`http` does, with ``STATUS_TIMEOUT`` per socket operation."""
    return http(method, url, token, body, timeout=STATUS_TIMEOUT)


def job_budget(
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep
) -> JobBudget:
    """Return one short job's budgets: its work, and the reserve for its closing status."""
    closing = Budget(CLOSING_RETRIES, CLOSING_SECONDS, clock, sleep, reserve=True)
    return JobBudget(job_reads(clock, sleep), closing)


def to_stderr(line: str) -> None:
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
    say: Callable[[str], None] = to_stderr,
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
