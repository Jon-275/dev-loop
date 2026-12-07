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

``base`` is required (decision 0034): a report is held to it, so a review read against
one base is not a verdict for the change against another. A report that names none is
refused by ``--post`` (:func:`require_base`) and is pending wherever it is judged; it
still parses, so an old report gets that reason, not a parse error. With ``--paths``,
which compares nothing, no report is held to its base, so none is a verdict: pending.

:func:`judge` turns a report into a verdict for a pull request's current head. Only a
report on that head, at the change's tier or a riskier one, from every reviewer the
change summons, saying safe with no P0 or P1, is a success. Anything not judged (no
report, another commit, a lower tier, a missing reviewer) is pending, never a pass
(decision 0003). A tier outside ``council.require_status`` needs no council: success.

Proof blocks. The council's rule is that every P0 and P1 finding comes with a command
that was run. Where proof is required (:data:`PROOF_DEFAULT`, or ``--require-proof``),
the report's body is read for blocks of this form, one per finding::

    ```proof P1 open F1
    $ <the command that was run>
    <its output>
    ```

``open`` is a finding that stands on the judged head, so the frontmatter counts it;
``fixed`` is one an earlier round found and a later commit fixed, with the command and
output that showed it when it was found. :func:`parse_report` refuses a report whose
blocks and counts disagree. It checks that the proof is there, well formed and counted.
It runs nothing, so it cannot tell whether the output is real or shows the finding.
No text from inside a block leaves this module: only ids, counts and line numbers.

A status posted for a pull request ends with what was judged (:func:`bind`), and
:func:`bound` reads it back: the one pair that writes and reads that binding.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, TypeGuard

from devloop.council import Plan

KEYS = ("pr", "head", "tier", "reviewers", "verdict", "findings")
#: What a verdict from a report that named no base said first, as devloop 0.15 and
#: earlier posted it. Never written now; read only to judge such a status again.
UNNAMED = "base not named, "
#: Keys a report may leave out when it is read: an old report without ``base`` loads,
#: and is then refused or pending with the reason (decision 0034).
OPTIONAL = ("base",)
#: Why a report that names no base is no verdict, and how to get one.
NO_BASE = (
    "the report names no `base`, so it cannot be posted. `base` is the merge base the "
    "council read: the `Merge base:` line `devloop council plan` printed when the review "
    "was planned. Copy it from that output or your review notes. If neither shows it, do "
    "not take it from a plan run now (the base may have changed since the review): plan "
    "again, review the files your review did not read, and write a new report "
    "(council-review skill, Report)"
)
#: Why a report judged with ``--paths`` is no verdict.
PATHS_NO_BASE = (
    "--paths names no merge base, so the report's base {base} was not checked: "
    "run without --paths to judge it"
)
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


#: Whether a report's proof blocks are read and held to its counts.
PROOF_MODES = ("required", "off")
#: The mode when the caller names none. The owner's choice: "off" reads no body, as
#: every release before proof blocks did; "required" refuses a report that counts a P0
#: or P1 with no proof block.
PROOF_DEFAULT = "off"
#: The states a finding with a proof block has: it stands, or an earlier round's was fixed.
STATES = ("open", "fixed")
#: The form, as a refusal shows it.
PROOF_FORM = "```proof P1 open F1\n$ <the command that was run>\n<its output>\n```"
#: A finding's id: letters, digits, dot, hyphen and underscore, so it is safe to print.
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
#: A line that opens a proof block: spaces, three or more backticks, ``proof``, the words.
_OPENER = re.compile(r" *(?P<fence>`{3,})proof(?P<words>(?: +[^ `]+)*) *")
#: A proof fence anywhere on a line, after a list marker or a quote mark too: three
#: backticks or tildes, then ``proof`` in any case. Looked for in ASCII only.
_PROOFLIKE = re.compile(r"[`~]{3,}\s*proof(?![A-Za-z0-9_-])", re.IGNORECASE)
#: A line of backticks only: it closes a block opened with no more of them.
_CLOSER = re.compile(r" *(`{3,}) *")
#: A command line in a proof block.
_COMMAND = re.compile(r"\$ +\S.*")
#: Line breaks Python splits on and Markdown does not, and a carriage return alone: a
#: report with one would read differently to devloop and to a person.
_ODD_BREAK = re.compile("[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]|\r(?!\n)")


class ReportError(ValueError):
    """Raised when a council report cannot be read or breaks the report format."""


@dataclass(frozen=True)
class Proof:
    """One proof block: which finding it is for, never what it holds."""

    id: str
    severity: str
    #: True for a finding that stands on the judged head, False for a fixed one.
    open: bool
    #: The line of the report the block opens on.
    line: int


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
    #: The proof blocks in the body, in order; None when they were not read (mode "off").
    proofs: tuple[Proof, ...] | None = None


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


