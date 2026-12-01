"""The writers and parsers of the hidden markers in review comments (``review/markers.py``).

Invariants (``design-one-markers-module.md``): the text each writer returns is the pinned
text (the pinned tests hold the functions that call them); every form on pull requests parses to
the values the seven patterns took from it; no parser takes another marker's text; and a
parser never normalises what it reads. The module knows nothing of accounts: a caller
keeps its own check of who wrote the comment beside the parse.

The readers use these parsers. This file holds the parsers to the patterns the readers
had of their own (kept in the pinned file, as released), over every pinned form and a
generated corpus, and holds that no other module holds an HTML comment in its code.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import itertools
import random
import re
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from review_helpers import PROVIDER

from devloop import metrics
from devloop.review import feedback, markers, threads
from devloop.review import github as gh
from devloop.review.model import BOT_LOGIN

# The forms pinned before this module existed, read from that file as it stands: the
# same texts, never a second copy that could drift from them.
_SPEC = importlib.util.spec_from_file_location(
    "markers_pinned", Path(__file__).with_name("test_markers_pinned.py")
)
assert _SPEC is not None and _SPEC.loader is not None
_PINNED = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PINNED)
TEXTS: dict[str, str] = _PINNED.TEXTS
NEARLY: list[str] = _PINNED.NEARLY
BASELINE_TAILS: list[str] = _PINNED.BASELINE_TAILS
BASE: str = _PINNED.BASE
SINCE: str = _PINNED.SINCE
KEY: str = _PINNED.KEY


def test_each_writer_returns_the_pinned_text() -> None:
    assert markers.finding("testbot-finding", KEY, 3) == TEXTS["finding"]
    assert (
        markers.summary(
            "testbot-review", findings=2, posted=1, not_posted=1, unreviewed=0, base=BASE
        )
        == TEXTS["summary-4"]
    )
    assert (
        markers.summary(
            "testbot-review",
            findings=2,
            posted=1,
            not_posted=1,
            unreviewed=3,
            base=BASE,
            since=SINCE,
        )
        == TEXTS["summary-5"]
    )
    assert markers.usage(2, 10, 5, 1, 4, "77") == TEXTS["usage-3"]
    assert markers.usage(2, 10, 5, 1, 4, "") == TEXTS["usage-2"]
    assert markers.usage(2, 10, 5, 1, 4, "7x") == TEXTS["usage-2"]  # a run that is not digits
    assert markers.usage(2, 10, 5, 1, 4, "٧٧") == TEXTS["usage-2"]  # nor ASCII ones
    assert markers.batch("testbot-review", "ab" * 8, 2) == TEXTS["batch"]
    # A reviewer named "code-review" has the summary name "code-review-review".
    assert markers.batch("code-review-review", "ab" * 8, 1) == (
        "<!-- code-review-batch abababababababab.1 -->"
    )


FOUND = markers.FindingMark
READS = {
    "finding": [FOUND("testbot-finding", KEY, "3", 15)],  # after "A line before.\n"
    "finding-no-line": [FOUND("testbot-finding", KEY, None, 15)],
    "finding-other": [FOUND("gemini-finding", KEY, "12", 15)],
    "finding-digit-name": [FOUND("gpt-5-finding", KEY, "3", 15)],
}


@pytest.mark.parametrize("text", TEXTS)
def test_each_parser_reads_every_form_and_no_other_marker_s(text: str) -> None:
    body = f"A line before.\n{TEXTS[text]}\n"
    assert markers.findings(body) == READS.get(text, [])
    is_summary = text.startswith("summary")
    assert markers.summary_name(body) == (
        None if not is_summary else "gpt-5-review" if "digit" in text else "testbot-review"
    )
    full = {
        "summary-4": markers.FullSummary("testbot-review", True, BASE),
        "summary-5": markers.FullSummary("testbot-review", False, BASE),
        "summary-since": markers.FullSummary("testbot-review", True, BASE),
    }
    assert markers.full_summary(body) == full.get(text)
    used = {
        "usage-1": markers.UsageMark(2, 10, 5, 1, 0, ""),  # no ``failed``: 0, no ``run``: ""
        "usage-2": markers.UsageMark(2, 10, 5, 1, 4, ""),
        "usage-3": markers.UsageMark(2, 10, 5, 1, 4, "77"),
    }
    assert markers.usage_of(body) == used.get(text)


@pytest.mark.parametrize("text", NEARLY)
def test_a_marker_that_is_nearly_one_parses_as_nothing(text: str) -> None:
    assert markers.findings(text) == [] and markers.summary_name(text) is None
    assert markers.full_summary(text) is None and markers.usage_of(text) is None


@pytest.mark.parametrize("tail", BASELINE_TAILS)
def test_a_summary_that_is_nearly_the_full_form_has_a_name_and_no_baseline(tail: str) -> None:
    text = f"<!-- testbot-review findings=2 posted=1 not_posted=1 {tail}"
    assert markers.summary_name(text) == "testbot-review" and markers.full_summary(text) is None


def test_a_baseline_is_the_last_thing_in_the_comment_and_findings_come_in_order() -> None:
    full = TEXTS["summary-4"]
    assert markers.full_summary(f"text\n{full}\n\n") is not None
    assert markers.full_summary(f"{full}\ntext after") is None
    three = f"{TEXTS['finding-other']}\n{TEXTS['finding']} mid-line {TEXTS['finding-no-line']}"
    assert [(m.prefix, m.line) for m in markers.findings(three)] == [
        ("gemini-finding", "12"),
        ("testbot-finding", "3"),
        ("testbot-finding", None),
    ]


def test_a_parser_takes_the_text_as_it_is_and_guesses_nothing() -> None:
    """The digits are kept as written, and "0" alone means complete."""
    zero = markers.findings(f"<!-- testbot-finding:{KEY} line=0 -->")
    assert [mark.line for mark in zero] == ["0"]  # a line of 0 is a line, not "no line"
    long = "9" * 5000  # too long for int(): the parser converts nothing, so it reads it
    assert [m.line for m in markers.findings(f"<!-- testbot-finding:{KEY} line={long} -->")] == [
        long
    ]
    spaced = f"<\u200b!-- testbot-finding:{KEY} line=3 --\u200b>"
    assert markers.findings(spaced) == []  # read as posted: never with the spaces taken out
    assert markers.usage_of(
        "<!-- model-usage: requests=1 input=2 output=3 unreported=0 failed=0 run=007 -->"
    ) == markers.UsageMark(1, 2, 3, 0, 0, "007")
    opening = "<!-- testbot-review findings=2 posted=1 not_posted=1"
    for count, complete in (("0", True), ("00", False), ("1", False)):
        read = markers.full_summary(f"{opening} unreviewed={count} base={BASE} -->")
        assert read == markers.FullSummary("testbot-review", complete, BASE), count
    written = markers.summary(
        "testbot-review", findings=2, posted=1, not_posted=1, unreviewed=0, base=BASE, since=""
    )
    assert written.endswith(f"base={BASE} since= -->")  # an increment is said, even an empty one


def test_what_a_parser_returns_cannot_be_changed() -> None:
    mark = markers.findings(TEXTS["finding"])[0]
    with pytest.raises(FrozenInstanceError):
        mark.__setattr__("line", 9)


_FULL = f"<!-- testbot-review findings=2 posted=1 not_posted=1 unreviewed=0 base={BASE} -->"
_USED = "<!-- model-usage: requests=2 input=10 output=5 unreported=1"
_COUNTS = ("findings", "posted", "not_posted", "unreviewed")
_USAGE_COUNTS = ("requests", "input", "output", "unreported")
#: Where a looser or tighter pattern would differ from the readers' and the pinned
#: forms would not show it: one-letter and double-hyphen names, spacing, digits from
#: other scripts in each field, what may follow a whole summary, a run id's zeros.
_EDGES = [
    f"<!-- a-finding:{KEY} -->",
    f"<!-- a--b-finding:{KEY} line=0 -->",
    f"<\u200b!-- testbot-finding:{KEY} line=3 -->",
    f"<!-- testbot-finding:{KEY} line=3\r -->",
    f"<!--  testbot-finding:{KEY} line=3 -->",
    f"<!-- testbot-finding:{KEY} line=3  -->",
    f"<!--\ttestbot-finding:{KEY} line=3\n-->",
    "<!-- testbot-review findings 1 -->",
    "<!--  testbot-review findings=1 -->",
    _FULL.replace("findings=2", "findings=\u0663"),
    _FULL.replace("posted=1", "posted=\u0661"),
    _FULL.replace("not_posted=1", "not_posted=\u0661"),
    _FULL.replace(" not_posted=1", ""),
    _FULL.replace(" -->", f" since={'C' * 40} -->"),
    _FULL.replace(" -->", "  -->"),
    *(f"{_FULL}{after}" for after in ("\r\n", "\t", "\u00a0", "\u2028", "\x1c", "\u200b", ".")),
    f"{_USED} failed=4 run=007 -->",
    f"{_USED} failed=4 run=\u0667\u0667 -->",
    f"{_USED} run=77 -->",
    f"{_USED}  -->",
    *(
        _USED.replace(f"{field}=", f"{field}=\u0662") + " -->"
        for field in ("requests", "input", "output", "unreported")
    ),
    f"{_USED} failed=\u0664 -->",
    _USED.replace("model-usage: ", "model-usage:  ") + " -->",
    f"<!-- testbot-finding:{KEY} line=\u0663 -->",
    _FULL.replace("unreviewed=0", "unreviewed=\u0660"),
]


def _corpus() -> list[str]:
    """Return comment bodies built from every pinned form, near-miss and tail, in pairs."""
    rng = random.Random(20261130)
    pieces = [*TEXTS.values(), *NEARLY, "text", "", "\n", " ", "\u0663", *_EDGES]
    pieces += [
        f"<!-- testbot-review findings=2 posted=1 not_posted=1 {tail}" for tail in BASELINE_TAILS
    ]
    pairs = ["\n".join(pair) for pair in itertools.product(pieces, repeat=2)]
    return pairs + ["".join(rng.choices(pieces, k=rng.randint(3, 6))) for _ in range(3000)]


@functools.cache
def _ascii(pattern: re.Pattern[str]) -> re.Pattern[str]:
    """Return a released pattern with ASCII digit and space classes, and nothing else changed."""
    return re.compile(pattern.pattern, re.ASCII)


def test_the_parsers_agree_with_the_readers_own_patterns() -> None:
    """Over the corpus: the same markers, the same values, in the same order.

    The readers' patterns with ASCII classes: that is the one difference, and it is meant.
    """
    own = _ascii(_PINNED.OWN)
    for body in _corpus():
        found = markers.findings(body)
        assert [
            (m.prefix.removesuffix("-finding"), m.key, m.line is not None, m.start) for m in found
        ] == [
            (m.group(1), m.group(2), bool(m.group(3)), m.start())
            for m in _ascii(feedback.MARKER_RE).finditer(body)
        ], body
        assert [m.prefix for m in found] == _ascii(_PINNED.ANY_BOT_MARKER).findall(body), body
        mine = [(m.key, m.line or "") for m in found if m.prefix == PROVIDER.marker_prefix]
        assert mine == own.findall(body), body
        any_summary = _ascii(_PINNED.ANY_SUMMARY).search(body)
        assert markers.summary_name(body) == (any_summary.group(1) if any_summary else None), body
        counted = _ascii(metrics.SUMMARY_RE).search(body)
        named = markers.summary_name(body)
        assert (named.removesuffix("-review") if named else None) == (
            counted.group(1) if counted else None
        ), body
        last = _ascii(_PINNED.FULL_SUMMARY).search(body)
        assert markers.full_summary(body) == (
            markers.FullSummary(last.group(1), last.group(2) == "0", last.group(3))
            if last
            else None
        ), body
        usage = _ascii(metrics.USAGE_RE).search(body)
        if usage is None:
            assert markers.usage_of(body) is None, body
            continue
        counts = [int(n) for n in usage.groups()[:4]]
        failed, run = int(usage.group(5) or 0), usage.group(6) or ""
        assert markers.usage_of(body) == markers.UsageMark(
            counts[0], counts[1], counts[2], counts[3], failed, run
        ), body


def _strings(path: Path) -> list[tuple[int, str]]:
    """Return every string in a module's code with its line, docstrings left out."""
    tree = ast.parse(path.read_text())
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    return [
        (node.lineno, node.value if isinstance(node.value, str) else node.value.decode("latin-1"))
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str | bytes)
        and id(node) not in docs
    ]


