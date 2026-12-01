"""Tests for the shared reads of a pull request (devloop.pull_reader).

The council's own tests drive the pull request and its change through these reads. Here:
a status is read by its name, with who posted it, so a caller can count only the
statuses of the account it trusts.
"""

from __future__ import annotations

import pytest
from test_council_status import HEAD, Fake

from devloop.council_status import Api
from devloop.pull_reader import PullReader, Status
from devloop.review import feedback as fb


def _reader(fake: Fake) -> PullReader:
    """Return the shared reads, answered by ``fake``."""
    return PullReader("t", "o/r", send=fake, sleep=lambda _: None)


@pytest.mark.parametrize(
    ("creator", "login"),
    [({"login": "github-actions[bot]"}, "github-actions[bot]"), (None, ""), ({"login": 7}, "")],
    ids=["named", "none", "not-text"],
)
def test_a_status_is_read_by_name_with_who_posted_it(creator: object, login: str) -> None:
    fake = Fake(["src/app.py"], current="success", said="fine")
    fake.raw_status = {"context": "Base check", "state": "success", "description": "fine"}
    if creator is not None:
        fake.raw_status["creator"] = creator
    assert _reader(fake).status(HEAD, "Base check") == Status("success", "fine", login)
    assert _reader(fake).status(HEAD, "Council review") is None  # another name is not it


def test_a_named_status_with_no_state_is_not_read_as_none() -> None:
    fake = Fake(["src/app.py"], current="success")
    fake.raw_status = {"context": "Base check", "description": "fine"}
    with pytest.raises(fb.FeedbackError, match="GitHub's Base check status has no state"):
        _reader(fake).status(HEAD, "Base check")


def test_the_council_s_calls_are_the_shared_reads() -> None:
    """One pull read and one comparison, whoever asks: the council adds only its own."""
    assert issubclass(Api, PullReader)
    assert Api.pull is PullReader.pull and Api.change is PullReader.change
