"""``[run]``: the budget, stop rules, time limits and merge authority of ``devloop run``.

The budget's defaults are the owner's answers of 3 December 2026 (decision 0017): "3
sessions, 2M tokens" per task, stopping after 2 sessions in a row with no progress, cache
reads weighted 0.1, merge authority "Tier 2 and 3", and a silence limit of 20 minutes with
the session limit at 60. The wait for reviewers, the run-wide cap and the gates' limit are
the builder's defaults, not the owner's.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.values import ConfigError, _pos_int, _str, _strs_value
from devloop.git import ref_ok

#: The tiers the loop merges by default: a tier-1 change waits for the owner unless
#: ``run.tier1`` is ``merge`` (decision 0024).
MERGEABLE_TIERS = (2, 3)
#: Every tier, in order: the default of ``run.confirm_tiers``.
_ALL_TIERS = (1, 2, 3)
#: The agent CLIs the loop may start. Each is one ``devloop.session`` can start (a test
#: checks it), but devloop passes ``allowed_tools``, ``max_turns`` and its pre-tool hook only
#: to Claude Code sessions, so the loop starts no other CLI (decisions 0017 and 0018).
TOOLS = ("claude",)
_RUN_KEYS = frozenset(
    {
        "base",
        "tool",
        "sessions",
        "tokens",
        "no_progress",
        "run_sessions",
        "session_minutes",
        "idle_minutes",
        "review_wait_minutes",
        "poll_seconds",
        "merge_tiers",
        "gates",
        "gate_minutes",
        "allowed_tools",
        "max_turns",
        "tier1",
        "confirm_tiers",
    }
)
#: What the loop does with a head whose effective tier is 1 (decision 0024): push it and
#: open its pull request, holding the merge for the owner (``pr``); never push it
#: (``hold``); or treat it as tiers 2 and 3 are treated (``merge``).
TIER1_RULES = ("pr", "hold", "merge")
#: What a session may ask its tool for by default: read and edit files, commit, and
#: devloop's own commands. The tool applies it; devloop enforces nothing (``session.py``).
DEFAULT_ALLOWED_TOOLS = (
    "Read",
    "Edit",
    "Write",
    "Glob",
    "Grep",
    "Bash(git status:*)",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(git add:*)",
    "Bash(git commit:*)",
    "Bash(devloop status:*)",
    "Bash(devloop notes:*)",
    "Bash(devloop tasks:*)",
)


@dataclass(frozen=True)
class Run:
    """``[run]``: how far ``devloop run`` may go before it stops, and what it may merge."""

    #: The branch every task branches from and merges into.
    base: str = "main"
    #: The agent CLI each session starts (a tool ``devloop.session`` knows).
    tool: str = "claude"
    #: The most sessions, build and review together, one task may have.
    sessions: int = 3
    #: No new session starts once a task's weighted tokens (input, output and cache
    #: writes, plus a tenth of cache reads) reach this. It is checked between sessions,
    #: so one session can go past it.
    tokens: int = 2_000_000
    #: Stop a task after this many sessions in a row that made no progress: none left a
    #: new commit whose tree differs from the head before it.
    no_progress: int = 2
    #: The most sessions one ``devloop run`` starts, over all tasks.
    run_sessions: int = 10
    #: A session's time limit, and the watchdog: a session silent this long is killed.
    session_minutes: int = 60
    idle_minutes: int = 20
    #: How long to wait for the reviewers on one head, and how often to look.
    review_wait_minutes: int = 60
    poll_seconds: int = 60
    #: The tiers the loop may merge at all: tier 1 only with ``tier1 = "merge"``.
    merge_tiers: tuple[int, ...] = MERGEABLE_TIERS
    #: The local gates run after a session, on its clean head, each a shell command.
    gates: tuple[str, ...] = ()
    gate_minutes: int = 20
    allowed_tools: tuple[str, ...] = DEFAULT_ALLOWED_TOOLS
    max_turns: int = 200
    #: A tier-1 head: ``pr`` pushes it and opens its pull request, the merge held for the
    #: owner (the owner's answer, decision 0017); ``hold`` never pushes it; ``merge``
    #: merges it by the rules of tiers 2 and 3 (decision 0024).
    tier1: str = "pr"
    #: The tiers whose merge needs the owner's typed yes on the terminal (decision 0024);
    #: a tier the loop may merge and that is not listed merges, judged and checked, with
    #: no yes.
    confirm_tiers: tuple[int, ...] = _ALL_TIERS

    def unconfirmed(self) -> tuple[int, ...]:
        """Return the tiers the loop may merge with no typed yes."""
        return tuple(t for t in self.merge_tiers if t not in self.confirm_tiers)


def _tiers(value: object, where: str) -> tuple[int, ...]:
    """Validate a list of tiers: each of 1, 2 and 3 at most once; empty is allowed."""
    if not isinstance(value, list) or not all(
        isinstance(tier, int) and not isinstance(tier, bool) for tier in value
    ):
        raise ConfigError(f"{where} must be a list of tiers")
    if any(tier not in _ALL_TIERS for tier in value) or len(set(value)) != len(value):
        raise ConfigError(f"{where} may name 1, 2 and 3, each once")
    return tuple(sorted(value))


def _merge_rules(table: Mapping[str, Any]) -> tuple[str, tuple[int, ...], tuple[int, ...]]:
    """Validate ``run.tier1``, ``run.merge_tiers`` and ``run.confirm_tiers`` together.

    ``merge_tiers`` defaults to 1, 2 and 3 under ``tier1 = "merge"``, else to 2 and 3. It
    names tier 1 exactly when ``tier1`` is ``merge``: either alone is a contradiction.
    """
    tier1 = _str(table, "run.tier1", "tier1", "pr")
    if tier1 not in TIER1_RULES:
        raise ConfigError(f"run.tier1 {tier1!r} is not one of {', '.join(TIER1_RULES)}")
    default = _ALL_TIERS if tier1 == "merge" else MERGEABLE_TIERS
    merge = _tiers(table.get("merge_tiers", list(default)), "run.merge_tiers")
    if 1 in merge and tier1 != "merge":
        raise ConfigError(
            f'run.merge_tiers names tier 1, but run.tier1 is "{tier1}": a tier-1 change waits '
            'for the owner; set run.tier1 = "merge" to let the loop merge it (decision 0024)'
        )
    if tier1 == "merge" and 1 not in merge:
        raise ConfigError('run.tier1 is "merge", but run.merge_tiers does not name tier 1')
    confirm = _tiers(table.get("confirm_tiers", list(_ALL_TIERS)), "run.confirm_tiers")
    return tier1, merge, confirm


def _run(table: Mapping[str, Any]) -> Run:
    """Validate ``[run]``; every key is optional and has the default of :class:`Run`."""
    d = Run()
    numbers = {
        key: _pos_int(table.get(key, getattr(d, key)), f"run.{key}")
        for key in (
            "sessions",
            "tokens",
            "no_progress",
            "run_sessions",
            "session_minutes",
            "idle_minutes",
            "review_wait_minutes",
            "poll_seconds",
            "gate_minutes",
            "max_turns",
        )
    }
    if numbers["idle_minutes"] >= numbers["session_minutes"]:
        raise ConfigError("run.idle_minutes must be less than run.session_minutes")
    poll, wait = numbers["poll_seconds"], numbers["review_wait_minutes"]
    if poll > wait * 60:
        raise ConfigError(
            "run.poll_seconds must not be longer than run.review_wait_minutes, in seconds "
            f"({poll} > {wait} × 60 = {wait * 60})"
        )
    gates = _strs_value(table.get("gates", []), "run.gates")
    allowed = _strs_value(table.get("allowed_tools", list(d.allowed_tools)), "run.allowed_tools")
    if not allowed:
        raise ConfigError("run.allowed_tools must name at least one tool")
    base = _str(table, "run.base", "base", d.base)
    # devloop's own narrower set of characters, then every rule git has for a branch name.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}", base) or not ref_ok(base):
        raise ConfigError(f"run.base {base!r} is not a branch name devloop accepts")
    tool = _str(table, "run.tool", "tool", d.tool)
    if tool not in TOOLS:
        raise ConfigError(f"run.tool {tool!r} is not one of {', '.join(TOOLS)}")
    tier1, merge, confirm = _merge_rules(table)
    return Run(
        base=base,
        tool=tool,
        tier1=tier1,
        merge_tiers=merge,
        confirm_tiers=confirm,
        gates=gates,
        allowed_tools=allowed,
        **numbers,
    )