#: Every other string in the source that opens an HTML comment, by file: the lessons
#: block's and the managed blocks' own markers, and the code that strips comments from
#: model text. Exact strings, each as many times as it is written, in sorted order: a
#: marker pattern added to one of these files is seen, a second use of a listed string too.
_OTHER_COMMENTS = {
    "lessons.py": ["<!--", "<!-- lessons:end -->", "<!-- lessons:start -->"],
    "agents_md.py": [
        "<!-- devloop:begin ",
        "<!-- devloop:end ",
        "^<!-- devloop:(begin|end) ([a-z][a-z0-9-]*) -->$",
    ],
    "review/markdown.py": ["<!--", "<!--.*?(?:-->|$)"],
}


def test_no_other_module_holds_an_html_comment_in_its_code() -> None:
    """One place writes and reads a marker: a second pattern is how the readers drifted apart.

    Any string or bytes in code that opens an HTML comment counts, whatever follows: a
    pattern can take its marker's name from a variable. An opening that is not written
    whole is not seen: built from parts (``"<!" + "--"``), by ``.replace``, or with its
    first character written as a regex escape in a raw string.
    """
    source = Path(markers.__file__).parents[1]
    found: dict[str, list[str]] = {}
    for path in sorted(source.rglob("*.py")):
        name = str(path.relative_to(source))
        for _, text in _strings(path):
            if "<!--" in text and name != "review/markers.py":
                found.setdefault(name, []).append(text)
    listed = {name: sorted(texts) for name, texts in found.items()}
    assert listed == _OTHER_COMMENTS, "read a marker through review/markers.py, or list the string"


