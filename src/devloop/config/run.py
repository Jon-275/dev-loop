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

#: The tiers the loop may ever merge: a tier-1 change always waits for the owner.
MERGEABLE_TIERS = (2, 3)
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
    }
)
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
    #: The tiers the loop may merge without the owner: never tier 1.
    merge_tiers: tuple[int, ...] = MERGEABLE_TIERS
    #: The local gates run after a session, on its clean head, each a shell command.
    gates: tuple[str, ...] = ()
    gate_minutes: int = 20
    allowed_tools: tuple[str, ...] = DEFAULT_ALLOWED_TOOLS
    max_turns: int = 200


def _merge_tiers(value: object) -> tuple[int, ...]:
    """Validate ``run.merge_tiers``: a list of tiers 2 and 3 only, each at most once."""
    where = "run.merge_tiers"
    if not isinstance(value, list) or not all(
        isinstance(tier, int) and not isinstance(tier, bool) for tier in value
    ):
        raise ConfigError(f"{where} must be a list of tiers")
    if 1 in value:
        raise ConfigError(
            f"{where} cannot name tier 1: a tier-1 change waits for the owner (decision 0017)"
        )
    if any(tier not in MERGEABLE_TIERS for tier in value) or len(set(value)) != len(value):
        raise ConfigError(f"{where} may name 2 and 3, each once")
    return tuple(sorted(value))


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
    if numbers["poll_seconds"] > numbers["review_wait_minutes"] * 60:
        raise ConfigError("run.poll_seconds must not be longer than run.review_wait_minutes")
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
    return Run(
        base=base,
        tool=tool,
        merge_tiers=_merge_tiers(table.get("merge_tiers", list(d.merge_tiers))),
        gates=gates,
        allowed_tools=allowed,
        **numbers,
    )
