"""Tests for the shared reads of a pull request (devloop.pull_reader).

The council's own tests drive the pull request and its change through these reads. Here:
a status is read by the name asked for, not only the council's.
"""

from __future__ import annotations

import pytest
from budgets import quiet
from test_council_status import HEAD, Fake

from devloop.pull_reader import PullReader, Status
from devloop.review import feedback as fb


def _reader(fake: Fake) -> PullReader:
    """Return the shared reads, answered by ``fake``."""
    return PullReader("t", "o/r", send=fake, budget=quiet())


def test_a_status_is_read_by_the_name_asked_for() -> None:
    fake = Fake(["src/app.py"], current="success", said="fine")
    fake.raw_status = {"context": "Base check", "state": "success", "description": "fine"}
    assert _reader(fake).status(HEAD, "Base check") == Status("success", "fine")
    assert _reader(fake).status(HEAD, "Council review") is None  # another name is not it


def test_a_named_status_with_no_state_is_not_read_as_none() -> None:
    fake = Fake(["src/app.py"], current="success")
    fake.raw_status = {"context": "Base check", "description": "fine"}
    with pytest.raises(fb.FeedbackError, match="GitHub's Base check status has no state"):
        _reader(fake).status(HEAD, "Base check")


def test_the_pull_request_s_base_branch_is_read_with_its_base_commit() -> None:
    """One read gives both: the name, as GitHub gave it, is not yet checked."""
    fake = Fake(["src/app.py"])
    fake.pulls = [{**fake.pulls[0], "base": {"ref": "release/1.x", "repo": {"full_name": "o/r"}}}]
    assert _reader(fake).pull(7).base_ref == "release/1.x"
    fake.pulls = [{**fake.pulls[0], "base": {"repo": {"full_name": "o/r"}}}]
    assert _reader(fake).pull(7).base_ref is None
