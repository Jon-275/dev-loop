"""Collect what maintainers did with review findings into the feedback store.

``devloop feedback`` reads recently merged pull requests and writes ``review.feedback``:
recent accepted and rejected findings become prompt examples for the reviewers, and a
finding rejected :data:`REJECTION_THRESHOLD` times or more is suppressed (listed in the
summary, never a thread; a P1 is never suppressed). Ported from an earlier
project's review-feedback script.

How a resolved thread is read:

- Only threads the workflows' bot opened with a devloop reviewer's marker, or a review
  app's own threads (:data:`~devloop.review.model.OTHER_REVIEW_APPS`), are findings. A
  marker anyone else writes is ignored.
- Only replies from a repository owner, member or collaborator count; a fork author's,
  a bot's and other users' never do.
- A counted reply labels the finding only when it starts with one of ``labels.prefixes``
  and a colon (``accepted: fixed in abc123``, any case); the latest labelled reply wins.
  Anything else, and a thread resolved with no labelled reply, is unknown and skipped.
- An unresolved thread is skipped.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from devloop.atomic import NotFlushed, replace_file
from devloop.github_client import (
    GITHUB_API,
    GITHUB_GRAPHQL,
    RETRY_WAITS,
    TRANSIENT_STATUS,
    Budget,
    Http,
    Reply,
    Unavailable,
    http,
    retrying,
    to_stderr,
)
from devloop.review import markers
from devloop.review.markdown import clean_title, has_words, read_heading
from devloop.review.model import (
    BOT_LOGIN,
    OTHER_REVIEW_APPS,
    TRUSTED_ASSOCIATIONS,
    ReviewError,
)

#: The workflows' bot, as REST and GraphQL name it.
BOT_LOGINS = frozenset({BOT_LOGIN, BOT_LOGIN.removesuffix("[bot]")})
#: Review apps by their REST and GraphQL logins.
APP_NAMES = {
    **OTHER_REVIEW_APPS,
    **{k.removesuffix("[bot]"): v for k, v in OTHER_REVIEW_APPS.items()},
}
#: A review app's severity badge (``alt="P2"``) and its bold finding title.
APP_SEVERITY = re.compile(r'alt="(P[123])"')
APP_TITLE = re.compile(r"\*\*([^*\n]+?)\*\*")
#: Kept importable for one release; devloop reads markers with ``markers.findings``.
MARKER_RE = markers.MARKER_RE
DAYS_BACK = 30
MAX_PRS = 50
REJECTION_THRESHOLD = 3
#: The most records the store keeps, newest last.
MAX_RECORDS = 5000
#: The most pages of one listing that are read (100 records a page).
MAX_PAGES = 50
#: The most requests one listing of a pull request's review threads may take, threads
#: and their further comment pages together: 5,000 threads of up to 100 comments are 50,
#: and the rest is room for longer threads. One ceiling, so the two page limits cannot
#: multiply.
MAX_THREAD_REQUESTS = 200
#: A repository's ``owner/name`` and a full commit (SHA-1 or SHA-256), as a status's
#: URL takes them. Neither part of the name may be ``.`` or ``..``.
_REPO = re.compile(r"(?!\.{1,2}/)[A-Za-z0-9_.-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+")
_COMMIT = re.compile(r"[0-9a-f]{40,64}")
EMPTY_STORE: dict[str, Any] = {"version": 2, "records": [], "suppressed": []}

_COMMENT_FIELDS = "body url createdAt authorAssociation author { login }"
THREADS_QUERY = f"""
query($owner: String!, $repo: String!, $pr: Int!, $after: String) {{
  repository(owner: $owner, name: $repo) {{
    pullRequest(number: $pr) {{
      author {{ login }}
      reviewThreads(first: 100, after: $after) {{
        pageInfo {{ hasNextPage endCursor }}
        nodes {{
          id isResolved path
          comments(first: 100) {{
            pageInfo {{ hasNextPage endCursor }}
            nodes {{ {_COMMENT_FIELDS} }}
          }}
        }}
      }}
    }}
  }}
}}
"""
COMMENTS_QUERY = f"""
query($id: ID!, $after: String) {{
  node(id: $id) {{
    ... on PullRequestReviewThread {{
      comments(first: 100, after: $after) {{
        pageInfo {{ hasNextPage endCursor }}
        nodes {{ {_COMMENT_FIELDS} }}
      }}
    }}
  }}
}}
"""


class FeedbackError(RuntimeError):
    """GitHub refused or failed a read; nothing is written from a partial read."""

    #: The HTTP status GitHub refused the call with, or 0 when it was not a refusal.
    status: int = 0
    #: GitHub's own message in that refusal ("" when it gave none).
    said: str = ""


class TooLong(FeedbackError):
    """A listing has more pages than devloop reads; asking again gives the same answer."""


def request(
    method: str,
    url: str,
    token: str,
    body: object = None,
    *,
    send: Http = http,
    budget: Budget,
    repeat: bool = False,
) -> Reply:
    """Return a GitHub reply, or raise: a reply of 400 or more is an error here.

    The call goes through the one retry loop (``github_client.retrying``): a read is tried
    again after 15 and 30 s on a 429, 500, 502, 503 or 504, or a lost connection; a
    write is sent once, unless ``repeat`` says it is safe to send again, which only a
    commit status is (:func:`post_status`). Each retry is a line on standard error.

    ``budget`` is the run's: the command makes one and passes it to every call, so all
    of a run's retries share one count and one time. Once its time is used up a call
    is an error without being sent.

    Raises:
        FeedbackError: GitHub refused the call, could not be reached, still failed
            after the retries, or was not asked because the run's budget is used up.

    """
    try:
        reply = retrying(send, budget, repeat=repeat)(method, url, token, body)
    except ReviewError as error:  # unreachable, a refused URL, a redirect, not JSON
        raise FeedbackError(f"GitHub could not be read: {error}") from None
    return _accepted(method, url, reply)


def _accepted(method: str, url: str, reply: Reply) -> Reply:
    """Return ``reply`` when it is below 400.

    Raises:
        FeedbackError: GitHub refused the call (:func:`_refusal`).

    """
    if reply.status >= 400:
        raise _refusal(method, url, reply)
    return reply


def _refusal(method: str, url: str, reply: Reply) -> FeedbackError:
    """Return the error for a reply of 400 or more, with GitHub's status and message."""
    refused = FeedbackError(f"GitHub refused {method} {url.split('?')[0]} ({reply.status})")
    refused.status = reply.status
    message = reply.data.get("message") if isinstance(reply.data, dict) else None
    refused.said = message if isinstance(message, str) else ""
    return refused


