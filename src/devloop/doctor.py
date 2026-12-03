"""``devloop doctor``: check a project is set up and nothing has drifted from its sources."""

from __future__ import annotations

import re
from pathlib import Path

from devloop import __version__
from devloop.agents_md import AGENTS_FILE, BlockError, missing_sections, parse_blocks
from devloop.config import CONFIG_FILE, Config, ConfigError, load_config
from devloop.council import problems as council_problems
from devloop.pins import problems as pin_problems
from devloop.sync import CLAUDE_FILE, CLAUDE_IMPORT, GEMINI_SETTINGS, SyncError, plan
from devloop.tools import TOOLS

#: ``framework.version`` as it is written: a minor version, two numbers such as ``0.13``.
_MINOR_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
#: The most characters of a malformed ``framework.version`` that a problem shows.
_SHOWN = 40


def _version_problem(config: Config) -> str | None:
    """Report a pin that is not a minor version, or is not the installed one.

    The form is judged first, on the whole value, and a malformed value is never compared.
    It is shown escaped and cut, since it is text from the project's file.
    """
    installed = ".".join(__version__.split(".")[:2])
    version = config.framework.version
    if not _MINOR_VERSION.fullmatch(version):
        shown = repr(version[:_SHOWN])
        if len(version) > _SHOWN:
            shown += f" (the first {_SHOWN} of {len(version)} characters)"
        return (
            f"{CONFIG_FILE}: framework.version is {shown}; write the first two numbers of "
            f'the devloop version, "{installed}" for the one installed'
        )
    if version != installed:
        return (
            f"{CONFIG_FILE}: framework.version is {config.framework.version} but devloop "
            f"{installed} is installed; install that version or upgrade the project"
        )
    return None


def _agents_md_problems(root: Path) -> list[str]:
    """Report a missing AGENTS.md, malformed markers or missing project sections."""
    path = root / AGENTS_FILE
    if not path.is_file():
        return [f"{AGENTS_FILE} is missing; run `devloop sync`"]
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [f"{AGENTS_FILE} is not UTF-8 text"]
    try:
        parse_blocks(text)
    except BlockError as exc:
        return [f"{AGENTS_FILE}: {exc}"]
    return [f"{AGENTS_FILE}: required section {s!r} is missing" for s in missing_sections(text)]


def _tool_problems(config: Config) -> list[str]:
    """Report a configured tool that no rendered skills folder serves."""
    problems = []
    for name in config.agents.tools:
        tool = TOOLS[name]
        if not set(tool.skills_dirs) & set(config.agents.skills_targets):
            problems.append(
                f"{tool.title} reads skills only from {', '.join(tool.skills_dirs)}; "
                "add one to agents.skills_targets"
            )
    return problems


def _sync_problems(root: Path, config: Config) -> list[str]:
    """Report every file whose rendered content differs from its source.

    A layout sync refuses (a link that leads where it does not write, a file it does not
    manage) is reported in sync's own words, never as drift to be synced away.
    """
    try:
        changes = plan(root, config)
    except SyncError as exc:
        return [str(exc)]
    labels = {
        CLAUDE_FILE: f"{CLAUDE_FILE} does not import {CLAUDE_IMPORT}",
        GEMINI_SETTINGS: f"{GEMINI_SETTINGS} does not load {AGENTS_FILE}",
    }
    return [
        f"drift: {c.path} would be {c.action}d by `devloop sync`"
        + (f" ({labels[c.path]})" if c.path in labels else "")
        for c in changes
    ]


def diagnose(root: Path) -> list[str]:
    """Return every problem found in the project at ``root``; empty means healthy."""
    try:
        config = load_config(root / CONFIG_FILE)
    except ConfigError as exc:
        return [str(exc)]
    problems = [p for p in [_version_problem(config)] if p]
    problems += pin_problems(root, config.framework.version)
    problems += _agents_md_problems(root)
    problems += _tool_problems(config)
    problems += _sync_problems(root, config)
    problems += council_problems(root, config)
    return problems
