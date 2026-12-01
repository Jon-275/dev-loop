"""The hidden markers in review comments: their writers and their parsers, in one place.

A review leaves four kinds of HTML comment in what it posts, for later runs to read:

- a **finding** marker on each thread, ``<!-- <name>-finding:<key> line=<n> -->``: the
  thread's key and the line the finding was reported at;
- a **summary** marker as the last line of the review's top comment, ``<!-- <name>-review
  findings=… posted=… not_posted=… unreviewed=… base=<sha> [since=<sha>] -->``: one
  review round, and what the next review may build on;
- a **usage** marker above it, when the review made a request, ``<!-- model-usage:
  requests=… input=… output=… unreported=… failed=… [run=…] -->``: the tokens it used;
- a **batch** marker starting each post of a review (one with more than 50 threads is
  several posts), ``<!-- <name>-batch <id>.<part> -->``: so a retried post is not made
  twice.

There is a writer for each, and a parser for each one that is parsed: a finding's, a
summary's (two: any form, and the whole form) and a usage's. A batch marker is only
compared whole, by the retry that wrote it. No other module of the review holds the text
of an HTML comment in its code, but the one that strips comments from model text
(``markdown.py``), and a test holds that.

This module is a leaf: text and numbers in; text, or frozen values in a list, out. It knows nothing
of accounts. devloop strips HTML comments from model text before posting it, so model
text cannot plant a marker in a comment devloop posts; whether a comment is devloop's is
the caller's check of the account, beside the parse. A parser must be given the text as
it was posted: with zero-width spaces taken out first, ``<`` + one of them + ``!--`` in
model text would become a marker.

Comments on pull requests also carry forms no writer here produces: older ones (a
finding with no ``line``, which reads as ``None``; a summary with fewer fields, which has
a name and is no whole summary; a usage marker without ``failed`` or ``run``, read as 0
and ""). The patterns are ASCII: a digit other than 0 to 9, or after a
whole summary a space other than the six ASCII ones (space, tab, line feed, carriage
return, form feed, vertical tab), which the readers' own patterns took, is not read.

A new count cannot simply be added to the usage marker: released readers take the
marker as a whole and would stop reading it. It goes in a marker of its own, or readers
first learn to pass over what they do not know.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: A reviewer's name, as configuration allows it.
_NAME = r"[a-z][a-z0-9-]*"
#: Every parser's pattern is ASCII: ``\d`` is 0 to 9 and ``\s`` the six ASCII spaces. The
#: writers produce nothing else, so a digit from another script is no marker of theirs.
_FINDING = re.compile(rf"<!-- ({_NAME}-finding):([0-9a-f]{{16}})(?: line=(\d+))? -->", re.ASCII)
_SUMMARY = re.compile(rf"<!-- ({_NAME}-review) findings=", re.ASCII)
#: The whole summary, as the last thing in the comment: only that names a base to build on.
_FULL_SUMMARY = re.compile(
    rf"<!-- ({_NAME}-review) findings=\d+ posted=\d+ not_posted=\d+ unreviewed=(\d+) "
    r"base=([0-9a-f]{40})(?: since=[0-9a-f]{40})? -->\s*\Z",
    re.ASCII,
)
_USAGE_TEXT = (
    r"<!-- model-usage: requests=(\d+) input=(\d+) output=(\d+) unreported=(\d+)"
    r"(?: failed=(\d+))?(?: run=(\d+))? -->"
)
_USAGE = re.compile(_USAGE_TEXT, re.ASCII)
#: The patterns earlier releases exported as ``feedback.MARKER_RE``, ``metrics.SUMMARY_RE``
#: and ``metrics.USAGE_RE``, with the groups they had. devloop no longer reads with them:
#: they stay importable under those names for one release and are then removed. This
#: module's ASCII rule does not reach them: they still take a digit from any script.
MARKER_RE = re.compile(rf"<!-- ({_NAME})-finding:([0-9a-f]{{16}})( line=\d+)? -->")
SUMMARY_RE = re.compile(rf"<!-- ({_NAME})-review findings=")
USAGE_RE = re.compile(_USAGE_TEXT)


def finding(prefix: str, key: str, line: int) -> str:
    """Return the marker that tags a thread: ``prefix`` is ``<name>-finding``."""
    return f"<!-- {prefix}:{key} line={line} -->"


def summary(
    name: str,
    *,
    findings: int,
    posted: int,
    not_posted: int,
    unreviewed: int,
    base: str,
    since: str | None = None,
) -> str:
    """Return the marker that ends a review's summary: ``name`` is ``<name>-review``.

    ``since`` is the commit an incremental review started from; a full review has none.
    """
    return (
        f"<!-- {name} findings={findings} posted={posted} not_posted={not_posted} "
        f"unreviewed={unreviewed} base={base}"
        + (f" since={since}" if since is not None else "")
        + " -->"
    )


def usage(
    requests: int, input_tokens: int, output_tokens: int, unreported: int, failed: int, run: str
) -> str:
    """Return the marker that records a review's token counts.

    ``run`` is the Actions run id; it is left out unless it is all ASCII digits.
    """
    return (
        f"<!-- model-usage: requests={requests} input={input_tokens} "
        f"output={output_tokens} unreported={unreported} failed={failed}"
        + (f" run={run}" if run.isascii() and run.isdigit() else "")
        + " -->"
    )


def batch(summary_name: str, nonce: str, part: int) -> str:
    """Return the marker that starts one batch of one post.

    It does not start as a summary marker does (``<!-- <name>-review ``): released
    metrics read every review that holds that text as a summary.
    """
    return f"<!-- {summary_name.removesuffix('-review')}-batch {nonce}.{part} -->"


@dataclass(frozen=True)
class FindingMark:
    """One finding marker: whose it is, the key it carries, and the line it names, if any."""

    #: The reviewer's marker prefix, ``<name>-finding``.
    prefix: str
    key: str
    #: The line the finding was reported at, as its digits are written; ``None`` for a thread
    #: from before lines were kept. Left as text: a reader that only asks whether there is
    #: one never converts it, and a number too long to convert is the converting caller's.
    line: str | None
    #: Where the marker starts in the text: what is above it in a comment is its heading.
    start: int


def findings(text: str) -> list[FindingMark]:
    """Return every finding marker in ``text``, any reviewer's, in the order written.

    In a comment devloop posted, the first is the one under the heading; a caller that
    wants one reviewer's filters by ``prefix``.
    """
    return [
        FindingMark(found.group(1), found.group(2), found.group(3), found.start())
        for found in _FINDING.finditer(text)
    ]


def summary_name(text: str) -> str | None:
    """Return the name of the first summary in ``text`` (``<name>-review``), or None.

    Any summary form counts, old or new, anywhere in the text: this is what makes a
    comment one review round. A batch marker is not a summary.
    """
    found = _SUMMARY.search(text)
    return found.group(1) if found else None


@dataclass(frozen=True)
class FullSummary:
    """A summary in its whole form at the end of a comment: what a next review builds on."""

    #: The reviewer's summary marker name, ``<name>-review``.
    name: str
    #: Whether the review covered every changed file (``unreviewed=0``).
    complete: bool
    #: The base branch commit the review was made against.
    base: str


def full_summary(text: str) -> FullSummary | None:
    """Return the whole summary that ends ``text``, or None.

    Stricter than :func:`summary_name` on purpose: every count, a base of forty lower-case
    hex digits, ``since`` likewise where there is one, and nothing after it but blank
    space. An older or cut-off summary is still a round, but no review builds on it.
    """
    found = _FULL_SUMMARY.search(text)
    return FullSummary(found.group(1), found.group(2) == "0", found.group(3)) if found else None


@dataclass(frozen=True)
class UsageMark:
    """One usage marker's counts."""

    requests: int
    input_tokens: int
    output_tokens: int
    unreported: int
    #: Attempts that failed; 0 where an older marker does not say.
    failed: int
    #: The Actions run id; "" where the marker names none.
    run: str


def usage_of(text: str) -> UsageMark | None:
    """Return the first usage marker in ``text``, or None."""
    found = _USAGE.search(text)
    if found is None:
        return None
    requests, tokens_in, tokens_out, unreported = (int(n) for n in found.groups()[:4])
    return UsageMark(
        requests, tokens_in, tokens_out, unreported, int(found.group(5) or 0), found.group(6) or ""
    )
