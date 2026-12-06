"""An error response from a model API (a refused redirect, a 4xx or a 5xx) is closed."""

from __future__ import annotations

import io
import urllib.error
from email.message import Message

import pytest

from devloop.review import http


class Body(io.BytesIO):
    """A response body; with ``fails``, reading it times out, as a stalled socket does."""

    def __init__(self, data: bytes, *, fails: bool = False) -> None:
        """Keep the bytes and whether a read fails."""
        super().__init__(data)
        self.fails = fails

    def read(self, size: int | None = -1) -> bytes:
        """Return the bytes, or time out."""
        if self.fails:
            raise TimeoutError("timed out")
        return super().read(size)


@pytest.mark.parametrize(
    ("code", "body", "raised"),
    [
        (307, Body(b"another host's words"), http.ModelError),
        (500, Body(b'{"error": {"code": "overloaded"}}'), http.ModelError),
        (429, Body(b"not json"), http.ModelError),
        (503, Body(b"", fails=True), TimeoutError),
    ],
    ids=["refused-redirect", "5xx-json", "4xx-text", "read-times-out"],
)
def test_every_error_response_is_closed(
    monkeypatch: pytest.MonkeyPatch, code: int, body: Body, raised: type[Exception]
) -> None:
    """Closed on every path, the one that raises while reading included.

    The test holds the error, so only the sender's own close can close it (not the
    garbage collector).
    """
    held: list[urllib.error.HTTPError] = []

    def answer(*args: object, **kwargs: object) -> None:
        """Answer with the error status."""
        held.append(urllib.error.HTTPError("http://127.0.0.1/x", code, "status", Message(), body))
        raise held[-1]

    monkeypatch.setattr(http._OPENER, "open", answer)
    with pytest.raises(raised):
        http.post_json("http://127.0.0.1/x", {}, {"prompt": "p"}, 5.0)
    assert held and body.closed