#: What a status post that may not be sent again blind does after a failure that may
#: pass: it reads the head again first and says what it found (:func:`post_status`).
#: The reader returns ``None`` to send the status again, or the word to return.
Look = Callable[[], str | None]


def post_status(
    repo: str,
    sha: str,
    body: Mapping[str, object],
    token: str,
    *,
    send: Http = http,
    budget: Budget,
    look: Look | None = None,
    say: Callable[[str], None] = to_stderr,
) -> str:
    """Post a commit status on ``sha``: the one write that may be sent again.

    A status posted twice is two equal records and the newest decides, so a lost reply
    may be answered by posting again. No other write has that property: a review, a
    comment or an issue would be made twice (the model review checks that its post was
    not made before it sends it again).

    Without ``look`` the post is sent again like a read (``retrying``). With ``look`` it
    is sent once; after a 429, 500, 502, 503 or 504, or a lost reply, and while
    ``budget`` allows the wait and one more failed attempt, the run waits, calls
    ``look`` (a read, paid from the same budget) and sends the status again only if it
    returns ``None`` and the budget still admits a first attempt. A late repeat can then
    only follow a read that found nothing to cover (the council's status, decision 0012).

    Returns:
        ``"posted"``, or the word ``look`` returned when the status was not sent again.

    Raises:
        FeedbackError: ``repo`` or ``sha`` is not a repository's name or a full commit,
            GitHub refused the status, it still failed after the retries, or ``look``
            could not read the head (then nothing is sent again).

    """
    if not _REPO.fullmatch(repo) or not _COMMIT.fullmatch(sha):
        raise FeedbackError("a status needs a repository (owner/name) and a full commit")
    url = f"{GITHUB_API}/repos/{repo}/statuses/{sha}"
    if look is None:
        request("POST", url, token, dict(body), send=send, budget=budget, repeat=True)
        return "posted"
    if not budget.admits():
        raise FeedbackError(
            "GitHub could not be read: GitHub was not asked: this run's time for its "
            f"failures is used up ({budget.state()})"
        )
    for wait in (*RETRY_WAITS, None):
        started = budget.clock()
        reply: Reply | None = None
        try:
            reply = send("POST", url, token, dict(body))
        except Unavailable as error:
            lost = error
        except ReviewError as error:  # a refused URL, a redirect, a success not JSON
            raise FeedbackError(f"GitHub could not be read: {error}") from None
        if reply is not None and reply.status not in TRANSIENT_STATUS:
            _accepted("POST", url, reply)
            return "posted"
        budget.charge(started)
        what = "no reply" if reply is None else str(reply.status)
        if wait is None or not budget.allows(wait):
            if wait is not None:
                say(
                    f"GitHub did not confirm the status ({what}); this run's retries are "
                    f"used up ({budget.state()})"
                )
            if reply is None:
                raise FeedbackError(f"GitHub could not be read: {lost}")
            raise _refusal("POST", url, reply)
        say(
            f"GitHub did not confirm the status ({what}); reading the head in {wait:.0f} s "
            f"before sending it again (retry {budget.used + 1} of {budget.retries} in this run)"
        )
        budget.sleep(wait)
        budget.used += 1
        budget.spent += wait
        found = look()
        if found is not None:
            say(f"The status was not sent again: {found}")
            return found
        if not budget.admits():  # the read used what the post again would need
            raise FeedbackError(
                "GitHub could not be read: the status was not sent again: this run's time "
                f"for GitHub's failures is used up ({budget.state()})"
            )
        say("The head does not show the status or a verdict to keep; sending it again")
    raise AssertionError("unreachable: the last attempt returns or raises")


