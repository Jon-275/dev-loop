"""The hidden markers in review comments, as they were written and read before one module.

Pinned before one module takes over every marker (``design-one-markers-module.md``):
that refactor must change no text that is written and no value that is read. Four
markers are written: a finding's, a review's summary, a review's model usage, and a
comment batch's. Seven patterns read them then, at different strictness (an eighth reader,
the retry's check that a batch was made, compares the whole marker and is held by
``test_post_retry.py``), and comments on real pull requests carry older forms of each
that are still read.

Two layers. The first states what each pattern takes from each form. Three of the seven
are still importable; the other four left the source when the readers moved to
``review.markers``, and are kept in this file, as released, as the reference the parsers
are held to. The second states
the same through the functions that outlive the patterns (``fb.finding``,
``threads.mark_for``, ``gh.History``, ``metrics.pull_request_from``): that one must not
be edited by the refactor. Expected values are literals throughout.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from typing import Any

import pytest
from review_helpers import PROVIDER

from devloop import metrics
from devloop.review import feedback, threads
from devloop.review import github as gh
from devloop.review.body import review_body
from devloop.review.model import (
    BOT_LOGIN,
    Baseline,
    Finding,
    Increment,
    Review,
    Settings,
    ThreadMark,
    Usage,
)

BASE, SINCE, KEY = "b" * 40, "c" * 40, "a" * 16

#: Every form of every marker found on pull requests: today's, and the older ones the
#: predecessor scripts wrote (no devloop release wrote an older form).
TEXTS = {
    "finding": f"<!-- testbot-finding:{KEY} line=3 -->",
    "finding-no-line": f"<!-- testbot-finding:{KEY} -->",
    "finding-other": f"<!-- gemini-finding:{KEY} line=12 -->",
    "summary-1": "<!-- testbot-review findings=2 posted=1 -->",
    "summary-2": "<!-- testbot-review findings=2 posted=1 not_posted=1 -->",
    "summary-3": "<!-- testbot-review findings=2 posted=1 not_posted=1 unreviewed=0 -->",
    "summary-4": (
        f"<!-- testbot-review findings=2 posted=1 not_posted=1 unreviewed=0 base={BASE} -->"
    ),
    "summary-5": (
        f"<!-- testbot-review findings=2 posted=1 not_posted=1 unreviewed=3 "
        f"base={BASE} since={SINCE} -->"
    ),
    "summary-since": (
        f"<!-- testbot-review findings=2 posted=1 not_posted=1 unreviewed=0 "
        f"base={BASE} since={SINCE} -->"
    ),
    "usage-1": "<!-- model-usage: requests=2 input=10 output=5 unreported=1 -->",
    "usage-2": "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 -->",
    "usage-3": "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=77 -->",
    "finding-digit-name": f"<!-- gpt-5-finding:{KEY} line=3 -->",
    "summary-digit-name": "<!-- gpt-5-review findings=1 -->",
    "batch": "<!-- testbot-batch abababababababab.2 -->",
    "batch-unreleased": "<!-- testbot-review batch=abababababababab.2 -->",
}

#: The four patterns the readers had of their own until they moved to ``review.markers``,
#: as released. They are the reference now: this layer holds them to the literals below,
#: and ``test_markers.py`` holds the parsers to them over a corpus.
OWN = re.compile(r"<!-- testbot\-finding:([0-9a-f]{16})(?: line=(\d+))? -->")
ANY_BOT_MARKER = re.compile(r"<!-- ([a-z][a-z0-9-]*-finding):[0-9a-f]{16}(?: line=\d+)? -->")
FULL_SUMMARY = re.compile(
    r"<!-- ([a-z][a-z0-9-]*-review) findings=\d+ posted=\d+ not_posted=\d+ unreviewed=(\d+) "
    r"base=([0-9a-f]{40})(?: since=[0-9a-f]{40})? -->\s*\Z"
)
ANY_SUMMARY = re.compile(r"<!-- ([a-z][a-z0-9-]*-review) findings=")

READERS: dict[str, re.Pattern[str]] = {
    "feedback.MARKER_RE": feedback.MARKER_RE,
    "threads.own": OWN,
    "threads.any": ANY_BOT_MARKER,
    "github._SUMMARY": FULL_SUMMARY,
    "github._ANY_SUMMARY": ANY_SUMMARY,
    "metrics.SUMMARY_RE": metrics.SUMMARY_RE,
    "metrics.USAGE_RE": metrics.USAGE_RE,
}

#: What each reader takes from each text. A pair that is not here does not match.
READS: dict[tuple[str, str], tuple[str | None, ...]] = {
    ("finding", "feedback.MARKER_RE"): ("testbot", KEY, " line=3"),
    ("finding", "threads.own"): (KEY, "3"),
    ("finding", "threads.any"): ("testbot-finding",),
    ("finding-no-line", "feedback.MARKER_RE"): ("testbot", KEY, None),
    ("finding-no-line", "threads.own"): (KEY, None),
    ("finding-no-line", "threads.any"): ("testbot-finding",),
    ("finding-other", "feedback.MARKER_RE"): ("gemini", KEY, " line=12"),
    ("finding-other", "threads.any"): ("gemini-finding",),
    ("summary-1", "github._ANY_SUMMARY"): ("testbot-review",),
    ("summary-1", "metrics.SUMMARY_RE"): ("testbot",),
    ("summary-2", "github._ANY_SUMMARY"): ("testbot-review",),
    ("summary-2", "metrics.SUMMARY_RE"): ("testbot",),
    ("summary-3", "github._ANY_SUMMARY"): ("testbot-review",),
    ("summary-3", "metrics.SUMMARY_RE"): ("testbot",),
    ("summary-4", "github._SUMMARY"): ("testbot-review", "0", BASE),
    ("summary-4", "github._ANY_SUMMARY"): ("testbot-review",),
    ("summary-4", "metrics.SUMMARY_RE"): ("testbot",),
    ("summary-5", "github._SUMMARY"): ("testbot-review", "3", BASE),
    ("summary-5", "github._ANY_SUMMARY"): ("testbot-review",),
    ("summary-5", "metrics.SUMMARY_RE"): ("testbot",),
    ("finding-digit-name", "feedback.MARKER_RE"): ("gpt-5", KEY, " line=3"),
    ("finding-digit-name", "threads.any"): ("gpt-5-finding",),
    ("summary-digit-name", "github._ANY_SUMMARY"): ("gpt-5-review",),
    ("summary-digit-name", "metrics.SUMMARY_RE"): ("gpt-5",),
    ("summary-since", "github._SUMMARY"): ("testbot-review", "0", BASE),
    ("summary-since", "github._ANY_SUMMARY"): ("testbot-review",),
    ("summary-since", "metrics.SUMMARY_RE"): ("testbot",),
    ("usage-1", "metrics.USAGE_RE"): ("2", "10", "5", "1", None, None),
    ("usage-2", "metrics.USAGE_RE"): ("2", "10", "5", "1", "4", None),
    ("usage-3", "metrics.USAGE_RE"): ("2", "10", "5", "1", "4", "77"),
}


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize("reader", READERS)
def test_every_reader_takes_from_every_form_what_it_takes_today(text: str, reader: str) -> None:
    """The whole matrix: each form parses to today's values, and to no other reader's."""
    found = READERS[reader].search(f"A line before.\n{TEXTS[text]}\n")
    expected = READS.get((text, reader))
    assert (found.groups() if found else None) == expected


def test_the_table_names_every_text_and_reader() -> None:
    assert {text for text, _ in READS} <= set(TEXTS) and {r for _, r in READS} == set(READERS)
    assert not any(text.startswith("batch") for text, _ in READS)  # a batch is nobody's marker


def _finding() -> Finding:
    return Finding("P2", "app.py", 3, "Stale field", "Fix it.")


def test_a_finding_s_marker_is_written_exactly_so() -> None:
    key = hashlib.sha256(b"P2|app.py").hexdigest()[:16]
    assert (
        threads.fingerprint_marker(PROVIDER, _finding()) == f"<!-- testbot-finding:{key} line=3 -->"
    )


def test_a_summary_s_marker_is_written_exactly_so() -> None:
    review = Review(summary="s", findings=(_finding(),), unreviewed=(("b.py", "cut off"),))
    whole = review_body(PROVIDER, review, "high", 1, base=BASE)
    assert whole.split("\n")[-1] == (
        f"<!-- testbot-review findings=1 posted=1 not_posted=0 unreviewed=1 base={BASE} -->"
    )
    later = Increment(SINCE, (), (), 0, 0, 0, 0)
    since = review_body(PROVIDER, review, "high", 1, base=BASE, increment=later)
    assert since.split("\n")[-1] == (
        f"<!-- testbot-review findings=1 posted=1 not_posted=0 unreviewed=1 base={BASE} "
        f"since={SINCE} -->"
    )
    assert FULL_SUMMARY.search(whole) is not None and FULL_SUMMARY.search(since) is not None


def test_a_usage_marker_is_written_exactly_so() -> None:
    usage = Usage(requests=2, input_tokens=10, output_tokens=5, unreported=1, failed=4, run="77")
    assert usage.marker() == (
        "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=77 -->"
    )
    assert replace(usage, run="").marker() == (
        "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 -->"
    )
    assert replace(usage, run="7x").marker().endswith("failed=4 -->")  # a run that is not digits
    assert replace(usage, run="\u0667\u0667").marker().endswith("failed=4 -->")  # nor ASCII ones


def test_a_batch_s_marker_is_written_exactly_so() -> None:
    assert gh._batch_marker(PROVIDER, "ab" * 8, 2) == TEXTS["batch"]


def test_a_summary_is_a_baseline_only_as_the_last_thing_in_the_comment() -> None:
    """Three strictnesses stay apart: a round is any summary; a baseline is the full form, last."""
    full = TEXTS["summary-4"]
    assert FULL_SUMMARY.search(f"text\n{full}\n\n") is not None  # blank lines after it are fine
    assert FULL_SUMMARY.search(f"{full}\ntext after") is None
    assert ANY_SUMMARY.search(f"{full}\ntext after") is not None
    assert metrics.SUMMARY_RE.search(f"{full}\ntext after") is not None
    assert FULL_SUMMARY.search(TEXTS["summary-3"]) is None  # no base: never a baseline


def test_a_finding_marker_is_read_three_ways() -> None:
    """The feedback loop takes the first of any reviewer's.

    A reviewer's own reader takes all of its own, and the duplicate check sees any reviewer's.
    """
    both = f"{TEXTS['finding-other']}\n{TEXTS['finding']}\n{TEXTS['finding-no-line']}"
    first = feedback.MARKER_RE.search(both)
    assert first is not None and first.group(1) == "gemini"
    own = OWN
    assert own.findall(both) == [(KEY, "3"), (KEY, "")]
    assert ANY_BOT_MARKER.findall(both) == [
        "gemini-finding",
        "testbot-finding",
        "testbot-finding",
    ]


NEARLY = [
    "<!-- testbot-finding:AAAAAAAAAAAAAAAA line=3 -->",  # upper-case key
    f"<!-- testbot-finding:{KEY[:15]} line=3 -->",  # a short key
    f"<!-- testbot-finding:{KEY}a line=3 -->",  # a long key
    f"<!-- testbot-finding:{KEY[:15]}g line=3 -->",  # a key that is not hex
    f"<!-- testbot-finding:{KEY} line=-3 -->",  # a negative line
    f"<!-- testbot-finding:{KEY} line= -->",  # a line with no number
    f"<!--testbot-finding:{KEY} line=3 -->",  # no space after the opening
    f"<!-- testbot-finding:{KEY} line=3-->",  # no space before the closing
    f"<!-- Testbot-finding:{KEY} line=3 -->",  # upper-case name
    f"<!-- 1bot-finding:{KEY} line=3 -->",  # a name that starts with a digit
    f"<!-- test_bot-finding:{KEY} line=3 -->",  # an underscore in the name
    "<!-- Testbot-review findings=1 -->",
    "<!--testbot-review findings=1 -->",
    "<!-- testbot-review  findings=1 -->",
    "<!-- model-usage: requests=-2 input=10 output=5 unreported=1 -->",  # a negative count
    "<!--model-usage: requests=2 input=10 output=5 unreported=1 -->",
    "<!-- model-usage requests=2 input=10 output=5 unreported=1 -->",  # no colon
    "<!-- model-usage: requests=2 input=10 output=5 -->",  # a field missing
    "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=7x -->",
    "<!-- model-usage: requests=2 input=10 output=5 unreported=1 more=1 -->",
    "<!-- model-usage: requests=2 input=10 output=5 unreported=1",  # never closed
]


@pytest.mark.parametrize("text", NEARLY)
def test_a_marker_that_is_nearly_one_is_read_by_nobody(text: str) -> None:
    assert [name for name, reader in READERS.items() if reader.search(text)] == []


@pytest.mark.parametrize("tail", range(9))
def test_a_summary_that_is_nearly_the_full_form_is_a_round_but_no_baseline(tail: int) -> None:
    """The base it names goes to git: forty lower-case hex digits, or it is not read."""
    text = f"<!-- testbot-review findings=2 posted=1 not_posted=1 {BASELINE_TAILS[tail]}"
    assert FULL_SUMMARY.search(text) is None
    assert ANY_SUMMARY.search(text) is not None and metrics.SUMMARY_RE.search(text) is not None


def test_a_marker_in_the_middle_of_a_line_is_still_read() -> None:
    text = f"before {TEXTS['finding']} after"
    assert all(READERS[name].search(text) for name in ("feedback.MARKER_RE", "threads.own"))
    assert ANY_BOT_MARKER.search(text) is not None


def test_digits_from_other_scripts_are_read_as_digits_today() -> None:
    """Known behaviour, stated so that tightening it is one deliberate edit of this test.

    The patterns use the regex digit class, which takes any Unicode digit. Only the
    workflow's account is read and model text has its comments stripped, so nothing
    untrusted reaches them;
    the markers design (I6) makes the classes ASCII.
    """
    assert OWN.findall(f"<!-- testbot-finding:{KEY} line=\u0663 -->") == [(KEY, "\u0663")]
    assert feedback.MARKER_RE.search(f"<!-- testbot-finding:{KEY} line=\u0663 -->") is not None
    assert metrics.USAGE_RE.search(
        "<!-- model-usage: requests=\u0662 input=10 output=5 unreported=1 -->"
    )
    assert ANY_BOT_MARKER.search(f"<!-- testbot-finding:{KEY} line=\u0663 -->")
    assert FULL_SUMMARY.search(
        f"<!-- testbot-review findings=\u0663 posted=1 not_posted=1 unreviewed=0 base={BASE} -->"
    )


# --- the same, through the functions that outlive the patterns ---------------------------

REVIEWERS = {"testbot-finding": "Testbot", "gemini-finding": "Gemini"}
NAMES = metrics.Names({"testbot-finding": "Testbot"}, {"Testbot review": "Testbot"})
#: ``title_fingerprint("P2", "app.py", "Stale field")``, as a literal.
TITLE_KEY = hashlib.sha256(b"P2|app.py|stale field").hexdigest()[:16]
BOT = {"login": "github-actions"}
API_BOT = {"login": BOT_LOGIN}
SETTINGS = Settings("k", "t", "o/r", "7", "c" * 40, "d" * 40)


def _api(reviews: list[dict[str, Any]]) -> gh.Http:
    """Return a GitHub that lists ``reviews`` and says this reviewer's status passed."""

    def send(method: str, url: str, token: str, body: object) -> gh.Reply:
        if "/reviews" in url:
            return gh.Reply(200, reviews)
        return gh.Reply(
            200, [{"context": "Testbot review", "state": "success", "creator": API_BOT}]
        )

    return send


