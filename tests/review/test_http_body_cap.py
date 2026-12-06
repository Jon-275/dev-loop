"""The model sender reads at most a capped body: an answer over its cap is an error.

An answer (a 2xx) over :data:`~devloop.review.http.ANSWER_CAP` raises
:class:`~devloop.review.http.AnswerTooLarge`, never a partial or empty review, with no
byte of the body in its message. An error body over :data:`~devloop.review.http.ERROR_CAP`
is not parsed: the ``ModelError`` keeps its status and headers, so a retry by status
still works. The caps are read when the request is made.
"""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from typing import Any

import pytest

from devloop.review import http
from devloop.review.http import AnswerTooLarge, ModelError, describe, is_retryable_status

SECRET = "prompt-echo-SECRET"


class Reply(io.BytesIO):
    """A response: the body, read in pieces of at most 7 bytes as a socket gives them."""

    #: How many bytes were read.
    taken = 0

    def __enter__(self) -> Reply:
        """Be the response."""
        return self

    def read(self, size: int | None = -1) -> bytes:
        """Return at most 7 bytes of what is asked."""
        part = super().read(7 if size is None or size < 0 else min(size, 7))
        self.taken += len(part)
        return part


def _answer(monkeypatch: pytest.MonkeyPatch, body: bytes) -> dict[str, Any]:
    """Return what ``post_json`` makes of a 2xx answer with ``body``."""
    monkeypatch.setattr(http._OPENER, "open", lambda *a, **k: Reply(body))
    return http.post_json("http://127.0.0.1/x", {}, {"prompt": "p"}, 5.0)


def _body(size: int) -> bytes:
    """Return a JSON object of exactly ``size`` bytes that holds the secret."""
    head = json.dumps({"text": SECRET, "pad": ""}).encode()
    return head[:-2] + b"x" * (size - len(head)) + b'"}'


def test_an_answer_of_exactly_the_cap_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http, "ANSWER_CAP", 64)
    assert _answer(monkeypatch, _body(64))["text"] == SECRET


def test_an_answer_over_the_cap_is_an_error_naming_only_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not retried (a ValueError, not a network error); no byte of the body is said."""
    monkeypatch.setattr(http, "ANSWER_CAP", 64)
    with pytest.raises(AnswerTooLarge) as raised:
        _answer(monkeypatch, _body(65))
    assert str(raised.value) == "the model API's answer is over 64 bytes; not read"
    assert isinstance(raised.value, ValueError) and not http.is_network_error(raised.value)
    assert describe(raised.value) == "AnswerTooLarge"


def test_the_answer_cap_holds_a_full_review_answer() -> None:
    """65,536 output tokens, JSON-escaped at worst, with room: 4 MiB."""
    assert http.ANSWER_CAP == 4 * 1024 * 1024
    assert http.ERROR_CAP == 64 * 1024


def test_an_error_body_over_its_cap_keeps_the_status_and_is_not_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 429 with a huge body is still retryable by its status; its body is never read whole."""
    monkeypatch.setattr(http, "ERROR_CAP", 32)
    big = json.dumps({"error": {"code": "rate_limited", "message": SECRET * 4}}).encode()
    body = Reply(big)

    def refuse(*args: object, **kwargs: object) -> None:
        """Answer 429 with the big body."""
        raise urllib.error.HTTPError("http://127.0.0.1/x", 429, "status", Message(), body)

    monkeypatch.setattr(http._OPENER, "open", refuse)
    with pytest.raises(ModelError) as raised:
        http.post_json("http://127.0.0.1/x", {}, {"prompt": "p"}, 5.0)
    assert raised.value.status == 429 and raised.value.body is None
    assert is_retryable_status(raised.value)
    assert body.taken == 33 and body.closed


def test_an_error_body_within_its_cap_is_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    small = Reply(b'{"error": {"code": "overloaded"}}')

    def refuse(*args: object, **kwargs: object) -> None:
        """Answer 503 with a small body."""
        raise urllib.error.HTTPError("http://127.0.0.1/x", 503, "status", Message(), small)

    monkeypatch.setattr(http._OPENER, "open", refuse)
    with pytest.raises(ModelError) as raised:
        http.post_json("http://127.0.0.1/x", {}, {"prompt": "p"}, 5.0)
    assert raised.value.codes() == ["overloaded"]