def graphql(
    token: str, query: str, variables: Mapping[str, Any], *, send: Http = http, budget: Budget
) -> dict[str, Any]:
    """Return the ``data`` of a GraphQL query.

    Raises:
        FeedbackError: GitHub refused it or answered with GraphQL errors.

    """
    body = {"query": query, "variables": dict(variables)}
    reply = request("POST", GITHUB_GRAPHQL, token, body, send=send, budget=budget)
    data = reply.data if isinstance(reply.data, dict) else {}
    if data.get("errors") or not isinstance(data.get("data"), dict):
        raise FeedbackError(f"GraphQL errors: {data.get('errors')}")
    found: dict[str, Any] = data["data"]
    return found


def recent_merged_prs(
    token: str, repo: str, days: int = DAYS_BACK, *, send: Http = http, budget: Budget
) -> list[int]:
    """Return the numbers of pull requests merged and updated in the last ``days`` days.

    The listing is newest-updated first, so paging stops at the first older one; at most
    :data:`MAX_PRS` are returned.

    Raises:
        FeedbackError: the listing could not be read.
        TooLong: it has more than ``MAX_PAGES`` pages within the period.

    """
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    numbers: list[int] = []
    url: str | None = (
        f"{GITHUB_API}/repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100"
    )
    for _ in range(MAX_PAGES):
        if not url or len(numbers) >= MAX_PRS:
            return numbers
        reply = request("GET", url, token, send=send, budget=budget)
        page = reply.data if isinstance(reply.data, list) else []
        if not page:
            return numbers  # the listing ended: not the same as running out of pages
        for pr in page:
            if str(pr.get("updated_at", "")) < since:
                return numbers
            if pr.get("merged_at"):
                numbers.append(int(pr["number"]))
                if len(numbers) >= MAX_PRS:
                    return numbers
        url = reply.next_url
    if url:
        raise TooLong(f"the listing of closed pull requests has more than {MAX_PAGES} pages")
    return numbers


