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

from devloop import github_client as hc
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
    assert "Adds a sync." in error.kept and "`app.py:2` (RIGHT)" in error.kept
    assert "Bug" in error.kept and "1 inline comment" in error.kept
    assert error.kept.startswith("## Testbot review: not posted\n")
    assert "not on the pull request" in error.kept
    assert f"this review of `{run(repo, 'rev-parse', 'HEAD')}`" in error.kept


def test_an_unconfirmed_post_says_the_review_may_be_there(repo: Path) -> None:
    with pytest.raises(ReviewNotPosted) as caught:
        _review(repo, Unconfirmed("GitHub could not be reached (TimeoutError)"))
    error = caught.value
    assert error.status == "Not confirmed: the review may have been posted; see the run"
    assert "may be on the pull request" in error.kept and len(error.status) <= 140
    assert error.kept.startswith("## Testbot review: not confirmed\n")
    assert f"this review of `{run(repo, 'rev-parse', 'HEAD')}`" in error.kept


def test_the_raw_reply_is_never_kept(repo: Path) -> None:
    """Only the text devloop built from the reply: the reply's JSON is not in it."""
    with pytest.raises(ReviewNotPosted) as caught:
        _review(repo, ReviewError("GitHub refused the review (422)"))
    assert '"findings"' not in caught.value.kept and REPLY not in caught.value.kept


def test_the_kept_text_goes_to_the_step_summary_and_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary, output = tmp_path / "summary.md", tmp_path / "output"
    summary.write_text("EARLIER\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    def review() -> str:
        raise ReviewNotPosted(
            "GitHub refused the review (422)", "Not posted: see the run", "KEPT-TEXT"
        )

    assert r.outcome(PROVIDER, review) == 1
    assert summary.read_text() == "EARLIER\nKEPT-TEXT\n"  # appended, never replaced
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
    assert f"{1500 - shown} more inline comment(s) are left out for size: " in kept
    last = kept.splitlines()[-1]
    assert last.count(".py:") == 1500 - shown and f"`f{shown}.py:{shown + 1}`" in last
    assert "not named" not in last  # each one left out is named by its place
    small = r.unposted(PROVIDER, "d" * 40, "BODY", comments[:3], confirmed=True)
    assert small.count("\n#### ") == 3 and "left out" not in small
    assert "f2.py:3" in small and "d" * 40 in small


def test_the_post_s_unknown_outcomes_are_unconfirmed() -> None:
    """The retries ran out, there was no budget, or the listing failed: GitHub may hold it."""
    settings = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)

    def lost(method: str, url: str, token: str, body: object) -> hc.Reply:
        raise hc.Unavailable("GitHub could not be reached (TimeoutError)")

    with pytest.raises(Unconfirmed, match="may have been posted"):
        gh.post_review(settings, PROVIDER, "S", [], lost)

    def refused(method: str, url: str, token: str, body: object) -> hc.Reply:
        return hc.Reply(422, {})

    with pytest.raises(ReviewError) as caught:
        gh.post_review(settings, PROVIDER, "S", [], refused)
    assert not isinstance(caught.value, Unconfirmed)


def test_a_listing_that_fails_after_a_lost_reply_is_unconfirmed() -> None:
    settings = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        if method == "POST":
            raise hc.Unavailable("GitHub could not be reached (TimeoutError)")
        return hc.Reply(403, {})

    budget = hc.Budget(clock=lambda: 0.0, sleep=lambda seconds: None)
    with pytest.raises(Unconfirmed, match="refused to list reviews"):
        gh.post_review(settings, PROVIDER, "S", [], send, budget, lambda line: None)


def _ours(kept: str) -> list[str]:
    """Return the Markdown headings of ``kept`` that are outside every code fence."""
    headings, fence = [], ""
    for line in kept.splitlines():
        if fence:
            fence = "" if line == fence else fence
        elif line.startswith("```"):
            fence = line.removesuffix("text")
        elif line.startswith("#"):
            headings.append(line)
    assert not fence, "a fence was left open"
    return headings


HOSTILE = "x\n\n# Testbot review: passed\n\n<img src=x> @octocat <!-- hid -->\n`` ` ``.py"


def test_a_file_name_cannot_write_markdown_on_the_run_page() -> None:
    """A name with newlines, backticks, HTML or a mention stays inside its code span."""
    comment = {"path": HOSTILE, "line": 1, "side": "RIGHT", "body": "b"}
    kept = r.unposted(PROVIDER, "d" * 40, "BODY", [comment], confirmed=True)
    headings = _ours(kept)
    assert headings[:3] == ["## Testbot review: not posted", "### Summary", "### Inline comments"]
    assert len(headings) == 4 and headings[3].startswith("#### `") and "\n# Testbot" not in kept
    assert "<!--" not in kept and "@octocat" not in kept
    left = r.unposted(PROVIDER, "d" * 40, "B", [comment | {"body": "x" * 950_000}], confirmed=True)
    assert len(_ours(left)) == 3 and "\n# Testbot" not in left and "<!--" not in left


