"""The hidden markers in review comments, as they are written and read today.

Pinned before one module takes over every marker (``design-one-markers-module.md``):
that refactor must change no text that is written and no value that is read. Four
markers are written: a finding's, a review's summary, a review's model usage, and a
comment batch's. Seven patterns read them, at different strictness, and comments on
real pull requests carry older forms of each that are still read.

These tests state today's behaviour as literal text and literal values, never by
calling the code under test for the expected side, so they hold whichever module the
patterns live in.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace

import pytest
from review_helpers import PROVIDER

from devloop import metrics
from devloop.review import feedback, threads
from devloop.review import github as gh
from devloop.review.body import review_body
from devloop.review.model import Finding, Increment, Review, Usage

BASE, SINCE, KEY = "b" * 40, "c" * 40, "a" * 16

#: Every form of every marker found on pull requests: today's, and the older ones the
#: predecessor scripts and earlier releases wrote.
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
    "usage-1": "<!-- model-usage: requests=2 input=10 output=5 unreported=1 -->",
    "usage-2": "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 -->",
    "usage-3": "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=77 -->",
    "batch": "<!-- testbot-batch abababababababab.2 -->",
    "batch-unreleased": "<!-- testbot-review batch=abababababababab.2 -->",
}

READERS: dict[str, re.Pattern[str]] = {
    "feedback.MARKER_RE": feedback.MARKER_RE,
    "threads.own": threads._marker_pattern(PROVIDER.marker_prefix),
    "threads.any": threads._ANY_BOT_MARKER,
    "github._SUMMARY": gh._SUMMARY,
    "github._ANY_SUMMARY": gh._ANY_SUMMARY,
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
    assert gh._SUMMARY.search(whole) is not None and gh._SUMMARY.search(since) is not None


def test_a_usage_marker_is_written_exactly_so() -> None:
    usage = Usage(requests=2, input_tokens=10, output_tokens=5, unreported=1, failed=4, run="77")
    assert usage.marker() == (
        "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=77 -->"
    )
    assert replace(usage, run="").marker() == (
        "<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 -->"
    )
    assert replace(usage, run="7x").marker().endswith("failed=4 -->")  # a run that is not digits


def test_a_batch_s_marker_is_written_exactly_so() -> None:
    assert gh._batch_marker(PROVIDER, "ab" * 8, 2) == TEXTS["batch"]


def test_a_summary_is_a_baseline_only_as_the_last_thing_in_the_comment() -> None:
    """Three strictnesses stay apart: a round is any summary; a baseline is the full form, last."""
    full = TEXTS["summary-4"]
    assert gh._SUMMARY.search(f"text\n{full}\n\n") is not None  # blank lines after it are fine
    assert gh._SUMMARY.search(f"{full}\ntext after") is None
    assert gh._ANY_SUMMARY.search(f"{full}\ntext after") is not None
    assert metrics.SUMMARY_RE.search(f"{full}\ntext after") is not None
    assert gh._SUMMARY.search(TEXTS["summary-3"]) is None  # no base: never a baseline


def test_a_finding_marker_is_read_three_ways() -> None:
    """The feedback loop takes the first of any reviewer's.

    A reviewer's own reader takes all of its own, and the duplicate check sees any reviewer's.
    """
    both = f"{TEXTS['finding-other']}\n{TEXTS['finding']}\n{TEXTS['finding-no-line']}"
    first = feedback.MARKER_RE.search(both)
    assert first is not None and first.group(1) == "gemini"
    own = threads._marker_pattern(PROVIDER.marker_prefix)
    assert own.findall(both) == [(KEY, "3"), (KEY, "")]
    assert threads._ANY_BOT_MARKER.findall(both) == [
        "gemini-finding",
        "testbot-finding",
        "testbot-finding",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "<!-- testbot-finding:AAAAAAAAAAAAAAAA line=3 -->",  # upper-case key
        f"<!-- testbot-finding:{KEY[:15]} line=3 -->",  # a short key
        f"<!-- testbot-finding:{KEY} line=-3 -->",  # a negative line
        f"<!--testbot-finding:{KEY} line=3-->",  # no spaces
        f"<!-- Testbot-finding:{KEY} line=3 -->",  # upper-case name
    ],
)
def test_a_marker_that_is_nearly_one_is_read_by_nobody(text: str) -> None:
    assert [name for name, reader in READERS.items() if reader.search(text)] == []
