"""Model requests follow no redirect, proved against two real local servers.

Server A answers every request with a redirect to server B; B records every request it
gets and answers with a JSON object. A redirect followed in any form (a GET without the
body, or a POST resending the prompt) shows as a record on B, or as B's JSON read as the
model's reply. Both servers listen on ``127.0.0.1`` only: no test here leaves the machine.
"""

from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from devloop.review import claude, http, providers
from devloop.review.model import ReviewError, Usage

anthropic = pytest.importorskip("anthropic")

REDIRECTS = [301, 302, 303, 307, 308]
PROMPT = "SECRET prompt: the diff and the files"


@dataclasses.dataclass
class Record:
    """One request server B received."""

    method: str
    path: str
    body: bytes
    headers: list[str]


class Pair:
    """Two local servers: A redirects every request to B, and B records each one."""

    def __init__(self) -> None:
        """Start both servers on free ports, each in its own daemon thread."""
        self.status = 307
        self.a_hits = 0
        self.b_records: list[Record] = []
        self._b = ThreadingHTTPServer(("127.0.0.1", 0), self._witness())
        self._a = ThreadingHTTPServer(("127.0.0.1", 0), self._redirector())
        self.a_url = f"http://127.0.0.1:{self._a.server_port}"
        self.b_url = f"http://127.0.0.1:{self._b.server_port}"
        for server in (self._a, self._b):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def close(self) -> None:
        """Stop both servers and free their ports."""
        for server in (self._a, self._b):
            server.shutdown()
            server.server_close()

    def _witness(self) -> type[BaseHTTPRequestHandler]:
        """Return B's handler: record the request and answer 200 with a JSON object."""
        pair = self

        class Witness(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                """Record the request and answer it."""
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                pair.b_records.append(Record(self.command, self.path, body, list(self.headers)))
                data = json.dumps({"from": "B"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_HEAD = _answer

            def log_message(self, format: str, *args: object) -> None:
                """Log nothing."""

        return Witness

    def _redirector(self) -> type[BaseHTTPRequestHandler]:
        """Return A's handler: read the request and answer with a redirect to B."""
        pair = self

        class Redirector(BaseHTTPRequestHandler):
            def _answer(self) -> None:
                """Count the request and redirect it to the same path on B."""
                pair.a_hits += 1
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                self.send_response(pair.status)
                self.send_header("Location", f"{pair.b_url}{self.path}")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_PUT = do_HEAD = _answer

            def log_message(self, format: str, *args: object) -> None:
                """Log nothing."""

        return Redirector


@pytest.fixture()
def pair(monkeypatch: pytest.MonkeyPatch) -> Iterator[Pair]:
    """Return two running servers, with no proxy between the client and them."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    servers = Pair()
    yield servers
    servers.close()


def test_the_witness_records_a_direct_request(pair: Pair) -> None:
    """B records what reaches it, so "B received nothing" below means something."""
    answer = http.post_json(f"{pair.b_url}/x", {"x-goog-api-key": "k"}, {"diff": "SECRET"}, 5)
    assert answer == {"from": "B"}
    [record] = pair.b_records
    assert record.method == "POST" and b"SECRET" in record.body


@pytest.mark.parametrize("code", REDIRECTS)
def test_post_json_follows_no_redirect(pair: Pair, code: int) -> None:
    """Any 3xx is an error that keeps no body and no headers, and B gets nothing.

    Without the fix, 301, 302 and 303 are followed as a GET to B, whose JSON comes back
    as the reply. 307 and 308 are refused today only because the standard library will
    not redirect a POST with them; these cases pin the rule against a library change.
    """
    pair.status = code
    with pytest.raises(http.ModelError) as caught:
        http.post_json(f"{pair.a_url}/x", {"x-goog-api-key": "k"}, {"diff": "SECRET"}, 5)
    error = caught.value
    assert (error.status, error.body, error.headers) == (code, None, {})
    assert http.describe(error) == f"HTTP {code} redirect not followed"
    assert not http.is_retryable_status(error)
    assert pair.a_hits == 1 and pair.b_records == []


@pytest.mark.parametrize("code", REDIRECTS)
def test_the_sdk_follows_no_redirect(pair: Pair, code: int) -> None:
    """The SDK client refuses every 3xx: the prompt never reaches the redirect's host."""
    pair.status = code
    send = claude.sdk_stream("key", 5, pair.a_url)
    with pytest.raises(anthropic.APIStatusError) as caught:
        send(claude.request("claude-opus-5-5", 1_000, PROMPT, "high", {"type": "object"}))
    assert caught.value.status_code == code
    assert all(b"SECRET" not in record.body for record in pair.b_records)
    assert pair.a_hits == 1 and pair.b_records == []
    assert claude.describe(caught.value) == f"HTTP {code} redirect not followed"
    assert claude.is_transient(caught.value) is False


@pytest.mark.parametrize("code", [302, 307])
@pytest.mark.parametrize("name", ["gemini", "reflection", "anthropic"])
def test_a_redirect_fails_the_review_once_and_names_only_its_status(
    pair: Pair, name: str, code: int
) -> None:
    """The review fails at once, naming the status and nothing a server chose."""
    pair.status = code
    reviewer = dataclasses.replace(providers.resolve(name, {}), base_url=pair.a_url)
    provider = providers.provider_for(reviewer, "lens")
    usage, waits = Usage(), list[float]()
    ask = providers.asker(reviewer, provider, "key", usage, sleep=waits.append, timeout=5)
    with pytest.raises(ReviewError) as caught:
        ask(PROMPT, "high")
    message = str(caught.value)
    assert message == f"{reviewer.title} request failed: HTTP {code} redirect not followed"
    assert str(pair._b.server_port) not in message and "SECRET" not in message
    assert pair.a_hits == 1 and waits == [] and pair.b_records == []
    assert (usage.failed, usage.requests) == (1, 0)
