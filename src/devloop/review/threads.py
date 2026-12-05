"""Review threads: markers, anchors, de-duplication and what earlier reviews taught.

Threads are tagged with a hidden ``<!-- {prefix}:{key} line={n} -->`` marker. The key is
the finding's severity and path; a later finding with the same key within
:data:`LINE_WINDOW` lines of a marked thread is the same finding, so a reworded title does
not open a second thread. A finding on the same path and within
:data:`CROSS_REVIEW_WINDOW` lines of another reviewer's open thread is not posted again;
the summary says which reviewer already raised it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from devloop.review import markers
from devloop.review.markdown import (
    clean_title,
    code_place,
    has_words,
    one_line,
    read_heading,
    safe_markdown,
)
from devloop.review.model import (
    BOT_LOGIN,
    CROSS_REVIEW_WINDOW,
    LINE_WINDOW,
    MAX_COMMENT_CHARS,
    OTHER_REVIEW_APPS,
    OWN_THREAD_DAYS,
    TITLE_SIMILARITY,
    TRUSTED_ASSOCIATIONS,
    DiffLines,
    Finding,
    Provider,
    ThreadMark,
)
from devloop.review.prompt import prompt_path
from devloop.review.reply import normalise_title, title_similarity


def fingerprint(finding: Finding) -> str:
    """Return the finding's thread key: its severity and path (the line is matched in a window).

    The title is left out, so a reworded title is still the same finding; the
    line is compared within :data:`LINE_WINDOW`, so a finding that moves a
    little with an unrelated edit is too.
    """
    return hashlib.sha256(f"{finding.severity}|{finding.path}".encode()).hexdigest()[:16]


def legacy_fingerprint(finding: Finding) -> str:
    """Return the older title-based key (severity, path, title), still read from earlier threads."""
    title = " ".join(finding.title.lower().split())
    key = f"{finding.severity}|{finding.path}|{title}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def fingerprint_marker(provider: Provider, finding: Finding) -> str:
    """Return the hidden marker that tags a thread with its finding's key and reported line."""
    return markers.finding(provider.marker_prefix, fingerprint(finding), finding.line)


def finding_heading(provider: Provider, finding: Finding) -> str:
    """Return the thread's first line: severity, title and, for Reflection, the dimension."""
    heading = f"**{finding.severity} — {clean_title(finding.title)}**"
    if finding.dimension is not None and provider.dimensions is not None:
        heading += f" · _{finding.dimension} {provider.dimensions[finding.dimension]}_"
    return heading


def anchor(
    provider: Provider, finding: Finding, lines: Mapping[str, DiffLines]
) -> dict[str, Any] | None:
    """Where to attach ``finding`` as an inline comment, or ``None`` when the diff has no line.

    The finding's own line when the diff shows it; else the nearest line the
    diff shows in that file; else the first line of the first file in the
    diff. The comment says where the finding really is whenever it moved.
    The marker is added after the model text is made safe, so it is the only one.
    """
    heading = safe_markdown(finding_heading(provider, finding), 2_000)
    marker = fingerprint_marker(provider, finding)
    where = code_place(finding.path, finding.line)
    limit = MAX_COMMENT_CHARS - len(heading) - len(marker) - 3

    def body(text: str) -> str:
        """Return the safe heading, the marker, then the safe comment text."""
        return f"{heading}\n{marker}\n\n{safe_markdown(text, limit)}"

    target = lines.get(finding.path)
    if target is not None and target.right:
        line = min(target.right, key=lambda n: (abs(n - finding.line), n))
        moved = "" if line == finding.line else f"\n\n_Reported at {where}, outside this diff._"
        return {
            "path": finding.path,
            "line": line,
            "side": "RIGHT",
            "body": body(f"{finding.body}{moved}"),
        }
    if target is not None and target.left:
        line = min(target.left, key=lambda n: (abs(n - finding.line), n))
        moved = "" if line == finding.line else f"\n\n_Reported at {where}._"
        return {
            "path": finding.path,
            "line": line,
            "side": "LEFT",
            "body": body(f"{finding.body}{moved}"),
        }
    for path in sorted(lines):
        other = lines[path]
        side, numbers = ("RIGHT", other.right) if other.right else ("LEFT", other.left)
        return {
            "path": path,
            "line": min(numbers),
            "side": side,
            "body": body(f"_In {where}, which this diff does not show._\n\n{finding.body}"),
        }
    return None


