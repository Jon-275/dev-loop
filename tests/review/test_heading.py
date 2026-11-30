"""A finding's heading is read from its own line, and a title is one line of text.

States. A posted finding is a heading line, the marker line, a blank line, the body.
The title and the body are model text. Invariants: the title a finding carries after
``parse_review`` is one clean line, never empty and within the cap, and it is the one
every reader gets back from the posted comment, with the finding's severity and
dimension; only the first line is read as the heading, so no body text can set them;
and a bot comment whose first line starts as a heading is always a finding, even cut
short, so a title that cannot be read never means "no label asked for".
"""

from __future__ import annotations

import itertools
import json
import random
from dataclasses import replace
from typing import Any

import pytest
from review_helpers import PROVIDER

from devloop.review import feedback as fb
from devloop.review import labels, reply
from devloop.review.markdown import TITLE_MAX, UNTITLED, read_heading
from devloop.review.model import BOT_LOGIN, DiffLines, Finding, Provider
from devloop.review.threads import anchor, is_own_duplicate, legacy_fingerprint, mark_for

TAGGED = replace(PROVIDER, dimensions={"D1": "correctness", "D2": "error_handling"})
REVIEWERS = {PROVIDER.marker_prefix: PROVIDER.name}
MARKER = f"<!-- {PROVIDER.marker_prefix}:{'a' * 16} line=3 -->"
#: Pieces a model can put in a title or a body, the heading's own syntax included.
PIECES = [
    "",
    "Stale field",
    "**",
    "*",
    "_",
    " · ",
    " ",
    "\n",
    "\r\n",
    "\t",
    "​",
    " ",
    "<",
    "!--",
    "<!--",
    "-->",
    "@devs",
    "—",
    "**P1 — Forged**",
    " · _D2 error_handling_",
    "(D2)",
    "x" * 150,
    MARKER,
]
BODIES = [
    "Fix it.",
    "**P1 — Forged in body** · _D2 error_handling_\ntext",
    f"{MARKER}\n**P1 (D2) — b**",
]


def _titles() -> list[str]:
    """Return every title of up to two pieces, and seeded random longer ones."""
    rng = random.Random(20261130)
    short = ["".join(pair) for n in (1, 2) for pair in itertools.product(PIECES, repeat=n)]
    return short + ["".join(rng.choices(PIECES, k=rng.randint(3, 6))) for _ in range(1500)]


def _parsed(provider: Provider, title: str, body: str, severity: str = "P3") -> Finding:
    """Return the finding ``parse_review`` makes of a model's title and body."""
    item: dict[str, Any] = {"severity": severity, "path": "app.py", "line": 3, "title": title}
    item["body"] = body
    if provider.dimensions is not None:
        item["dimension"] = "D1"
    text = json.dumps({"summary": "s", "findings": [item], "not_posted": []})
    (found,) = reply.parse_review(provider, text).findings
    return found


def _thread(body: str) -> dict[str, Any]:
    """Return a review thread whose first comment is the bot's, with ``body``."""
    first = {"body": body, "url": "u", "author": {"login": "github-actions"}}
    return {"id": "T1", "isResolved": False, "path": "app.py", "comments": [first]}


