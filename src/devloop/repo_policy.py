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
#: The top-level key of a workflow's events, as YAML may write it.
#: A YAML alias or anchor: the events may be written elsewhere in the file.
_ALIAS = re.compile(r"(?:^|[\s\[{,:])[*&][A-Za-z0-9_-]")
_ON = re.compile(r"""(?:on|'on'|"on"|true)[ \t]*:(.*)""")
#: Path patterns this check reads exactly as GitHub does: ``*`` within a folder, ``**``.
_PATTERN = re.compile(r"[A-Za-z0-9._/*-]+")
#: What a refusal of the policies may mean: GitHub reads them only with this permission.
_WRITE = " (GitHub answers the Actions policies only to a token with Administration: write)"
#: The most policies one listing may hold before a second page could exist.
_PAGE = 100


@dataclass(frozen=True)
class Verdict:
    """The line's status (``ok``, ``differs``, ``not judged``), its values and the reason."""

    status: str
    expected: object = None
    found: object = None
    reason: str = ""


def _names(value: str) -> list[str] | None:
    """Return the event names a flow value gives (``x``, ``[x, y]``), or ``None``."""
    value = value.strip()
    if not value:
        return []
    if value.startswith("["):
        if not value.endswith("]"):
            return None
        items = [item.strip() for item in value[1:-1].split(",") if item.strip()]
    elif value[0] in "{|>!":
        return None
    else:
        items = [value]
    names = [item.strip("'\"") for item in items]
    return names if all(re.fullmatch(r"[a-z_]+", name) for name in names) else None


def _events(text: str) -> set[str] | None:
    """Return the event names of a workflow's top-level ``on:``, or ``None`` if not read.

    Read: ``on: name``, ``on: [a, b]``, and a block of keys or list items one level
    below it (a list may start at the margin). Only those names count, never a path
    filter or an ``if:`` that mentions the event. ``None`` for any other form: a flow
    mapping, an empty ``on:``, an alias, anchor or merge key, a line out of place, or no
    ``on:`` in a workflow that mentions the event. Unread is then "not judged".
    """
    lines = [_COMMENT.sub("", line).rstrip() for line in text.splitlines()]
    if any(line.startswith("<<") for line in lines):
        return None
    for number, line in enumerate(lines):
        head = _ON.fullmatch(line)
        if head is None:
            continue
        if _ALIAS.search(head[1]):
            return None
        inline = _names(head[1])
        if inline:
            return set(inline)
        block = []
        for rest in lines[number + 1 :]:
            if rest and not rest[0].isspace() and not rest.startswith("-"):
                break
            if rest:
                block.append(rest)
        if inline is None or not block or any(_ALIAS.search(rest) for rest in block):
            return None
        indent = len(block[0]) - len(block[0].lstrip())
        names: set[str] = set()
        for rest in block:
            width, item = len(rest) - len(rest.lstrip()), rest.strip()
            key = re.fullmatch(r"""['"]?([a-z_]+)['"]?[ \t]*:.*""", item)
            listed = _names(item[2:]) if item.startswith("- ") else None
            if width > indent:
                continue
            if width == indent and key:
                names.add(key[1])
            elif width == indent and listed is not None and len(listed) == 1:
                names.add(listed[0])
            else:
                return None
        return names
    return None if _NAMED.search("\n".join(lines)) else set()


def workflows(root: Path) -> list[str] | str:
    """Return the checkout's workflows that run on the event, or why they cannot be known.

    A workflow runs on the event when its ``on:`` names it (:func:`_events`). A link is
    never read, nor is a file that cannot be read or is not UTF-8, nor events in a form
    this check does not read: each is a reason, so a workflow that may run on the event
    is never left out.
    """
    folder = root / WORKFLOWS
    if folder.is_symlink():
        return f"{WORKFLOWS} is a link, which is not read"
    found, unread = [], []
    for path in sorted(folder.glob("*.y*ml")) if folder.is_dir() else []:
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file():
            unread.append(f"{rel} (a link or not a file)")
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except OSError as error:
            unread.append(f"{rel} (cannot be read: {type(error).__name__})")
            continue
        except UnicodeDecodeError:
            unread.append(f"{rel} (not UTF-8 text)")
            continue
        events = _events(text)
        if events is None:
            unread.append(f"{rel} (its on: is in a form this check does not read)")
        elif EVENT in events:
            found.append(rel)
    if unread:
        return f"workflows not read: {', '.join(unread)}"
    return found