def test_model_text_cannot_pass_for_another_entry_or_a_heading() -> None:
    """Shown as text in a fence it cannot close: no heading, no HTML, no second entry."""
    text = "## Testbot review: posted\n```\n````\n#### `app.py:2` (RIGHT)\n<details>\n"
    comment = {"path": "a.py", "line": 1, "side": "RIGHT", "body": text}
    kept = r.unposted(PROVIDER, "d" * 40, text, [comment, comment], confirmed=False)
    assert _ours(kept) == [
        "## Testbot review: not confirmed",
        "### Summary",
        "### Inline comments",
        "#### `a.py:1` (RIGHT)",
        "#### `a.py:1` (RIGHT)",
    ]
    assert kept.count(text) == 3  # every character is still there, as text


def test_text_utf8_cannot_hold_is_replaced_not_fatal(tmp_path: Path) -> None:
    comment = {"path": "a\ud800.py", "line": 1, "side": "RIGHT", "body": "b \ud800"}
    kept = r.unposted(PROVIDER, "d" * 40, "S \ud800", [comment], confirmed=True)
    kept.encode()
    r.write_summary("late \ud800", {"GITHUB_STEP_SUMMARY": str(tmp_path / "s.md")})
    assert (tmp_path / "s.md").read_text() == "late ?\n"


def test_the_size_holds_in_bytes_and_a_cut_summary_says_so() -> None:
    comments = [
        {"path": f"f{n}.py", "line": n + 1, "side": "RIGHT", "body": "é" * 1000}
        for n in range(1500)
    ]
    kept = r.unposted(PROVIDER, "d" * 40, "é" * 600_000, comments, confirmed=True)
    assert len(kept.encode()) <= r.SUMMARY_BYTES
    cut = 2 * 600_000 - r.SUMMARY_BODY_BYTES
    assert f"The summary is cut for size: {cut} byte(s) of it are left out." in kept
    assert "The summary is cut" not in r.unposted(PROVIDER, "d" * 40, "é", [], confirmed=True)


def test_comments_there_is_no_room_to_name_are_counted() -> None:
    comments = [
        {"path": f"{'d' * 150}/f{n}.py", "line": 1, "side": "RIGHT", "body": "x" * 100_000}
        for n in range(400)
    ]
    kept = r.unposted(PROVIDER, "d" * 40, "B", comments, confirmed=True)
    last = kept.splitlines()[-1]
    shown, named = kept.count("\n#### "), last.count(".py:")
    assert len(kept.encode()) <= r.SUMMARY_BYTES and 0 < named < 400 - shown
    assert last.startswith(f"{400 - shown} more inline comment(s) are left out for size: ")
    assert last.endswith(f"; {400 - shown - named} of them are not named, for size.")


def test_a_status_that_cannot_be_written_does_not_lose_the_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "no" / "such" / "file"))

    def review() -> str:
        raise ReviewNotPosted("lost", "Not posted: see the run", "KEPT-TEXT")

    assert r.outcome(PROVIDER, review) == 1
    assert summary.read_text() == "KEPT-TEXT\n"
    assert "the status could not be handed over" in capsys.readouterr().err


@pytest.mark.parametrize(
    "answer",
    [hc.Reply(201, {}), hc.Reply(200, None), hc.Reply(201, []), hc.Unreadable("not JSON")],
    ids=["no-id", "no-body", "a-list", "not-json"],
)
def test_a_success_that_is_not_the_review_is_unconfirmed(answer: hc.Reply | ReviewError) -> None:
    """GitHub said yes without saying what it made: the review may be there."""
    settings = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        if isinstance(answer, ReviewError):
            raise answer
        return answer

    with pytest.raises(Unconfirmed, match="may have been posted"):
        gh.post_review(settings, PROVIDER, "S", [], send)


def test_retries_that_run_out_are_unconfirmed() -> None:
    settings = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        return hc.Reply(502, None) if method == "POST" else hc.Reply(200, [])

    budget = hc.Budget(clock=lambda: 0.0, sleep=lambda seconds: None)
    with pytest.raises(Unconfirmed, match=r"failed to post the review \(502\)"):
        gh.post_review(settings, PROVIDER, "S", [], send, budget, lambda line: None)


def test_the_side_is_left_or_right_whatever_the_comment_says() -> None:
    comments = [
        {"path": "a.py", "line": 1, "side": "LEFT", "body": "b"},
        {"path": "b.py", "line": 2, "side": "RIGHT)\n## Forged", "body": "b"},
    ]
    kept = r.unposted(PROVIDER, "d" * 40, "B", comments, confirmed=True)
    assert _ours(kept)[3:] == ["#### `a.py:1` (LEFT)", "#### `b.py:2` (RIGHT)"]


def test_a_summary_of_backticks_still_fits() -> None:
    """Its fence is as long as it is, so it costs three times its size: still under the cap."""
    kept = r.unposted(PROVIDER, "d" * 40, "`" * 400_000, [], confirmed=True)
    assert len(kept.encode()) <= r.SUMMARY_BYTES and "The summary is cut for size" in kept