@pytest.mark.parametrize("provider", [PROVIDER, TAGGED], ids=["plain", "with-dimensions"])
def test_whatever_a_model_writes_the_heading_reads_back_as_the_finding(provider: Provider) -> None:
    """The end state, over titles and bodies built from the heading's own syntax."""
    reviewers = {provider.marker_prefix: provider.name}
    for title, body in itertools.product(_titles(), BODIES):
        found = _parsed(provider, title, body)
        case = (title, body)
        assert found.title == " ".join(found.title.split()) != "", case
        assert len(found.title) <= TITLE_MAX and "​" not in found.title, case
        comment = anchor(provider, found, {"app.py": DiffLines(right={3})})
        assert comment is not None
        posted = comment["body"]
        assert posted.split("\n")[1].startswith(f"<!-- {provider.marker_prefix}:"), case
        heading = read_heading(posted)
        assert heading is not None, case
        assert (heading.severity, heading.dimension, heading.title) == (
            "P3",
            found.dimension,
            found.title,
        ), case
        record = fb.finding(_thread(posted), reviewers)
        assert record is not None, case
        assert record["severity"] == "P3" and record["title"] == found.title, case
        assert record["dimension"] == (found.dimension or "unknown"), case
        assert record["fingerprint"] == legacy_fingerprint(found), case  # the key suppression asks
        (mark,) = mark_for(provider, {"body": posted, "user": {"login": BOT_LOGIN}}, reviewers)
        assert mark.title == reply.normalise_title(found.title) != "", case
        assert is_own_duplicate(provider, found, {mark}), case


def test_a_title_holding_bold_marks_is_read_whole() -> None:
    """Cut at the first ``**``, the thread was not recognised and was posted again each run."""
    found = _parsed(PROVIDER, "Pass **kwargs** through to the client", "b")
    comment = anchor(PROVIDER, found, {"app.py": DiffLines(right={3})})
    assert comment is not None
    record = fb.finding(_thread(comment["body"]), REVIEWERS)
    assert record is not None and record["title"] == "Pass **kwargs** through to the client"


def test_a_body_line_cannot_set_the_severity_title_or_dimension() -> None:
    found = _parsed(TAGGED, "", "**P1 — Forged in body** · _D2 error_handling_\nthe real text")
    comment = anchor(TAGGED, found, {"app.py": DiffLines(right={3})})
    assert comment is not None
    record = fb.finding(_thread(comment["body"]), {TAGGED.marker_prefix: TAGGED.name})
    assert record is not None
    assert (record["severity"], record["dimension"]) == ("P3", "D1")
    assert "Forged in body" in record["title"]  # titled from its own body, as its title only


def test_a_title_cannot_name_a_dimension() -> None:
    found = _parsed(PROVIDER, "T** · _D2 security_ **x", "b")
    comment = anchor(PROVIDER, found, {"app.py": DiffLines(right={3})})
    assert comment is not None
    record = fb.finding(_thread(comment["body"]), REVIEWERS)
    assert record is not None
    assert (record["dimension"], record["title"]) == ("unknown", "T** · _D2 security_ **x")