def pr_threads(
    token: str, owner: str, name: str, number: int, *, send: Http = http, budget: Budget
) -> list[dict[str, Any]]:
    """Return every review thread of a pull request, each with all its comments.

    Raises:
        FeedbackError: a listing could not be read.
        TooLong: the threads, or one thread's comments, have more than ``MAX_PAGES``
            pages, or the whole listing takes more than ``MAX_THREAD_REQUESTS``
            requests: it is never read as the whole list.

    """
    threads: list[dict[str, Any]] = []
    after: str | None = None
    asked = 0

    def ask(query: str, variables: Mapping[str, object]) -> dict[str, Any]:
        """Send one query of this listing, counted against its ceiling."""
        nonlocal asked
        if asked >= MAX_THREAD_REQUESTS:
            raise TooLong(
                f"the pull request's review threads take more than {MAX_THREAD_REQUESTS} "
                "requests to list"
            )
        asked += 1
        return graphql(token, query, variables, send=send, budget=budget)

    for _ in range(MAX_PAGES):
        variables = {"owner": owner, "repo": name, "pr": number, "after": after}
        data = ask(THREADS_QUERY, variables)
        pr = (data.get("repository") or {}).get("pullRequest")
        if not pr:
            return threads
        page = pr["reviewThreads"]
        for thread in page["nodes"]:
            comments = thread["comments"]
            nodes, info = list(comments["nodes"]), comments["pageInfo"]
            for _ in range(MAX_PAGES - 1):  # the first page came with the thread
                if not info.get("hasNextPage"):
                    break
                more = ask(COMMENTS_QUERY, {"id": thread["id"], "after": info["endCursor"]})
                more = more["node"]["comments"]
                nodes += more["nodes"]
                info = more["pageInfo"]
            if info.get("hasNextPage"):
                raise TooLong(f"a review thread has more than {MAX_PAGES} pages of comments")
            threads.append({**thread, "comments": nodes})
        if not page["pageInfo"].get("hasNextPage"):
            return threads
        after = page["pageInfo"]["endCursor"]
    raise TooLong(f"the pull request has more than {MAX_PAGES} pages of review threads")


def title_fingerprint(severity: str, path: str, title: str) -> str:
    """Return the title-based key the reviewers' suppression matches (``legacy_fingerprint``)."""
    normalised = " ".join(title.lower().split())
    return hashlib.sha256(f"{severity}|{path}|{normalised}".encode()).hexdigest()[:16]


def counts(comment: Mapping[str, Any]) -> bool:
    """Return whether a reply counts: a repository owner, member or collaborator, not a bot."""
    login = str((comment.get("author") or {}).get("login") or "")
    if not login or login in BOT_LOGINS or login.endswith("[bot]"):
        return False
    return comment.get("authorAssociation") in TRUSTED_ASSOCIATIONS


def label(comment: Mapping[str, Any], prefixes: Sequence[str]) -> str | None:
    """Return the label a reply starts with (one of ``prefixes`` and a colon), else ``None``."""
    pattern = r"^\s*(" + "|".join(re.escape(p) for p in prefixes) + r")\s*:"
    found = re.match(pattern, str(comment.get("body") or ""), re.IGNORECASE)
    return found.group(1).lower() if found else None


def _app_finding(body: str) -> tuple[str, str] | None:
    """Return the severity and title of a review app's finding comment, or ``None``."""
    severity, title = APP_SEVERITY.search(body), APP_TITLE.search(body)
    if severity is None or title is None:
        return None
    return severity.group(1), title.group(1).strip().rstrip(".")