def test_a_line_too_long_to_be_a_number_stops_no_reader_that_never_needed_it() -> None:
    """The feedback loop asks only whether a marker has a line; a review converts only its own."""
    long = "9" * 5000
    other = {
        "comments": [
            {
                "author": {"login": BOT_LOGIN},
                "body": (f"**P2 \u2014 Stale field**\n<!-- testbot-finding:{KEY} line={long} -->"),
            }
        ],
        "path": "a.py",
    }
    record = feedback.finding(other, {"testbot-finding": "Testbot"})
    assert record is not None and record["reviewer"] == "Testbot"
    comment = {
        "user": {"login": BOT_LOGIN},
        "body": f"<!-- testbot-finding:{KEY} line=3 -->\n<!-- zz-finding:{KEY} line={long} -->",
        "path": "a.py",
    }
    assert [mark.line for mark in threads.mark_for(PROVIDER, comment, {})] == [3]


def test_each_reader_tells_its_own_reviewer_s_marker_from_a_longer_or_later_one() -> None:
    """Where a reader compares names or picks among markers, held through the reader itself."""
    comment, api = _PINNED._comment, _PINNED._api
    zero = f"<!-- testbot-finding:{KEY} line=0 -->"  # line 0 is a line: the key is the marker's
    (mark,) = threads.mark_for(PROVIDER, comment(zero), _PINNED.REVIEWERS)
    assert (mark.line, mark.key, mark.legacy) == (0, KEY, "")
    record = feedback.finding(_PINNED._thread(zero), _PINNED.REVIEWERS)
    assert record is not None and record["fingerprint"] == _PINNED.TITLE_KEY
    two = comment(TEXTS["finding-other"], f"<!-- cr-finding:{KEY} line=3 -->")
    names = {**_PINNED.REVIEWERS, "cr-finding": "CR"}
    assert [m.reviewer for m in threads.mark_for(PROVIDER, two, names)] == ["Gemini"]

    def review(body: str) -> dict[str, object]:
        return {"id": 1, "user": _PINNED.API_BOT, "commit_id": "a" * 40, "body": body}

    longer = TEXTS["summary-4"].replace("testbot-review", "xtestbot-review")
    assert gh.History(_PINNED.SETTINGS, PROVIDER, api([review(longer)])).rounds() == 0
    mixed = gh.History(_PINNED.SETTINGS, PROVIDER, api([review(f"{TEXTS['summary-1']}\n{longer}")]))
    assert mixed.rounds() == 1 and mixed.previous() is None  # the full summary is another's
    named = metrics.Names({"code-review-finding": "CR"}, {})
    body = TEXTS["summary-1"].replace("testbot-review", "code-review-review")
    node = _PINNED._node([{"author": _PINNED.BOT, "body": body, "commit": {"oid": "a" * 40}}])
    read = metrics.pull_request_from(node, named)
    assert (read.rounds, read.unmeasured_summaries) == (1, {"CR": 1})