class _Repeated(Exception):
    """A JSON object in the frontmatter names a key twice."""


def _once(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Return ``pairs`` as a dict, refusing a key named twice (the last would win)."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise _Repeated
    return found


def _fields(lines: Sequence[str], unique: bool = False) -> tuple[dict[str, object], int]:
    """Return the report's frontmatter, each value parsed as JSON, and its closing line.

    With ``unique`` an object that names a key twice is refused: a reader sees the first
    count and JSON keeps the last.
    """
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
            fields[key] = json.loads(value.strip(), object_pairs_hook=_once if unique else None)
        except _Repeated:
            raise ReportError(f"{key} names a key twice") from None
        except ValueError:
            raise ReportError(f"{key}: {value.strip()} is not valid JSON") from None
    for key in KEYS:
        if key not in fields:
            raise ReportError(f"{key} is missing from the report")
    return fields, end


def _block(lines: Sequence[str], at: int, number: int) -> tuple[int | None, list[str]]:
    """Return where the block opened on ``lines[at]`` closes, and what is wrong inside it.

    ``number`` is the opening line as the report numbers it. The close is None when
    the block is never closed.
    """
    opener = _OPENER.fullmatch(lines[at])
    fence = len(opener["fence"]) if opener else 3
    problems: list[str] = []
    body: list[str] = []
    for j in range(at + 1, len(lines)):
        closer = _CLOSER.fullmatch(lines[j])
        if closer and len(closer[1]) >= fence:
            if not body or not _COMMAND.fullmatch(body[0]):
                problems.append(
                    f"line {number}: the block must start with the command, on a line "
                    "that starts with $ and a space"
                )
            if all(text.startswith("$ ") for text in body):
                problems.append(
                    f"line {number}: the block has no output after its command (for a "
                    "command that prints nothing, add ; echo exit=$? and run it again)"
                )
            return j, problems
        if _PROOFLIKE.search(lines[j]):
            problems.append(
                f"line {number + j - at}: a proof block opens inside the one opened on "
                f"line {number}: close that one first"
            )
        if lines[j].strip():
            body.append(lines[j].strip())
    return None, [f"line {number}: the proof block is never closed"]


def _proofs(lines: Sequence[str], start: int) -> tuple[list[Proof], list[str]]:
    """Return the proof blocks in ``lines`` from index ``start`` on, and every problem.

    Every line that holds a proof fence is a block or a problem, never skipped: the
    fence must open its line, so one after a list marker, a bullet or a quote mark is a
    problem. It counts wherever it is, inside another fenced block too. A problem names a line
    number and an id at most: nothing else of the report's text.
    """
    proofs: list[Proof] = []
    problems: list[str] = []
    at = start
    while at < len(lines):
        number = at + 1
        if not _PROOFLIKE.search(lines[at]):
            at += 1
            continue
        opener = _OPENER.fullmatch(lines[at])
        words = [word for word in opener["words"].split(" ") if word] if opener else []
        if (
            len(words) != 3
            or words[0] not in SEVERITIES
            or words[1] not in STATES
            or not _ID.fullmatch(words[2])
        ):
            problems.append(
                f"line {number}: a proof block opens on a line of its own (after spaces "
                "only, never a list marker or a quote mark) with ```proof, a severity "
                f"({', '.join(SEVERITIES)}), open or fixed, and an id of letters, digits, "
                "dots, hyphens or underscores (32 at most), with spaces between and no tab"
            )
        elif any(words[2] == proof.id for proof in proofs):
            problems.append(f"line {number}: the id {words[2]} is used twice")
        else:
            proofs.append(Proof(words[2], words[0], words[1] == "open", number))
        end, inside = _block(lines, at, number)
        problems += inside
        if end is None:
            break
        at = end + 1
    return proofs, problems


def _refuse(problems: Sequence[str]) -> NoReturn:
    """Raise the refusal that lists every problem with a report's proof, and the form."""
    raise ReportError(
        "the report's proof does not match its counts, so it is not judged:\n"
        + "\n".join(f"- {problem}" for problem in problems)
        + "\nEach finding the counts give for P0 and P1 needs its own block, and a "
        "finding that was fixed is marked fixed and left out of the counts:\n"
        + PROOF_FORM
        + "\nRun the command and paste what it printed. Never change a count, a "
        "severity or a state to make a report pass."
    )


def _held(counts: dict[str, int], proofs: Sequence[Proof]) -> list[str]:
    """Return how the open proof blocks disagree with the frontmatter's ``counts``.

    P0 and P1 must match exactly: a counted finding with no proof, or a block that
    says a finding stands which the counts leave out, is a disagreement. Proof is not
    asked of P2 and P3, so there the blocks may be fewer than the count, never more.
    """
    problems: list[str] = []
    for severity in SEVERITIES:
        ids = [proof.id for proof in proofs if proof.open and proof.severity == severity]
        exact = severity in ("P0", "P1")
        if len(ids) > counts[severity] or (exact and len(ids) != counts[severity]):
            named = f" ({', '.join(ids)})" if ids else ""
            problems.append(
                f"the counts say {severity} {counts[severity]}, and the report has "
                f"{len(ids)} open {severity} proof block(s){named}"
            )
    return problems


def proof_line(report: Report) -> str:
    """Return the line that says what was checked of ``report``'s proof, and names it.

    Every block is counted and named, the fixed ones too. It never says proven: the
    form was checked and no command was run.
    """
    if report.proofs is None:
        return "Proof: not checked (proof blocks were not read; --require-proof reads them)."
    if not report.proofs:
        return (
            "Proof: 0 blocks. The report counts no P0 or P1, so none is needed; "
            "findings in its prose are not read."
        )
    groups: list[str] = []
    for state, standing in (("open", True), ("fixed", False)):
        for severity in SEVERITIES:
            ids = [p.id for p in report.proofs if p.open is standing and p.severity == severity]
            if ids:
                groups.append(f"{state} {severity} {', '.join(ids)}")
    return (
        f"Proof: {len(report.proofs)} block(s), form checked, no command run: "
        + "; ".join(groups)
        + "."
    )


def _count(value: object) -> TypeGuard[int]:
    """Return whether ``value`` is a whole, non-negative count."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def read_report(path: Path, proof: str | None = None) -> Report:
    """Return the report at ``path``, parsed.

    With proof required its line breaks are read as they are: a lone return is refused,
    where text mode would make it a line feed.
    """
    mode = PROOF_DEFAULT if proof is None else proof
    raw = path.read_bytes().decode() if mode == "required" else path.read_text("utf-8")
    return parse_report(raw, mode)


def parse_report(text: str, proof: str | None = None) -> Report:
    """Parse and validate the council report in ``text``.

    ``proof`` is "required" or "off"; None is :data:`PROOF_DEFAULT`. Required, the body's
    proof blocks are read and held to the counts, and a report that breaks the form is
    refused with every problem listed. Off, the body is not read, as before proof
    blocks existed, and the report's ``proofs`` is None: not checked, never "none".

    Raises:
        ReportError: the report breaks the format, or its proof and its counts disagree.
        ValueError: ``proof`` is not a mode.

    """
    mode = PROOF_DEFAULT if proof is None else proof
    if mode not in PROOF_MODES:
        raise ValueError(f"proof must be one of {', '.join(PROOF_MODES)}")
    required = mode == "required"
    if required and _ODD_BREAK.search(text):
        raise ReportError(
            "the report has a line break that is not a line feed (a form feed, a lone "
            "carriage return or a Unicode separator): its lines cannot be told apart"
        )
    lines = text.replace("\r\n", "\n").split("\n") if required else text.splitlines()
    fields, end = _fields(lines, unique=required)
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
    proofs: tuple[Proof, ...] | None = None
    if required:
        found, problems = _proofs(lines, end + 1)
        problems += _held(counts, found)
        if problems:
            _refuse(problems)
        proofs = tuple(found)
    return Report(
        pr,
        head,
        tier,
        tuple(reviewers),
        verdict,
        counts,
        base if isinstance(base, str) else None,
        proofs,
    )


def require_base(report: Report) -> None:
    """Refuse ``report`` when it names no ``base``: it cannot be posted (decision 0034).

    Raises:
        ReportError: the report names no base, with how to get one (:data:`NO_BASE`).

    """
    if report.base is None:
        raise ReportError(NO_BASE)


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
    pending, since one pull request's review never stands for another's. ``base`` is the
    merge base of ``head`` as it is now, or None with ``--paths``. A report is a verdict
    only when it names a base and that base is ``base``: one that names none, one that
    names another (it read other files), and any report when ``base`` is None are
    pending (decision 0034). The text is whole: :func:`bind` cuts it to fit a status.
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
    if report.base is None:
        return Verdict("pending", NO_BASE)
    if base is None:
        return Verdict("pending", PATHS_NO_BASE.format(base=report.base[:7]))
    if report.base != base:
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
    if report.verdict != "safe" or report.findings["P0"] or report.findings["P1"]:
        return Verdict("failure", f"{VERDICT_STARTS['failure']}{counts}")
    return Verdict("success", f"{VERDICT_STARTS['success']}{counts}")
