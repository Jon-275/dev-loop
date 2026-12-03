"""Whether GitHub lets a public repository's ``pull_request_target`` workflows start.

Since 2 December 2026 GitHub does not start a ``pull_request_target`` workflow in a public
repository unless an Actions policy allows it. ``devloop doctor --repo`` reads the
repository's policies (``GET repos/{repo}/actions/policies`` and each policy by its id,
read-only) and judges each workflow of the checkout that runs on that event:

- ``ok``: every such workflow is allowed by an active repository policy (a
  ``restrict_action_events`` rule whose ``allowed_events`` name the event, and whose
  ``conditions.workflow_path`` includes the file and does not exclude it); or the
  checkout has none; or the repository is not public, where GitHub does not block it.
- ``differs``: one or more are allowed by no policy; each is named.
- ``not judged``: a workflow that could not be read, the visibility or a policy that could
  not be read or came in another shape, a list that may have more pages, or a policy
  whose enforcement or path pattern this check does not know.

Only repository policies are read. An organisation's or an enterprise's policy can still
block the event, so ``ok`` means "allowed by the repository's own policies".
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devloop.gate.rules import matches
from devloop.repo_read import Read, Reader, value_at

EVENT = "pull_request_target"
SETTING = "pull_request_target_allowed"
WORKFLOWS = ".github/workflows"
_NAMED = re.compile(rf"(?<![\w-]){EVENT}(?![\w-])")
_COMMENT = re.compile(r"(?:^|\s)#.*")
#: Path patterns this check reads exactly as GitHub does: ``*`` within a folder, ``**``.
_PATTERN = re.compile(r"[A-Za-z0-9._/*-]+")
#: The most policies one listing may hold before a second page could exist.
_PAGE = 100


@dataclass(frozen=True)
class Verdict:
    """The line's status (``ok``, ``differs``, ``not judged``), its values and the reason."""

    status: str
    expected: object = None
    found: object = None
    reason: str = ""


def workflows(root: Path) -> list[str] | str:
    """Return the checkout's workflows that run on the event, or why they cannot be known.

    A workflow names the event outside a comment. A link is never read, nor is text
    that is not UTF-8: each is a reason, so a workflow that may run on the event is never
    left out.
    """
    folder = root / WORKFLOWS
    if folder.is_symlink():
        return f"{WORKFLOWS} is a link, which is not read"
    found, unread = [], []
    for path in sorted(folder.glob("*.y*ml")) if folder.is_dir() else []:
        rel = path.relative_to(root).as_posix()
        try:
            if path.is_symlink() or not path.is_file():
                raise UnicodeError
            text = path.read_text("utf-8")
        except UnicodeError:
            unread.append(rel)
            continue
        plain = "\n".join(_COMMENT.sub("", line) for line in text.splitlines())
        if _NAMED.search(plain):
            found.append(rel)
    if unread:
        return f"workflows not read (a link, or not UTF-8 text): {', '.join(unread)}"
    return found


def _allowed(policy: Mapping[str, Any], number: int) -> tuple[list[str], list[str]] | str:
    """Return the include and exclude patterns of a policy that allows the event.

    An active policy with no rule for the event allows nothing (empty patterns). A
    policy whose answer is in another shape, or whose enforcement or patterns this check
    does not read, is a reason.
    """
    enforcement = policy.get("enforcement")
    rules = policy.get("rules")
    if enforcement == "disabled":
        return [], []
    if enforcement != "active" or not isinstance(rules, list):
        return f"policy {number}: enforcement {enforcement!r} or its rules are not read here"
    allows = False
    for rule in rules:
        if not isinstance(rule, Mapping) or not isinstance(rule.get("type"), str):
            return f"policy {number}: a rule that is not a rule"
        if rule["type"] != "restrict_action_events":
            continue
        events = value_at(rule, "parameters", "allowed_events")
        if not isinstance(events, list) or not all(isinstance(e, str) for e in events):
            return f"policy {number}: a restrict_action_events rule with no allowed_events"
        allows = allows or EVENT in events
    if not allows:
        return [], []
    patterns = []
    for key in ("include", "exclude"):
        found = value_at(policy, "conditions", "workflow_path", key)
        if not isinstance(found, list) or not all(
            isinstance(p, str) and _PATTERN.fullmatch(p) for p in found
        ):
            return f"policy {number}: conditions.workflow_path.{key} is not a list read here"
        patterns.append(found)
    return patterns[0], patterns[1]


def judge(reader: Reader, repo: str, info: Read, local: list[str] | str) -> Verdict:
    """Return the verdict for the workflows ``local`` names, ``info`` being the repository."""
    if isinstance(local, str):
        return Verdict("not judged", reason=local)
    if not local:
        return Verdict("ok", [], [], f"no workflow runs on {EVENT}")
    visibility = value_at(info.data, "visibility")
    if info.reason or not isinstance(visibility, str):
        return Verdict("not judged", local, reason=info.reason or "GitHub did not say visibility")
    if visibility != "public":
        return Verdict("ok", local, local, f"the repository is {visibility}: no policy needed")
    listing = reader.get(f"repos/{repo}/actions/policies?per_page={_PAGE}")
    items, total = value_at(listing.data, "policies"), value_at(listing.data, "total_count")
    if listing.reason:
        return Verdict("not judged", local, reason=f"actions policies: {listing.reason}")
    if not isinstance(items, list) or total != len(items) or len(items) >= _PAGE:
        return Verdict("not judged", local, reason="actions policies: not one whole page")
    allowed: set[str] = set()
    for item in items:
        number = value_at(item, "id")
        if not isinstance(number, int):
            return Verdict("not judged", local, reason="actions policies: a policy with no id")
        detail = reader.get(f"repos/{repo}/actions/policies/{number}")
        if detail.reason or not isinstance(detail.data, Mapping):
            why = detail.reason or "its answer is not a record"
            return Verdict("not judged", local, reason=f"policy {number}: {why}")
        patterns = _allowed(detail.data, number)
        if isinstance(patterns, str):
            return Verdict("not judged", local, reason=patterns)
        include, exclude = patterns
        allowed |= {w for w in local if matches(w, include) and not matches(w, exclude)}
    missing = [w for w in local if w not in allowed]
    if missing:
        return Verdict(
            "differs",
            local,
            sorted(allowed),
            f"no active repository policy allows {EVENT} for {', '.join(missing)}",
        )
    return Verdict("ok", local, local, "allowed by the repository's own policies")