def finding(thread: Mapping[str, Any], reviewers: Mapping[str, str]) -> dict[str, str] | None:
    """Return what a thread's first comment says it found, or ``None`` when it is no finding.

    ``reviewers`` maps each devloop reviewer's marker prefix (``gemini-finding``) to its
    name. Only the bot's marker, or a review app's own login, makes a finding.
    """
    comments = thread.get("comments") or []
    if not comments:
        return None
    first = comments[0]
    login = (first.get("author") or {}).get("login")
    posted = str(first.get("body") or "")
    path = str(thread.get("path") or "")
    if login in BOT_LOGINS:
        # The marker is read in the text as posted. With zero-width spaces taken out first,
        # a title holding "<", one of them and "!--" would become a marker.
        marker = next(iter(markers.findings(posted)), None)
        reviewer = reviewers.get(marker.prefix) if marker else None
        if marker is None or reviewer is None:
            return None
        # A reviewer's marker makes it a finding whatever the heading says: a comment edited
        # so that its first line is no heading must not stop needing a label. The heading is
        # the first one above the marker, never below it: below is the body, model text.
        above = (read_heading(line) for line in posted[: marker.start].split("\n"))
        heading = next((found for found in above if found), None)
        severity, title = (heading.severity, heading.title) if heading else ("unknown", "")
        if has_words(title):  # as this release posts it: a long title is the capped one's
            title = clean_title(title)
        dimension = (heading.dimension if heading else None) or "unknown"
        key = title_fingerprint(severity, path, title) if marker.line is not None else marker.key
    elif login in APP_NAMES:
        found = _app_finding(posted.replace("\u200b", ""))
        if found is None:
            return None
        reviewer, (severity, title), dimension = APP_NAMES[str(login)], found, "unknown"
        key = title_fingerprint(severity, path, title)
    else:
        return None
    return {
        "reviewer": reviewer,
        "fingerprint": key,
        "severity": severity,
        "dimension": dimension,
        "title": title,
        "path": path,
        "url": str(first.get("url") or ""),
        "thread": str(thread.get("id") or ""),
    }


def labels_of(thread: Mapping[str, Any], prefixes: Sequence[str]) -> list[tuple[str, str]]:
    """Return each counted labelled reply of a thread: its label and when it was written."""
    found = []
    for comment in (thread.get("comments") or [])[1:]:
        tag = label(comment, prefixes) if counts(comment) else None
        if tag is not None:
            found.append((tag, str(comment.get("createdAt") or "")))
    return found


def classify_thread(
    thread: Mapping[str, Any], reviewers: Mapping[str, str], prefixes: Sequence[str]
) -> dict[str, Any] | None:
    """Return the feedback record for one resolved, labelled finding thread, or ``None``."""
    if not thread.get("isResolved"):
        return None
    found = finding(thread, reviewers)
    labelled = labels_of(thread, prefixes)
    if found is None or not labelled:
        return None  # not a finding, or unknown: never used
    outcome, when = labelled[-1]
    return {**found, "outcome": outcome, "labelled_at": when}


def suppressions(
    records: Sequence[Mapping[str, Any]], names: Sequence[str]
) -> list[dict[str, Any]]:
    """Return findings of the devloop reviewers ``names`` rejected often enough, never a P1.

    A review app's records feed the lessons only; it is not tuned from here.
    """
    rejected = [
        r
        for r in records
        if r.get("outcome") == "rejected"
        and r.get("severity") != "P1"
        and r.get("reviewer") in names
    ]
    tally = Counter((r["reviewer"], r["fingerprint"]) for r in rejected)
    last = {(r["reviewer"], r["fingerprint"]): r.get("url", "") for r in rejected}
    return [
        {"reviewer": reviewer, "fingerprint": fp, "rejections": n, "url": last[(reviewer, fp)]}
        for (reviewer, fp), n in sorted(tally.items())
        if n >= REJECTION_THRESHOLD
    ]


def record_key(record: Mapping[str, Any]) -> tuple[str, int, str]:
    """Return a record's identity: the reviewer, the pull request and the review thread.

    A record from before thread ids were stored falls back to its fingerprint.
    """
    thread = str(record.get("thread") or "") or f"fingerprint:{record.get('fingerprint')}"
    return (str(record.get("reviewer")), int(record.get("pr") or 0), thread)