def is_own_duplicate(
    provider: Provider,
    finding: Finding,
    known: set[ThreadMark],
    is_open: Callable[[ThreadMark], bool] = lambda mark: False,
) -> bool:
    """Whether one of this reviewer's earlier threads already carries ``finding``.

    A thread holds it when it has the same key (severity and file) within
    :data:`LINE_WINDOW` lines and the same title, or, while the thread is still
    open (``is_open``), a reworded title (:data:`TITLE_SIMILARITY`). A thread
    from before titles were recorded matches on key and line. Fixed or stale
    threads are never in ``known`` (:func:`known_threads`).
    """
    key, legacy = fingerprint(finding), legacy_fingerprint(finding)
    title = normalise_title(finding.title)
    for mark in known:
        if mark.reviewer != provider.name:
            continue
        if mark.legacy and mark.legacy == legacy:
            return True
        if mark.key != key or mark.line is None or abs(mark.line - finding.line) > LINE_WINDOW:
            continue
        if not mark.title or mark.title == title:
            return True
        if title_similarity(mark.title, title) >= TITLE_SIMILARITY and is_open(mark):
            return True
    return False


def raised_by_other(
    provider: Provider, finding: Finding, known: set[ThreadMark]
) -> ThreadMark | None:
    """Another reviewer's open thread on the same path and nearby lines, if there is one."""
    nearby = [
        mark
        for mark in known
        if mark.reviewer != provider.name
        and mark.path == finding.path
        and mark.line is not None
        and abs(mark.line - finding.line) <= CROSS_REVIEW_WINDOW
    ]
    if not nearby:
        return None
    return min(nearby, key=lambda m: (abs((m.line or 0) - finding.line), m.reviewer, m.url))


#: How many accepted and rejected examples of this reviewer the prompt shows.
FEEDBACK_EXAMPLES = 3
#: How many of the top lesson classes every reviewer checks first.
PATTERNS_IN_PROMPT = 8


@dataclass(frozen=True)
class Suppression:
    """A finding maintainers rejected often enough that no thread is opened for it.

    It is still listed in the review summary, with a link to the last rejection.
    """

    fingerprint: str
    rejections: int
    url: str = ""


@dataclass(frozen=True)
class Feedback:
    """What earlier reviews taught one reviewer: prompt examples and suppressions.

    ``unread`` names each feedback file that exists but could not be used, as (file,
    what the review runs without because of it, why); the review's summary lists them
    (decision 0026).
    """

    notes: str = ""
    suppressed: Mapping[str, Suppression] = field(default_factory=dict)
    unread: tuple[tuple[str, str, str], ...] = ()


#: A severity or a dimension as a prompt may show it: one short word. Configuration
#: allows a longer dimension key, but a record never holds one: the heading reader
#: takes only ``D`` and a digit, and anything else is recorded as "unknown".
_TAG = re.compile(r"[A-Za-z0-9]{1,12}")


def _one_line(text: object) -> str:
    """Return a stored value as one clean line for the rules part of a prompt."""
    return one_line(str(text or ""))


def _tag(value: object, otherwise: str) -> str:
    """Return ``value`` when it is one short word, else ``otherwise``."""
    return value if isinstance(value, str) and _TAG.fullmatch(value) else otherwise


def _example(record: Mapping[str, Any]) -> str:
    """One feedback record as a prompt line: severity, dimension, title and file.

    The line sits in the part of the prompt that gives the rules, above the line that
    says what follows is data, so nothing in it may start a line of its own. The file is
    a name a pull request's author chose: it goes through :func:`prompt_path`, like every
    other name from a pull request. The title is the model's text, made one line.
    """
    title = _one_line(record.get("title") or "untitled")[:200]
    path = record.get("path")
    where = prompt_path(path) if isinstance(path, str) and path else "unknown file"
    severity, dimension = (
        _tag(record.get("severity"), "?"),
        _tag(record.get("dimension"), "unknown"),
    )
    return f"- [{severity}/{dimension}] {title} ({where})"


#: What a review runs without when each feedback file is unread, as the summary says it
#: (decision 0026): a store holds findings back, a lessons file points the model at them.
STORE_UNREAD = (
    "its suppressions and labelled examples are not applied, so a finding they would hold "
    "back is posted"
)
LESSONS_UNREAD = "the review runs without its known failure patterns"

