"""A review that could not be posted is never lost and never shown as posted.

Invariants. When the post fails, the check fails; the status says "not posted" (or
"not confirmed" when GitHub may hold the review); and what would have been posted, the
text devloop built and never the model's raw reply, goes to the run's step summary and
nowhere else: not standard output, not ``$GITHUB_OUTPUT``. Every comment is in it or is
counted as left out.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from review_helpers import PROVIDER, commit, run

from devloop.config import REVIEWED_FILES
from devloop.review import github as gh
from devloop.review import run as r
from devloop.review.model import (
    Effort,
    ReviewError,
    ReviewNotPosted,
    Settings,
    Unconfirmed,
)

REPLY = json.dumps(
    {
        "summary": "Adds a sync.",
        "findings": [
            {"severity": "P1", "path": "app.py", "line": 2, "title": "Bug", "body": "RAW-BODY"}
        ],
        "not_posted": [],
    }
)


def _review(repo: Path, failure: ReviewError) -> str:
    """Run one review of a one-file pull request whose post fails with ``failure``."""
    base = run(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("a = 1\nb = 2\n")
    head = commit(repo, "the pull request")

    def ask(prompt: str, effort: Effort) -> str:
        return REPLY

    def post(body: str, comments: list[dict[str, Any]]) -> None:
        raise failure

    return r.run_review(
        Settings("k", "t", "o/r", "7", base, head),
        PROVIDER,
        r.Policy(files=REVIEWED_FILES),
        name="testbot",
        ask=ask,
        known=set,
        post=post,
    )


def test_a_refused_post_keeps_what_would_have_been_posted(repo: Path) -> None:
    with pytest.raises(ReviewNotPosted) as caught:
        _review(repo, ReviewError("GitHub refused the review (422)"))
    error = caught.value
    assert str(error) == "GitHub refused the review (422)"
    assert error.status == "Not posted: GitHub did not take the review; see the run"
    assert "Adds a sync." in error.kept and "app.py:2" in error.kept and "Bug" in error.kept
    assert "1 inline comment" in error.kept and "not on the pull request" in error.kept


def test_an_unconfirmed_post_says_the_review_may_be_there(repo: Path) -> None:
    with pytest.raises(ReviewNotPosted) as caught:
        _review(repo, Unconfirmed("GitHub could not be reached (TimeoutError)"))
    error = caught.value
    assert error.status == "Not confirmed: the review may have been posted; see the run"
    assert "may be on the pull request" in error.kept and len(error.status) <= 140


def test_the_raw_reply_is_never_kept(repo: Path) -> None:
    """Only the text devloop built from the reply: the reply's JSON is not in it."""
    with pytest.raises(ReviewNotPosted) as caught:
        _review(repo, ReviewError("GitHub refused the review (422)"))
    assert '"findings"' not in caught.value.kept and REPLY not in caught.value.kept


def test_the_kept_text_goes_to_the_step_summary_and_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary, output = tmp_path / "summary.md", tmp_path / "output"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    def review() -> str:
        raise ReviewNotPosted(
            "GitHub refused the review (422)", "Not posted: see the run", "KEPT-TEXT"
        )

    assert r.outcome(PROVIDER, review) == 1
    assert summary.read_text() == "KEPT-TEXT\n"
    assert output.read_text() == "status_description=Not posted: see the run\n"
    printed = capsys.readouterr()
    assert "KEPT-TEXT" not in printed.out + printed.err
    assert printed.out == "::error title=Testbot review::GitHub refused the review (422)\n"


def test_without_a_step_summary_the_run_still_fails_as_not_posted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))

    def review() -> str:
        raise ReviewNotPosted("lost", "Not posted: see the run", "KEPT-TEXT")

    assert r.outcome(PROVIDER, review) == 1
    assert "KEPT-TEXT" not in capsys.readouterr().out


def test_a_summary_that_cannot_be_written_does_not_hide_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "no" / "such" / "file"))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))

    def review() -> str:
        raise ReviewNotPosted("lost", "Not posted: see the run", "KEPT-TEXT")

    assert r.outcome(PROVIDER, review) == 1
    printed = capsys.readouterr()
    assert "::error title=Testbot review::lost" in printed.out
    assert "could not be written to the step summary" in printed.err
    assert (tmp_path / "output").read_text() == "status_description=Not posted: see the run\n"


def test_every_comment_is_kept_or_counted() -> None:
    """Over the size a step summary takes, the rest are counted, never dropped in silence."""
    comments = [
        {"path": f"f{n}.py", "line": n + 1, "side": "RIGHT", "body": "x" * 1000}
        for n in range(1500)
    ]
    kept = r.unposted(PROVIDER, "d" * 40, "BODY", comments, confirmed=True)
    shown = kept.count("\n#### ")
    assert len(kept.encode()) <= r.SUMMARY_BYTES and 0 < shown < 1500
    assert f"{1500 - shown} more inline comment(s) are left out for size" in kept
    small = r.unposted(PROVIDER, "d" * 40, "BODY", comments[:3], confirmed=True)
    assert small.count("\n#### ") == 3 and "left out" not in small
    assert "f2.py:3" in small and "d" * 40 in small


def test_the_post_s_unknown_outcomes_are_unconfirmed() -> None:
    """The retries ran out, there was no budget, or the listing failed: GitHub may hold it."""
    settings = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)

    def lost(method: str, url: str, token: str, body: object) -> gh.Reply:
        raise gh.Unavailable("GitHub could not be reached (TimeoutError)")

    with pytest.raises(Unconfirmed, match="may have been posted"):
        gh.post_review(settings, PROVIDER, "S", [], lost)

    def refused(method: str, url: str, token: str, body: object) -> gh.Reply:
        return gh.Reply(422, {})

    with pytest.raises(ReviewError) as caught:
        gh.post_review(settings, PROVIDER, "S", [], refused)
    assert not isinstance(caught.value, Unconfirmed)


def test_a_listing_that_fails_after_a_lost_reply_is_unconfirmed() -> None:
    settings = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        if method == "POST":
            raise gh.Unavailable("GitHub could not be reached (TimeoutError)")
        return gh.Reply(403, {})

    budget = gh.Budget(clock=lambda: 0.0, sleep=lambda seconds: None)
    with pytest.raises(Unconfirmed, match="refused to list reviews"):
        gh.post_review(settings, PROVIDER, "S", [], send, budget, lambda line: None)