def collect(
    token: str,
    repo: str,
    existing: Mapping[str, Any],
    reviewers: Mapping[str, str],
    prefixes: Sequence[str],
    *,
    send: Http = http,
    budget: Budget | None = None,
) -> dict[str, Any]:
    """Return the store ``existing`` updated with feedback from recently merged pull requests.

    A thread read again replaces its saved record, so a changed label is believed; records
    of pull requests outside the window are kept. Every read of the run shares ``budget``
    (6 retries and 180 s when none is given).

    Raises:
        FeedbackError: a read failed; the caller writes nothing.

    """
    merged: dict[tuple[str, int, str], dict[str, Any]] = {
        record_key(r): r
        for r in existing.get("records") or []
        if isinstance(r, dict) and "reviewer" in r
    }
    for record in _records(token, repo, reviewers, prefixes, send, budget or Budget()):
        if record.get("thread"):  # a record saved before thread ids is keyed by fingerprint
            merged.pop(record_key({**record, "thread": ""}), None)
        merged[record_key(record)] = record
    records = list(merged.values())[-MAX_RECORDS:]
    return {
        "version": 2,
        "records": records,
        "suppressed": suppressions(records, sorted(set(reviewers.values()))),
    }


def _records(
    token: str,
    repo: str,
    reviewers: Mapping[str, str],
    prefixes: Sequence[str],
    send: Http,
    budget: Budget,
) -> Iterator[dict[str, Any]]:
    """Yield feedback records from recently merged pull requests, one per labelled thread."""
    owner, name = repo.split("/", 1)
    for number in recent_merged_prs(token, repo, send=send, budget=budget):
        for thread in pr_threads(token, owner, name, number, send=send, budget=budget):
            record = classify_thread(thread, reviewers, prefixes)
            if record is not None:
                yield {**record, "pr": number}


def load_store(path: Path) -> dict[str, Any]:
    """Return the store at ``path``, or an empty one when it is missing.

    Raises:
        FeedbackError: the file exists but is not a JSON object, so it is never overwritten
            with a store that has lost its records.

    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return dict(EMPTY_STORE)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FeedbackError(f"{path} cannot be read: {error}") from None
    if not isinstance(data, dict):
        raise FeedbackError(f"{path} is not a JSON object")
    return data


def main(root: Path, env: Mapping[str, str]) -> int:
    """Update the store ``review.feedback`` names; 0 when written, 1 on a failed read or write.

    2 on bad setup. Nothing is written when any read fails, so a store never loses records
    to a partial read, and the store is replaced whole, so a failed write leaves it as it was.
    """
    import sys

    from devloop.config import ConfigError, load_config
    from devloop.review.command import marker_names

    token, repo = env.get("GITHUB_TOKEN", ""), env.get("GITHUB_REPOSITORY", "")
    try:
        config = load_config(root / "devloop.toml")
    except ConfigError as error:
        print(f"devloop feedback: {error}", file=sys.stderr)
        return 2
    if not config.review.feedback or not token or "/" not in repo:
        print(
            "devloop feedback: set review.feedback in devloop.toml, and GITHUB_TOKEN and "
            "GITHUB_REPOSITORY (owner/name)",
            file=sys.stderr,
        )
        return 2
    path = root / config.review.feedback
    try:
        store = collect(token, repo, load_store(path), marker_names(config), config.labels.prefixes)
    except FeedbackError as error:
        print(f"devloop feedback: {error}; nothing written", file=sys.stderr)
        return 1
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        replace_file(path, json.dumps(store, indent=2) + "\n")
    except NotFlushed as error:
        print(f"devloop feedback: warning: {error}", file=sys.stderr)
    except OSError as error:
        print(
            f"devloop feedback: could not write {path}: {error}; the store is as it was",
            file=sys.stderr,
        )
        return 1
    held = len(store["suppressed"])
    print(f"Collected feedback: {len(store['records'])} records, {held} suppressed.")
    return 0
