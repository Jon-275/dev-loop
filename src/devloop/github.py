"""Read a pull request's number and labels from the Actions event and the GitHub API.

The API is read first, because a re-run of a failed job reuses the original event
payload, which lacks a label added after the push. The payload is the fallback, on a
run's first attempt only: a re-run's payload may still carry a label since removed. The
read goes through the one GitHub client (:mod:`devloop.github_client`): the token goes
only to ``https://api.github.com/``, in the ``Authorization`` header, no redirect is
followed, and a read that fails in passing is tried again within one short job's budget.
A ``GITHUB_API_URL`` that names another host is not followed: GitHub Enterprise Server
is not supported (decision 0012), and its token is not sent to github.com either.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping

from devloop.errors import ReviewError
from devloop.github_client import GITHUB_API, Budget, Http, http, job_reads, retrying

LABELS_PER_PAGE = 100
MAX_LABEL_PAGES = 10
# ``owner/name``; a part made only of dots (``..``) would climb out of ``/repos/``.
REPOSITORY = re.compile(r"(?!\.+/)[A-Za-z0-9_.-]+/(?!\.+$)[A-Za-z0-9_.-]+")


class LabelReadError(Exception):
    """The pull request's current labels could not be read from the GitHub API."""


def pull_request(event_path: str | None) -> dict[str, object] | None:
    """Return the event payload's ``pull_request`` object, or None if unreadable or absent."""
    if not event_path:
        return None
    try:
        with open(event_path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return None
    pr = payload.get("pull_request") if isinstance(payload, dict) else None
    return pr if isinstance(pr, dict) else None


def carries_pull_request(event_path: str | None) -> bool | None:
    """Return whether the event payload carries a pull request; None if it cannot be read.

    A pull request event has ``pull_request``; ``issue_comment`` on a pull request has
    ``issue.pull_request``.
    """
    if not event_path:
        return None
    try:
        with open(event_path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    issue = payload.get("issue")
    return "pull_request" in payload or (isinstance(issue, dict) and "pull_request" in issue)


def payload_labels(event_path: str | None) -> set[str] | None:
    """Return the label names in the event payload, or None if unreadable."""
    pr = pull_request(event_path)
    found = None if pr is None else pr.get("labels")
    if not isinstance(found, list):
        return None
    return {x["name"] for x in found if isinstance(x, dict) and isinstance(x.get("name"), str)}


def head_sha(event_path: str | None) -> str | None:
    """Return the commit the event payload names as the pull request's head, or None."""
    pr = pull_request(event_path)
    head = None if pr is None else pr.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    return sha if isinstance(sha, str) and sha else None


def pr_number(event_path: str | None) -> int | None:
    """Return the pull request's number from the event payload, or None if absent.

    A PR's number never changes, so a re-run's stale payload still names the right one.
    """
    pr = pull_request(event_path)
    number = None if pr is None else pr.get("number")
    if isinstance(number, int) and not isinstance(number, bool) and number > 0:
        return number
    return None


def api_labels(
    repository: str, number: int, token: str, send: Http = http, budget: Budget | None = None
) -> set[str]:
    """Return the pull request's current label names from the GitHub API.

    Every page is read through the client, within ``budget`` (a short job's, by default).

    Raises:
        LabelReadError: with the reason (never the token or a reply's body) for an
            unusable setting, a failed or refused read, or an answer that is not labels.

    """
    if not token:
        raise LabelReadError("no GITHUB_TOKEN")
    if not REPOSITORY.fullmatch(repository):
        raise LabelReadError("no usable GITHUB_REPOSITORY")
    get = retrying(send, job_reads() if budget is None else budget)
    base = f"{GITHUB_API}/repos/{repository}/issues/{number}/labels"
    names: set[str] = set()
    # One page past the cap: an empty page there means every label was read.
    for page in range(1, MAX_LABEL_PAGES + 2):
        try:
            reply = get("GET", f"{base}?per_page={LABELS_PER_PAGE}&page={page}", token, None)
        except ReviewError as error:
            raise LabelReadError(str(error)) from None
        if reply.status >= 400:
            raise LabelReadError(f"HTTP {reply.status}")
        body = reply.data
        if not isinstance(body, list) or not all(
            isinstance(x, dict) and isinstance(x.get("name"), str) for x in body
        ):
            raise LabelReadError("the answer is not a list of labels")
        names.update(x["name"] for x in body)
        if len(body) < LABELS_PER_PAGE:
            return names
    raise LabelReadError(f"more than {MAX_LABEL_PAGES} pages of labels")


def current_labels(
    event_path: str | None, env: Mapping[str, str], send: Http = http
) -> tuple[set[str] | None, str]:
    """Return (label names, a line naming their source): the API first, the payload on failure.

    The names are None when neither source could be read, and when the API read failed
    on a re-run: the payload is used only on the first attempt (``GITHUB_RUN_ATTEMPT`` is
    1), as a re-run reuses the original payload. A ``GITHUB_API_URL`` that names another
    host than ``https://api.github.com`` sends nothing: the payload is read.
    """
    number = pr_number(event_path)
    try:
        if number is None:
            raise LabelReadError("no pull request number in the event payload")
        named = (env.get("GITHUB_API_URL") or GITHUB_API).rstrip("/")
        if named != GITHUB_API:
            raise LabelReadError(
                f"GITHUB_API_URL names another host than {GITHUB_API}; "
                "GitHub Enterprise Server is not supported"
            )
        names = api_labels(
            env.get("GITHUB_REPOSITORY", ""), number, env.get("GITHUB_TOKEN", ""), send
        )
    except LabelReadError as error:
        attempt = env.get("GITHUB_RUN_ATTEMPT", "")
        if attempt != "1":
            return None, (
                f"Labels: the GitHub API read failed ({error}); the event payload's labels "
                f"are not used on run attempt {attempt[:20] or 'unknown'}, as a re-run does not "
                "refresh them."
            )
        fallback = payload_labels(event_path)
        state = "which are unreadable too" if fallback is None else "on the run's first attempt"
        return fallback, (
            f"Labels: the GitHub API read failed ({error}); "
            f"using the event payload's labels, {state}."
        )
    return names, "Labels: read from the GitHub API when the check ran."