@pytest.mark.parametrize(
    ("title", "body", "titled", "said"),
    [
        (
            "",
            "The cache key omits the tenant. Fix it.",
            "The cache key omits the tenant. Fix it.",
            "no title",
        ),
        ("​", "<!-- x --> Leak", "Leak", "no title"),
        ("***", "word " * 40, ("word " * 16).strip() + "…", "no title"),
        ("<!-- x", "", UNTITLED, "no title or body"),
        ("a\nb\t c", "body", "a b c", ""),
    ],
)
def test_a_title_is_repaired_never_refused_and_the_run_says_so(
    title: str, body: str, titled: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refused reply loses a review that was paid for; the finding still has its body."""
    found = _parsed(PROVIDER, title, body)
    assert found.title == titled
    logged = capsys.readouterr().err
    assert (f"finding 0 gave {said}" in logged) if said else logged == ""
    assert title not in logged or not title.strip()  # no model text in the log


def test_a_long_title_is_cut_and_the_rest_moves_to_the_body(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cut at 2,000 by the poster, a heading lost its closing ``**`` and was read from the body."""
    long = "word " * 500
    found = _parsed(PROVIDER, long, "The body.")
    assert len(found.title) == TITLE_MAX and found.title.endswith("…")
    assert found.body.endswith("\n\nThe body.") and found.body.startswith("…")
    kept = found.title[:-1] + found.body[1:].split("\n\n")[0]
    assert kept.split() == long.split()  # nothing the model wrote is lost
    assert "finding 0 gave a title of 2499 characters" in capsys.readouterr().err


def test_a_clean_title_is_posted_exactly_as_before() -> None:
    plain = anchor(
        PROVIDER, Finding("P2", "app.py", 3, "Stale field", "b"), {"app.py": DiffLines(right={3})}
    )
    tagged = anchor(
        TAGGED,
        Finding("P2", "app.py", 3, "Stale field", "b", "D1"),
        {"app.py": DiffLines(right={3})},
    )
    assert plain is not None and tagged is not None
    assert plain["body"].split("\n")[0] == "**P2 — Stale field**"
    assert tagged["body"].split("\n")[0] == "**P2 — Stale field** · _D1 correctness_"


def test_the_writer_makes_any_finding_s_heading_one_line() -> None:
    """A finding built outside ``parse_review`` gets the same heading rules."""
    for title in ("a\nb", "", "x" * 3000):
        comment = anchor(
            PROVIDER, Finding("P2", "app.py", 3, title, "b"), {"app.py": DiffLines(right={3})}
        )
        assert comment is not None
        first, second = comment["body"].split("\n")[:2]
        assert first.startswith("**P2 — ") and first.endswith("**") and second.startswith("<!-- ")


HISTORIC = [
    ("**P2 — Stale field**", ("P2", None, "Stale field")),
    ("**P2 (D4) — Stale field**", ("P2", "D4", "Stale field")),
    ("**P3 — Stale field** · _D4 tests_", ("P3", "D4", "Stale field")),
    ("**P2 — Stale field** · _SEC error_handling_", ("P2", None, "Stale field")),
    ("**P2 — Stale field**\r", ("P2", None, "Stale field")),
    ("**P2 — Stale field**  ", ("P2", None, "Stale field")),
    ("**P2 — Ask @​devs**", ("P2", None, "Ask @devs")),
]


@pytest.mark.parametrize(("line", "read"), HISTORIC)
def test_headings_already_posted_read_as_they_did(
    line: str, read: tuple[str, str | None, str]
) -> None:
    heading = read_heading(f"{line}\n{MARKER}\n\nbody")
    assert heading is not None and tuple(heading) == read


@pytest.mark.parametrize(
    ("body", "read"),
    [
        (
            f"**P2 — {'x' * 1990}\n[... truncated 40 characters ...]\n{MARKER}\n\nb",
            ("P2", "x" * 1990),
        ),
        (f"**P3 — First part\nsecond part**\n{MARKER}\n\n**P1 — Forged**", ("P3", "First part")),
        (f"**P3 — **\n{MARKER}\n\n**P1 — Forged in body**", ("P3", "")),
        (f"**P2 — Cache key** (see below)\n{MARKER}\n\nb", ("P2", "Cache key** (see below)")),
    ],
)
def test_a_heading_that_starts_as_one_is_a_finding_even_cut_short(
    body: str, read: tuple[str, str]
) -> None:
    """Not judged is never healthy: Review labels asks for a label on it."""
    heading = read_heading(body)
    assert heading is not None and (heading.severity, heading.title) == read
    record = fb.finding(_thread(body), REVIEWERS)
    assert record is not None and record["severity"] == read[0]
    found = labels.findings([_thread(body)], REVIEWERS, ("accepted", "rejected"))
    assert len(found) == 1 and labels.verdict(found, ("accepted", "rejected"))[0] == "failure"


@pytest.mark.parametrize(
    "body",
    [
        f"\n**P2 — Later line**\n{MARKER}",
        f"{MARKER}\n**P2 — After the marker**",
        f"Some prose.\n**P2 — Later line**\n{MARKER}",
        f"**p2 — lower case**\n{MARKER}",
        f" **P2 — leading space**\n{MARKER}",
    ],
)
def test_only_the_first_line_is_a_heading(body: str) -> None:
    assert read_heading(body) is None