#: A digit and a space the writers never produce, which the regex classes take unless told not to.
_THREE, _NBSP = "\u0663", "\u00a0"


@pytest.mark.parametrize(
    "text",
    [
        f"<!-- testbot-finding:{KEY} line={_THREE} -->",
        *(_FULL.replace(f"{field}=", f"{field}={_THREE}", 1) for field in _COUNTS),
        f"{_FULL}{_NBSP}",
        f"{_FULL}\u2028",
        f"{_FULL}\x1c",
        *(f"{_USED.replace(f'{field}=', f'{field}={_THREE}', 1)} -->" for field in _USAGE_COUNTS),
        f"{_USED} failed={_THREE} -->",
        f"{_USED} failed=4 run={_THREE} -->",
    ],
)
def test_a_digit_or_a_space_the_writers_never_produce_is_not_read(text: str) -> None:
    """The writers produce ASCII digits only, so a marker with any other is none of theirs.

    A summary still names its round, but it is no whole summary: nothing builds on it.
    """
    assert markers.findings(text) == [] and markers.usage_of(text) is None
    assert markers.full_summary(text) is None


def test_the_readers_take_no_marker_with_a_digit_from_another_script() -> None:
    """Through the readers: no thread mark, no finding to label, no baseline, no tokens."""
    marker = f"<!-- testbot-finding:{KEY} line={_THREE} -->"
    assert threads.mark_for(PROVIDER, _PINNED._comment(marker), _PINNED.REVIEWERS) == []
    assert feedback.finding(_PINNED._thread(marker), _PINNED.REVIEWERS) is None
    body = _FULL.replace("findings=2", f"findings={_THREE}")
    review = {"id": 1, "user": _PINNED.API_BOT, "commit_id": "a" * 40, "body": body}
    history = gh.History(_PINNED.SETTINGS, PROVIDER, _PINNED._api([review]))
    assert history.rounds() == 1 and history.previous() is None
    usage = f"{TEXTS['summary-1']}\n{_USED.replace('input=10', f'input={_THREE}')} -->"
    node = _PINNED._node([{"author": _PINNED.BOT, "body": usage, "commit": {"oid": "a" * 40}}])
    read = metrics.pull_request_from(node, _PINNED.NAMES)
    assert (read.tokens, read.unmeasured_summaries) == ({}, {"Testbot": 1})


def test_the_released_names_are_still_importable_for_one_release() -> None:
    """``MARKER_RE``, ``SUMMARY_RE`` and ``USAGE_RE`` keep the groups they were released with."""
    both = f"{TEXTS['finding']}\n{TEXTS['summary-4']}\n{TEXTS['usage-3']}"
    assert feedback.MARKER_RE.findall(both) == [("testbot", KEY, " line=3")]
    assert metrics.SUMMARY_RE.findall(both) == ["testbot"]
    assert metrics.USAGE_RE.findall(both) == [("2", "10", "5", "1", "4", "77")]