_BOM = b"\xef\xbb\xbf"


def _read_object(path: Path, lists: tuple[str, ...]) -> tuple[dict[str, Any], str | None]:
    """Return the JSON object at ``path`` and ``None``, or ``{}`` and why it was not read.

    A missing file (or a missing folder above it) is ``{}`` with no reason: no feedback
    yet is the true state. A file that exists but cannot be read, a link to nothing, a
    file that is not UTF-8 or not JSON, is nested too deeply, is not a JSON object, or
    whose key in ``lists`` holds anything but a list (or null) is ``{}`` with a reason
    (decision 0026). The reason is built from the error's kind and position only, never
    from the file's bytes.
    """
    try:
        raw = path.read_bytes()
        if raw.startswith(_BOM):
            return {}, "starts with a byte-order mark"
        data = json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        return {}, "a link to a file that does not exist" if os.path.lexists(path) else None
    except OSError as error:
        why = (
            f"{type(error).__name__}: {error.strerror}" if error.strerror else type(error).__name__
        )
        return {}, f"cannot be read ({why})"
    except UnicodeDecodeError:
        return {}, "not UTF-8 text"
    except json.JSONDecodeError as error:
        return {}, f"not JSON (line {error.lineno}, column {error.colno})"
    except ValueError:  # an integer over Python's digit limit
        return {}, "not JSON (a number too long)"
    except RecursionError:
        return {}, "nested too deeply"
    if not isinstance(data, dict):
        return {}, "not a JSON object"
    for key in lists:
        if data.get(key) is not None and not isinstance(data[key], list):
            return {}, f'its "{key}" is not a list'
    return data, None


def _patterns(path: Path | None) -> tuple[list[str], str | None]:
    """Return the prompt lines for the lessons file at ``path`` and why it was not read."""
    data, reason = _read_object(path, ("classes",)) if path is not None else ({}, None)
    classes = [c for c in data.get("classes") or [] if isinstance(c, dict)]
    lines = [
        f"- {_one_line(c.get('title'))}: {_one_line(c.get('rule'))}"
        for c in classes[:PATTERNS_IN_PROMPT]
        if c.get("title") and c.get("rule")
    ]
    if not lines:
        return [], reason
    return ["Known failure patterns in this repo; check for these first:", *lines], reason


def failure_patterns(path: Path | None = None) -> list[str]:
    """Prompt lines for the top recurring bug classes in the lessons file at ``path``.

    Every reviewer gets the same list, so a class one reviewer (or the council)
    caught becomes something the others check first.
    """
    return _patterns(path)[0]


def _as_named(path: Path, root: Path | None) -> str:
    """Return ``path`` as the summary names it: relative to ``root`` when under it."""
    if root is not None and path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    return str(path)


def load_feedback(
    provider: Provider,
    path: Path | None = None,
    lessons: Path | None = None,
    *,
    root: Path | None = None,
) -> Feedback:
    """Return this reviewer's feedback: the store at ``path`` and the lessons at ``lessons``.

    Both are read from the trusted (base) checkout, never the pull request's, which could
    add its own suppressions; ``None`` reads nothing. A missing file adds nothing. A file
    that exists but cannot be used adds nothing either, and is named in ``unread``
    (shown relative to ``root`` when under it): the review runs without it and says so
    (decision 0026). Records and suppressions of other reviewers are ignored; the known
    failure patterns are shared by all reviewers.
    """
    store = ("records", "suppressed")
    data, store_reason = _read_object(path, store) if path is not None else ({}, None)
    patterns, lessons_reason = _patterns(lessons)
    unread: list[tuple[str, str, str]] = []
    if path is not None and store_reason is not None:
        unread.append((_as_named(path, root), STORE_UNREAD, store_reason))
    if lessons is not None and lessons_reason is not None:
        unread.append((_as_named(lessons, root), LESSONS_UNREAD, lessons_reason))
    mine = sorted(
        (
            r
            for r in data.get("records") or []
            if isinstance(r, dict) and r.get("reviewer") == provider.name
        ),
        key=lambda r: str(r.get("labelled_at") or ""),
    )  # oldest label first, so the last few are the latest
    accepted = [r for r in mine if r.get("outcome") == "accepted"][-FEEDBACK_EXAMPLES:]
    rejected = [r for r in mine if r.get("outcome") == "rejected"][-FEEDBACK_EXAMPLES:]
    lines: list[str] = list(patterns)
    if accepted:
        lines.append("Previously accepted findings (do NOT re-report unless re-introduced):")
        lines += [_example(r) for r in accepted]
    if rejected:
        lines.append("Previously rejected findings (avoid re-reporting):")
        lines += [_example(r) for r in rejected]
    suppressed: dict[str, Suppression] = {}
    for entry in data.get("suppressed") or []:
        if not isinstance(entry, dict) or entry.get("reviewer") != provider.name:
            continue
        fingerprint, rejections = entry.get("fingerprint"), entry.get("rejections")
        if isinstance(fingerprint, str) and isinstance(rejections, int):
            suppressed[fingerprint] = Suppression(
                fingerprint, rejections, str(entry.get("url") or "")
            )
    return Feedback("".join(f"{line}\n" for line in lines), suppressed, tuple(unread))


