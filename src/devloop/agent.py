"""The ``Agent: <tool>/<model>`` commit trailer: which coding agent wrote a commit.

A project opts in through ``agents.commit_attribution = true``. The installed
``commit-msg`` hook then adds a trailer for a valid ``DEVLOOP_AGENT`` value, and
``devloop metrics`` can report figures by authoring tool. The hook preserves any
existing trailer and never blocks a commit.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from pathlib import Path

from devloop import atomic, git
from devloop.config import CONFIG_FILE, ConfigError, load_config
from devloop.pr_open import PRE_COMMIT_MARKER

TRAILER = "Agent"
#: ``tool/model``: a tool name, a slash, and a model name (letters, digits, ``._:-``).
AGENT = re.compile(r"[a-z][a-z0-9-]{0,39}/[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
#: The trailer in a commit message: the last ``Agent:`` line of its trailer block.
_LINE = re.compile(rf"^{TRAILER}:[ \t]*(\S+)[ \t]*$", re.MULTILINE)
HOOK_MARKER = "# devloop commit-msg agent trailer"
Runner = Callable[..., subprocess.CompletedProcess[str]]


class GitSilent(Exception):
    """A git command did not answer within :data:`devloop.git.LOCAL_TIMEOUT`."""


def _git(run: Runner, *args: str) -> subprocess.CompletedProcess[str]:
    """Run ``git args`` with the local time limit, read now; one that hangs is ``GitSilent``."""
    seconds = git.LOCAL_TIMEOUT
    try:
        return run(["git", *args], capture_output=True, text=True, check=False, timeout=seconds)
    except subprocess.TimeoutExpired:
        raise GitSilent(f"git {args[0]} did not answer within {seconds:g}s") from None


def agent_of(message: str) -> str | None:
    """Return the tool of a commit message's ``Agent:`` trailer (``codex``), or ``None``.

    Only the message's last paragraph is read, where git keeps trailers, and only a
    valid ``tool/model`` value counts.
    """
    last = message.strip().split("\n\n")[-1] if message.strip() else ""
    found = [m.group(1) for m in _LINE.finditer(last) if AGENT.fullmatch(m.group(1))]
    return found[-1].split("/", 1)[0] if found else None


def add_trailer(path: Path, agent: str, run: Runner = subprocess.run) -> bool:
    """Add ``Agent: agent`` to the commit message at ``path``; return whether it was added.

    Nothing is added for an invalid value or a message with any ``Agent:`` trailer, valid
    or not; the result says whether the file really changed. A git that does not answer
    in time is ``GitSilent``.
    """
    before = path.read_text(encoding="utf-8")
    if not AGENT.fullmatch(agent) or _LINE.search(before.strip().split("\n\n")[-1]):
        return False
    done = _git(
        run,
        "interpret-trailers",
        "--in-place",
        "--if-exists",
        "doNothing",
        "--trailer",
        f"{TRAILER}: {agent}",
        str(path),
    )
    return done.returncode == 0 and path.read_text(encoding="utf-8") != before


def install(run: Runner = subprocess.run) -> int:
    """Install the trailer hook as this clone's ``commit-msg`` hook; 2 when it cannot.

    A ``commit-msg`` hook written by pre-commit keeps its place and this one becomes
    ``commit-msg.legacy``, which pre-commit runs first; any other hook is never replaced.
    The hook is written whole and executable, or not at all: a hook in place that cannot
    be read, or a write that fails, keeps the old hook and is 2; one whose folder could
    not be flushed is in place, with a warning.
    """
    try:
        found = _git(run, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    except GitSilent as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if found.returncode != 0 or not found.stdout.strip():
        print("error: not in a git repository", file=sys.stderr)
        return 2
    hooks = Path(found.stdout.strip())
    target = hooks / "commit-msg"
    if target.exists():
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
            if PRE_COMMIT_MARKER in text:
                target = hooks / "commit-msg.legacy"  # pre-commit runs it first
                legacy = target.exists()
                text = target.read_text(encoding="utf-8", errors="replace") if legacy else ""
        except OSError as error:
            print(f"error: could not read {target}: {error.strerror or error}", file=sys.stderr)
            return 2
        if text and HOOK_MARKER not in text:
            print(
                f"error: {target} is another commit-msg hook; not replacing it. Call "
                '`devloop agent --commit-msg "$1"` from it.',
                file=sys.stderr,
            )
            return 2
    hook = resources.files("devloop").joinpath("templates", "hooks", "commit-msg")
    try:
        hooks.mkdir(parents=True, exist_ok=True)
        atomic.replace_file(target, hook.read_text(encoding="utf-8"), mode=0o755)
    except atomic.NotFlushed as error:
        print(f"warning: {error}", file=sys.stderr)
    except OSError as error:
        print(f"error: could not write {target}: {error.strerror or error}", file=sys.stderr)
        return 2
    print(f"installed the Agent trailer hook at {target}")
    return 0


def _shown(text: str) -> str:
    """Return ``text`` with every control and format character escaped, on one line.

    A config error can quote the project's file (a quoted section name holds any escape),
    so nothing in it may move the cursor, clear the screen or reverse the text.
    """
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in text)


def main(argv: Sequence[str], env: Mapping[str, str] | None = None) -> int:
    """Run ``devloop agent``: add the trailer to a message, or install the hook.

    The project's ``devloop.toml`` is read at the top of the clone git names for the
    current folder (in a hook, the clone being committed in). Adding the trailer never
    blocks a commit: every outcome is 0, and one with no trailer says why.
    """
    parser = argparse.ArgumentParser(prog="devloop agent", description=__doc__)
    parser.add_argument("--commit-msg", type=Path, help="the commit message file git passes")
    parser.add_argument("--install", action="store_true", help="install the commit-msg hook")
    args = parser.parse_args(list(argv))
    if args.install:
        return install()
    if args.commit_msg is None:
        parser.error("give --commit-msg FILE or --install")
    agent = (os.environ if env is None else env).get("DEVLOOP_AGENT", "").strip()
    if agent and not AGENT.fullmatch(agent):
        print(
            f"devloop agent: DEVLOOP_AGENT={agent!r} is not tool/model; no trailer added",
            file=sys.stderr,
        )
    elif agent:
        try:
            top = _git(subprocess.run, "rev-parse", "--show-toplevel")
            if top.returncode != 0 or not top.stdout.strip():
                print("devloop agent: no trailer added (not in a git repository)", file=sys.stderr)
                return 0
            config = Path(top.stdout.strip()) / CONFIG_FILE
            if config.is_file() and load_config(config).agents.commit_attribution:
                add_trailer(args.commit_msg, agent)
        except GitSilent as error:
            print(f"devloop agent: no trailer added ({error})", file=sys.stderr)
        except (ConfigError, OSError, UnicodeError, subprocess.SubprocessError) as error:
            why = _shown(str(error)) if isinstance(error, ConfigError) else type(error).__name__
            print(f"devloop agent: no trailer added ({why})", file=sys.stderr)
    return 0  # the hook never blocks a commit