BASELINE_TAILS = [
    f"unreviewed=0 base={BASE[:39]} -->",  # a short base
    f"unreviewed=0 base={BASE}b -->",  # a long base
    f"unreviewed=0 base={BASE.upper()} -->",
    f"unreviewed=0 base={'g' * 40} -->",  # not hex
    f"unreviewed=0 base={BASE} since={SINCE[:39]} -->",
    f"unreviewed=0 base={BASE} since=main -->",
    f"unreviewed=-1 base={BASE} -->",
    f"unreviewed=0 base={BASE}-->",
    f"base={BASE} -->",  # no unreviewed count
]


def _node(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    """Return a merged pull request as the metrics query gives it, with ``reviews``."""
    page = {"hasNextPage": False}
    return {
        "number": 2,
        "title": "feat: change",
        "createdAt": "2026-11-17T10:00:00Z",
        "mergedAt": "2026-11-17T12:00:00Z",
        "additions": 100,
        "deletions": 0,
        "commits": {"totalCount": 3, "nodes": []},
        "reviews": {"pageInfo": page, "nodes": reviews},
        "reviewThreads": {"pageInfo": page, "nodes": []},
    }


def _thread(*markers: str) -> dict[str, Any]:
    """Return a thread the bot opened whose comment carries ``markers`` under its heading."""
    body = "**P2 — Stale field**\n" + "\n".join(markers) + "\n\nb"
    return {"id": "T1", "path": "app.py", "comments": [{"body": body, "url": "u", "author": BOT}]}


def _comment(*markers: str) -> dict[str, Any]:
    """Return the same comment as the REST listing gives it to the review."""
    body = _thread(*markers)["comments"][0]["body"]
    return {"id": 5, "body": body, "path": "app.py", "user": {"login": BOT_LOGIN}}


@pytest.mark.parametrize(
    ("text", "reviewer", "key"),
    [
        ("finding", "Testbot", TITLE_KEY),  # a marker with a line is keyed by its title
        ("finding-no-line", "Testbot", KEY),  # an older one by the key it carries
        ("finding-other", "Gemini", TITLE_KEY),
    ],
)
def test_the_feedback_loop_reads_each_finding_marker_as_today(
    text: str, reviewer: str, key: str
) -> None:
    found = feedback.finding(_thread(TEXTS[text]), REVIEWERS)
    assert found is not None and (found["reviewer"], found["fingerprint"]) == (reviewer, key)


def test_the_feedback_loop_takes_the_first_marker_and_only_a_configured_reviewer_s() -> None:
    three = _thread(TEXTS["finding-other"], TEXTS["finding"], TEXTS["finding-no-line"])
    found = feedback.finding(three, REVIEWERS)
    assert found is not None and found["reviewer"] == "Gemini"
    assert feedback.finding(three, {"testbot-finding": "Testbot"}) is None  # the first is nobody's
    for nearly in NEARLY[:11]:
        assert feedback.finding(_thread(nearly), REVIEWERS) is None, nearly


def test_the_review_reads_all_of_its_own_markers_and_one_of_another_s() -> None:
    mark = ThreadMark
    own = threads.mark_for(PROVIDER, _comment(TEXTS["finding"]), REVIEWERS)
    assert own == [mark("Testbot", line=3, key=KEY, title="stale field", comment_id=5)]
    old = threads.mark_for(PROVIDER, _comment(TEXTS["finding-no-line"]), REVIEWERS)
    assert old == [mark("Testbot", legacy=KEY, comment_id=5)]
    other = threads.mark_for(PROVIDER, _comment(TEXTS["finding-other"]), REVIEWERS)
    assert other == [mark("Gemini", path="app.py")]
    three = _comment(TEXTS["finding-other"], TEXTS["finding"], TEXTS["finding-no-line"])
    assert threads.mark_for(PROVIDER, three, REVIEWERS) == [*own, *old]
    stranger = f"<!-- xtestbot-finding:{KEY} line=3 -->"  # a longer name is not this reviewer's
    assert threads.mark_for(PROVIDER, _comment(stranger), REVIEWERS) == []
    by_someone = {**_comment(TEXTS["finding"]), "user": {"login": "someone"}}
    assert threads.mark_for(PROVIDER, by_someone, REVIEWERS) == []


@pytest.mark.parametrize(
    ("text", "rounds", "baseline"),
    [
        ("summary-1", 1, False),
        ("summary-2", 1, False),
        ("summary-3", 1, False),
        ("summary-4", 1, True),
        ("summary-5", 1, False),  # its review left files unreviewed
        ("summary-since", 1, True),  # an incremental review that covered everything
        ("batch", 0, False),
        ("batch-unreleased", 0, False),
    ],
)
def test_rounds_and_the_baseline_read_each_summary_as_today(
    text: str, rounds: int, baseline: bool
) -> None:
    review = {"id": 1, "user": API_BOT, "commit_id": "a" * 40, "body": f"### R\n\n{TEXTS[text]}"}
    history = gh.History(SETTINGS, PROVIDER, _api([review]))
    assert history.rounds() == rounds
    assert history.previous() == (Baseline("a" * 40, BASE) if baseline else None)
    by_someone = gh.History(SETTINGS, PROVIDER, _api([{**review, "user": {"login": "someone"}}]))
    assert by_someone.rounds() == 0 and by_someone.previous() is None


@pytest.mark.parametrize(
    ("summary", "usage", "tokens", "unmeasured"),
    [
        ("summary-1", "", {}, {"Testbot": 1}),
        ("summary-1", "usage-1", {"Testbot": [10, 5, 1, 0]}, {}),  # no ``failed``: 0
        ("summary-5", "usage-2", {"Testbot": [10, 5, 1, 4]}, {}),
        ("summary-5", "usage-3", {"Testbot": [10, 5, 1, 4]}, {}),
        ("batch", "usage-3", {}, {}),  # a batch is no summary, whatever follows it
        ("batch-unreleased", "usage-3", {}, {}),
        ("summary-digit-name", "usage-3", {}, {}),  # a reviewer that is not configured
    ],
)
def test_metrics_read_each_summary_and_usage_as_today(
    summary: str, usage: str, tokens: dict[str, list[int]], unmeasured: dict[str, int]
) -> None:
    body = TEXTS[summary] + (f"\n{TEXTS[usage]}" if usage else "")
    review = {"author": BOT, "body": body, "commit": {"oid": "a" * 40}}
    read = metrics.pull_request_from(_node([review]), NAMES)
    assert (read.tokens, read.unmeasured_summaries) == (tokens, unmeasured)
    assert read.rounds == (1 if tokens or unmeasured else 0)
    by_someone = {**review, "author": {"login": "someone"}}
    other = metrics.pull_request_from(_node([by_someone]), NAMES)
    assert (other.tokens, other.unmeasured_summaries, other.rounds) == ({}, {}, 0)


@pytest.mark.parametrize("tail", [*BASELINE_TAILS, f"unreviewed=0 base={BASE} -->\ntext after"])
def test_a_summary_that_is_not_the_full_form_last_is_a_round_and_no_baseline(tail: str) -> None:
    """Through the review's own history: counted, and never what the next review builds on."""
    body = f"### R\n\n<!-- testbot-review findings=2 posted=1 not_posted=1 {tail}"
    history = gh.History(
        SETTINGS, PROVIDER, _api([{"id": 1, "user": API_BOT, "commit_id": "a" * 40, "body": body}])
    )
    assert history.rounds() == 1 and history.previous() is None


@pytest.mark.parametrize("usage", NEARLY[14:])
def test_a_usage_marker_that_is_nearly_one_leaves_the_summary_unmeasured(usage: str) -> None:
    review = {"author": BOT, "body": f"{TEXTS['summary-4']}\n{usage}", "commit": {"oid": "a" * 40}}
    read = metrics.pull_request_from(_node([review]), NAMES)
    assert (read.tokens, read.unmeasured_summaries) == ({}, {"Testbot": 1})


@pytest.mark.parametrize("nearly", NEARLY[:11])
def test_another_reviewer_s_marker_that_is_nearly_one_is_no_mark(nearly: str) -> None:
    other = nearly.replace("testbot", "gemini").replace("Testbot", "Gemini")
    assert threads.mark_for(PROVIDER, _comment(other), REVIEWERS) == []


def test_another_reviewer_s_marker_counts_only_on_a_thread_s_first_comment() -> None:
    reply = {**_comment(TEXTS["finding-other"]), "in_reply_to_id": 1}
    assert threads.mark_for(PROVIDER, reply, REVIEWERS) == []