def suppression_for(finding: Finding, feedback: Feedback) -> Suppression | None:
    """Return the suppression that holds ``finding`` back, or ``None``. A P1 is never suppressed."""
    if finding.severity == "P1":
        return None
    return feedback.suppressed.get(legacy_fingerprint(finding))


def _comment_line(comment: Mapping[str, Any]) -> int | None:
    """Where a review comment sits now (``line``), else where it was posted."""
    for name in ("line", "original_line"):
        value = comment.get(name)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


_ACCEPTED_LABEL = re.compile(r"^\s*accepted\s*:", re.IGNORECASE)


def _when(text: object) -> datetime | None:
    """Return a GitHub timestamp, or ``None``."""
    if not isinstance(text, str):
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def retired_threads(comments: Sequence[Mapping[str, Any]], now: datetime) -> set[int]:
    """First-comment ids of threads that are fixed or stale, which hold no finding.

    Fixed: a repository member replied ``accepted:``, so a recurrence is a
    regression and gets a new thread. Stale: no comment for :data:`OWN_THREAD_DAYS`.
    """
    latest: dict[int, datetime] = {}
    fixed: set[int] = set()
    for comment in comments:
        root = comment.get("in_reply_to_id") or comment.get("id")
        if not isinstance(root, int):
            continue
        when = _when(comment.get("created_at"))
        if when is not None and (root not in latest or when > latest[root]):
            latest[root] = when
        if (
            comment.get("in_reply_to_id")
            and comment.get("author_association") in TRUSTED_ASSOCIATIONS
            and _ACCEPTED_LABEL.match(str(comment.get("body") or ""))
        ):
            fixed.add(root)
    stale = {root for root, when in latest.items() if now - when > timedelta(days=OWN_THREAD_DAYS)}
    return fixed | stale


def mark_for(
    provider: Provider, comment: Mapping[str, Any], reviewers: Mapping[str, str]
) -> list[ThreadMark]:
    """Return the thread marks a REST review comment carries, for this reviewer or another.

    ``reviewers`` maps each devloop reviewer's marker prefix to its name; another
    reviewer's marker counts only on a thread's first comment, and only by the bot.
    """
    login = (comment.get("user") or {}).get("login")
    text = str(comment.get("body") or "")
    path = str(comment.get("path") or "")
    url = str(comment.get("html_url") or "")
    if login == BOT_LOGIN:
        heading = read_heading(text)
        # As this release would post it, so a long title posted whole by an earlier one is
        # still this finding's. A heading with no words stays a mark that names no title.
        named = heading is not None and has_words(heading.title)
        title = normalise_title(clean_title(heading.title)) if heading and named else ""
        cid = comment.get("id") if isinstance(comment.get("id"), int) else None
        found = markers.findings(text)
        own = [
            ThreadMark(
                provider.name, key=mark.key, line=int(mark.line), title=title, comment_id=cid
            )
            if mark.line is not None
            else ThreadMark(provider.name, legacy=mark.key, comment_id=cid)
            for mark in found
            if mark.prefix == provider.marker_prefix
        ]
        if own:
            return own
        for mark in found:
            other = reviewers.get(mark.prefix)
            if other is not None and other != provider.name and not comment.get("in_reply_to_id"):
                return [ThreadMark(other, path=path, line=_comment_line(comment), url=url)]
        return []
    app = OTHER_REVIEW_APPS.get(str(login))
    if app is not None and not comment.get("in_reply_to_id"):
        return [ThreadMark(app, path=path, line=_comment_line(comment), url=url)]
    return []
