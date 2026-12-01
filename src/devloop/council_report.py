"""The council's report and its verdict: the ``Council review`` status's single source.

A council review (the ``council-review`` skill) ends in a report, ``review-pr<N>.md``,
whose frontmatter records what was judged::

    ---
    pr: 12
    head: "<the 40-character commit the council reviewed>"
    tier: 1
    reviewers: ["core", "security"]
    verdict: "safe"
    findings: {"P0": 0, "P1": 0, "P2": 2, "P3": 1}
    base: "<the merge base the council read: the commit devloop council plan prints>"
    ---

``base`` is optional: a report that names it is held to it wherever the change's merge
base is known (not with ``--paths``, which compares nothing), so a review read against
one base is not a verdict for the change against another. A verdict from a report that
names none says so: its counts start "base not named".

:func:`judge` turns a report into a verdict for a pull request's current head. Only a
report on that head, at the change's tier or a riskier one, from every reviewer the
change summons, saying safe with no P0 or P1, is a success. Anything not judged (no
report, another commit, a lower tier, a missing reviewer) is pending, never a pass
(decision 0003). A tier outside ``council.require_status`` needs no council: success.

A status posted for a pull request ends with what was judged (:func:`bind`), and
:func:`bound` reads it back: the one pair that writes and reads that binding.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TypeGuard

from devloop.council import Plan

KEYS = ("pr", "head", "tier", "reviewers", "verdict", "findings")
#: What a verdict from a report that names no base says first, where one was known.
UNNAMED = "base not named, "
#: Keys a report may leave out.
OPTIONAL = ("base",)
SEVERITIES = ("P0", "P1", "P2", "P3")
VERDICTS = ("safe", "not safe")
_SHA = re.compile(r"^[0-9a-f]{40}$")
#: How a success that needed no council ends: CI's own pass, never a council's verdict.
NOT_REQUIRED = "council review not required"
#: GitHub keeps at most this many characters of a status description.
DESCRIPTION_LIMIT = 140
#: How a council's verdict starts, for each state it has. No other status starts so.
VERDICT_STARTS = {"success": "safe: ", "failure": "not safe: "}
#: A whole description: one line of text, then the binding. ASCII digits only, nothing
#: after it.
_BOUND = re.compile(
    r"(?P<text>.+) \[#(?P<pr>[1-9][0-9]*) base (?P<base>[0-9a-f]{40}) tier (?P<tier>[123])\]"
)


class ReportError(ValueError):
    """Raised when a council report cannot be read or breaks the report format."""


@dataclass(frozen=True)
class Report:
    """What a council report says it judged, and its verdict."""

    pr: int
    head: str
    tier: int
    reviewers: tuple[str, ...]
    verdict: str
    findings: dict[str, int]
    #: The merge base of the head the council read the change against, when the report says.
    base: str | None = None


@dataclass(frozen=True)
class Verdict:
    """The Council review status for one head: success, failure or pending, and why."""

    state: str
    description: str


@dataclass(frozen=True)
class Binding:
    """What a status says it judged, beside the commit it sits on.

    The pull request's number, the merge base of its head with its base (the files are
    those between the two) and the tier the change was given.
    """

    pr: int
    base: str
    tier: int


def bind(verdict: Verdict, judged: Binding) -> Verdict:
    """Return ``verdict`` with ``judged`` at the end of its description.

    The text is cut to make room; the binding never is.

    Raises:
        ReportError: the result would not read back (:func:`bound`) as this text and
            binding within the limit: an empty or many-line text, a tier outside 1 to 3,
            a merge base that is not 40 hex characters, a number with no room left.

    """
    tail = f" [#{judged.pr} base {judged.base} tier {judged.tier}]"
    room = DESCRIPTION_LIMIT - len(tail)
    text = verdict.description
    if len(text) > room:
        text = text[: room - 1] + "…"
    said = Verdict(verdict.state, text + tail)
    if len(said.description) > DESCRIPTION_LIMIT or bound(said.description) != (text, judged):
        raise ReportError("what was judged cannot be written in a status description")
    return said


def bound(description: str) -> tuple[str, Binding] | None:
    """Return a description's text and what it says was judged, or None.

    None unless the whole description is a text followed by one binding as
    :func:`bind` writes it: a status with none, or with anything after it, says
    nothing about what it judged.
    """
    found = _BOUND.fullmatch(description)
    if found is None:
        return None
    return found["text"], Binding(int(found["pr"]), found["base"], int(found["tier"]))


def _fields(text: str) -> dict[str, object]:
    """Return the report's frontmatter, each value parsed as JSON."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ReportError("a council report must start with --- frontmatter")
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        raise ReportError("the report's frontmatter is never closed with ---") from None
    fields: dict[str, object] = {}
    for line in lines[1:end]:
        if not line.strip():
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if key not in (*KEYS, *OPTIONAL):
            raise ReportError(f"{key} is not a report key ({', '.join((*KEYS, *OPTIONAL))})")
        if key in fields:
            raise ReportError(f"{key} appears twice in the report")
        try:
            fields[key] = json.loads(value.strip())
        except ValueError:
            raise ReportError(f"{key}: {value.strip()} is not valid JSON") from None
    for key in KEYS:
        if key not in fields:
            raise ReportError(f"{key} is missing from the report")
    return fields


