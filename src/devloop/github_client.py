"""The one way devloop's Python talks to GitHub's API: one request, and its reply.

Only the standard library is used. The token goes only in the ``Authorization`` header,
only to ``https://api.github.com/``, and no redirect is followed (:func:`http`). It
imports nothing from the review package; a command that uses it may still load the
review's modules for other things (the gate's reader does, through ``feedback``).
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPMessage, InvalidURL
from typing import IO, Any

from devloop.errors import ReviewError

GITHUB_API = "https://api.github.com"
GITHUB_GRAPHQL = f"{GITHUB_API}/graphql"
TIMEOUT_SECONDS = 30
#: The replies that say "try again": too many requests, or GitHub's own failure.
TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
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
