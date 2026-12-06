"""One JSON request to a model API with the standard library, and how to classify its errors.

A provider's error text can echo the request, and so the prompt; only the status and a
short error code are ever logged (:func:`describe`).
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any, Protocol

from devloop.github_client import NoRedirect
from devloop.review.model import MODEL_TRANSIENT_STATUS

#: An error code safe to log: a short identifier, never free text.
_SAFE_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
#: The model sender's own opener: it follows no redirect, so the prompt goes only to the
#: reviewer's endpoint and nothing another host answers is read as the review.
_OPENER = urllib.request.build_opener(NoRedirect)
#: The most of an answer (a 2xx) read: a review is at most 65,536 output tokens, about
#: 260 KB of text, up to about 1.6 MB with JSON's ``\uXXXX`` escapes, plus the envelope
#: and usage; 4 MiB leaves more than twice that. A bound on memory, not on time.
ANSWER_CAP = 4 * 1024 * 1024
#: The most of an error body read: only its ``code``, ``type`` and ``status`` are used.
ERROR_CAP = 64 * 1024


class AnswerTooLarge(ValueError):
    """The model API's answer is over :data:`ANSWER_CAP`: not read, never a partial review.

    A ValueError, so it is not retried (the request was billed). The message names only
    the cap, never a byte of the answer.
    """


class _Readable(Protocol):
    """A response body."""

    def read(self, size: int = -1, /) -> bytes:
        """Return up to ``size`` bytes; empty at the end."""
        ...


def _read_capped(body: _Readable, cap: int) -> bytes | None:
    """Return ``body`` whole, or None when it is over ``cap`` bytes (at most cap + 1 read)."""
    parts: list[bytes] = []
    size = 0
    while size <= cap:
        part = body.read(cap + 1 - size)
        if not part:
            return b"".join(parts)
        parts.append(part)
        size += len(part)
    return None


class ModelError(Exception):
    """A model API answered with an HTTP error status."""

    def __init__(self, status: int, body: object, headers: Mapping[str, str]) -> None:
        """Keep the status, the parsed error body and the response headers."""
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body
        self.headers = {k.lower(): v for k, v in headers.items()}

    def codes(self) -> list[str]:
        """Return the error's ``code``, ``type`` and ``status`` strings from its body."""
        error = self.body.get("error") if isinstance(self.body, dict) else None
        if not isinstance(error, dict):
            return []
        return [
            v
            for v in (error.get("code"), error.get("type"), error.get("status"))
            if isinstance(v, str)
        ]


def post_json(
    url: str, headers: Mapping[str, str], body: Mapping[str, Any], timeout: float
) -> dict[str, Any]:
    """Send ``body`` as JSON and return the JSON object the API answers with.

    Credentials go in ``headers``, sent as unredirected headers. No redirect is
    followed: a 3xx is a ``ModelError`` that keeps only its status. An error response
    (a refused redirect, a 4xx or a 5xx) is closed once read. An answer is read up to
    :data:`ANSWER_CAP` and an error body up to :data:`ERROR_CAP` (both read at call
    time); an error body over its cap is not parsed (``body`` None), its status kept.

    Raises:
        ModelError: the API answered with an error status or a redirect.
        TimeoutError, OSError: the request timed out or the connection failed.
        AnswerTooLarge: the answer is over :data:`ANSWER_CAP` (a ValueError).
        ValueError: the answer is not a JSON object.

    """
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            raw = _read_capped(response, ANSWER_CAP)
    except urllib.error.HTTPError as error:
        try:  # the error is the response: closed on every path, as ``with`` closes a reply
            if 300 <= error.code < 400:  # its body and headers are another host's words
                raise ModelError(error.code, None, {}) from None
            text = _read_capped(error, ERROR_CAP)
            try:
                parsed: object = json.loads(text) if text else None
            except ValueError:
                parsed = None
            raise ModelError(error.code, parsed, dict(error.headers.items())) from None
        finally:
            error.close()
    if raw is None:
        raise AnswerTooLarge(f"the model API's answer is over {ANSWER_CAP} bytes; not read")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("the model API's answer is not a JSON object")
    return data


def is_network_error(error: BaseException) -> bool:
    """Return whether ``error`` is a timeout or a lost connection, worth retrying."""
    if isinstance(error, urllib.error.URLError) and not isinstance(error, urllib.error.HTTPError):
        return isinstance(error.reason, OSError)
    return isinstance(
        error,
        TimeoutError
        | socket.timeout
        | ConnectionError
        | http.client.RemoteDisconnected
        | http.client.IncompleteRead,
    )


def is_retryable_status(error: ModelError, extra: frozenset[int] = frozenset()) -> bool:
    """Return whether the status may succeed on retry, unless the API says not to retry."""
    if error.headers.get("x-should-retry", "").strip().lower() == "false":
        return False
    return error.status in MODEL_TRANSIENT_STATUS | extra


def describe(error: BaseException) -> str:
    """Return a log-safe name for ``error``: the HTTP status and error code, or its type."""
    if isinstance(error, ModelError):
        if 300 <= error.status < 400:
            return f"HTTP {error.status} redirect not followed"
        code = next((c for c in error.codes() if _SAFE_CODE.fullmatch(c.lower())), None)
        return f"HTTP {error.status}" + (f" {code}" if code else "")
    return type(error).__name__