@dataclass(frozen=True)
class _Policy:
    """An active policy as this check reads it: where it applies and what it says."""

    number: int
    include: list[str]
    exclude: list[str]
    #: Whether its event rules allow the event; ``None`` when it has no event rule.
    allows: bool | None
    #: The types of its rules this check does not read.
    other: list[str]

    def covers(self, workflow: str) -> bool:
        """Return whether the policy applies to ``workflow``: an empty include is every one."""
        included = not self.include or matches(workflow, self.include)
        return included and not matches(workflow, self.exclude)


def _policy(policy: Mapping[str, Any], number: int) -> _Policy | None | str:
    """Return an active policy as read, ``None`` for a disabled one, or why it is not read."""
    enforcement = policy.get("enforcement")
    rules = policy.get("rules")
    if enforcement == "disabled":
        return None
    if enforcement != "active" or not isinstance(rules, list):
        return f"policy {number}: enforcement {enforcement!r} or its rules are not read here"
    allows: list[bool] = []
    other: list[str] = []
    for rule in rules:
        if not isinstance(rule, Mapping) or not isinstance(rule.get("type"), str):
            return f"policy {number}: a rule that is not a rule"
        if rule["type"] != "restrict_action_events":
            other.append(rule["type"])
            continue
        events = value_at(rule, "parameters", "allowed_events")
        if not isinstance(events, list) or not all(isinstance(e, str) for e in events):
            return f"policy {number}: a restrict_action_events rule with no allowed_events"
        allows.append(EVENT in events)
    patterns = []
    for key in ("include", "exclude"):
        found = value_at(policy, "conditions", "workflow_path", key)
        if not isinstance(found, list) or not all(
            isinstance(p, str) and _PATTERN.fullmatch(p) for p in found
        ):
            return f"policy {number}: conditions.workflow_path.{key} is not a list read here"
        patterns.append(found)
    return _Policy(number, patterns[0], patterns[1], all(allows) if allows else None, other)


def _allowed(workflow: str, policies: list[_Policy]) -> bool | str:
    """Return whether the policies that cover ``workflow`` allow the event, or why unknown.

    Only what can be proved counts: a rule this check does not read (an actors rule, a
    new kind), or policies that disagree on the event, leave it not judged, since
    GitHub does not document how they combine.
    """
    covering = [p for p in policies if p.covers(workflow)]
    for policy in covering:
        if policy.other:
            return f"policy {policy.number} has rules this check does not read: " + ", ".join(
                policy.other
            )
    said = {p.number: p.allows for p in covering if p.allows is not None}
    if len(set(said.values())) > 1:
        return f"policies {', '.join(map(str, sorted(said)))} disagree on {EVENT} for {workflow}"
    return bool(said) and all(said.values())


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
        return Verdict("not judged", local, reason=f"actions policies: {listing.reason}{_WRITE}")
    if not isinstance(items, list) or total != len(items) or len(items) >= _PAGE:
        return Verdict("not judged", local, reason="actions policies: not one whole page")
    policies: list[_Policy] = []
    for item in items:
        number = value_at(item, "id")
        if not isinstance(number, int):
            return Verdict("not judged", local, reason="actions policies: a policy with no id")
        detail = reader.get(f"repos/{repo}/actions/policies/{number}")
        if detail.reason or not isinstance(detail.data, Mapping):
            why = detail.reason or "its answer is not a record"
            return Verdict("not judged", local, reason=f"policy {number}: {why}{_WRITE}")
        read = _policy(detail.data, number)
        if isinstance(read, str):
            return Verdict("not judged", local, reason=read)
        if read is not None:
            policies.append(read)
    verdicts = {w: _allowed(w, policies) for w in local}
    unknown = [why for why in verdicts.values() if isinstance(why, str)]
    if unknown:
        return Verdict("not judged", local, reason="; ".join(unknown))
    allowed = [w for w, ok in verdicts.items() if ok is True]
    missing = [w for w in local if w not in allowed]
    if missing:
        return Verdict(
            "differs",
            local,
            sorted(allowed),
            f"no active repository policy allows {EVENT} for {', '.join(missing)}",
        )
    return Verdict("ok", local, local, "allowed by the repository's own policies")