def _count(value: object) -> TypeGuard[int]:
    """Return whether ``value`` is a whole, non-negative count."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def parse_report(text: str) -> Report:
    """Parse and validate the council report in ``text``."""
    fields = _fields(text)
    pr, head, tier = fields["pr"], fields["head"], fields["tier"]
    reviewers, verdict, findings = fields["reviewers"], fields["verdict"], fields["findings"]
    if not _count(pr) or pr == 0:
        raise ReportError("pr must be the pull request's number")
    if not isinstance(head, str) or not _SHA.fullmatch(head):
        raise ReportError("head must be the full 40-character commit the council reviewed")
    if not _count(tier) or tier not in (1, 2, 3):
        raise ReportError("tier must be 1, 2 or 3")
    if not isinstance(reviewers, list) or not all(isinstance(r, str) and r for r in reviewers):
        raise ReportError("reviewers must be a list of reviewer names")
    if not isinstance(verdict, str) or verdict not in VERDICTS:
        raise ReportError(f"verdict must be one of {', '.join(VERDICTS)}")
    if not isinstance(findings, dict) or set(findings) != set(SEVERITIES):
        raise ReportError(f"findings must give a count for each of {', '.join(SEVERITIES)}")
    if not all(_count(n) for n in findings.values()):
        raise ReportError("findings must be whole, non-negative counts")
    base = fields.get("base")
    if "base" in fields and (not isinstance(base, str) or not _SHA.fullmatch(base)):
        raise ReportError("base must be the full 40-character merge base the council read")
    counts = {severity: int(findings[severity]) for severity in SEVERITIES}
    return Report(
        pr, head, tier, tuple(reviewers), verdict, counts, base if isinstance(base, str) else None
    )


def judge(
    report: Report | None,
    head: str,
    plan: Plan,
    required: Sequence[int],
    pr: int | None = None,
    base: str | None = None,
) -> Verdict:
    """Return the Council review verdict for ``head``, whose change ``plan`` describes.

    ``pr``, when known, is the pull request being judged: a report for another one is
    pending, since one pull request's review never stands for another's. ``base``, when
    known, is the merge base of ``head`` as it is now: a report that names another one
    read other files, and is pending. The text is
    whole: :func:`bind` cuts it to fit a status.
    """
    if plan.tier not in required:
        return Verdict("success", f"tier {plan.tier}: {NOT_REQUIRED}")
    if report is None:
        return Verdict("pending", f"no council report for {head[:7]} (tier {plan.tier})")
    if pr is not None and report.pr != pr:
        return Verdict("pending", f"the report is for #{report.pr}, not #{pr}")
    if report.head != head:
        return Verdict(
            "pending",
            f"the report judged {report.head[:7]}, not the head {head[:7]}: run a delta check",
        )
    if base is not None and report.base is not None and report.base != base:
        return Verdict(
            "pending",
            f"the report judged against base {report.base[:7]}, not {base[:7]}: run a delta check",
        )
    if report.tier > plan.tier:
        return Verdict(
            "pending", f"reviewed as tier {report.tier}, but the change is tier {plan.tier}"
        )
    missing = sorted(set(plan.reviewers) - set(report.reviewers))
    if missing:
        return Verdict("pending", f"not reviewed by: {', '.join(missing)}")
    counts = ", ".join(f"{s} {report.findings[s]}" for s in SEVERITIES)
    if base is not None and report.base is None:  # first, so it is never cut off
        counts = UNNAMED + counts
    if report.verdict != "safe" or report.findings["P0"] or report.findings["P1"]:
        return Verdict("failure", f"{VERDICT_STARTS['failure']}{counts}")
    return Verdict("success", f"{VERDICT_STARTS['success']}{counts}")
