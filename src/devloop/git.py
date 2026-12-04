"""Small git helpers shared by the PR checks."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

#: A full commit id, SHA-1 or SHA-256. A shorter or longer run of hex digits can be a
#: branch's name.
FULL_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

#: A branch name devloop will ask GitHub about: what git itself allows in a branch's
#: name, and no more than 255 bytes. Checked before the name is put, percent-encoded,
#: in a URL.
_BAD_REF = re.compile(
    r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|^/|/$|^\.|/\.|\.$|\.lock$|\.lock/|^@$|^-|^HEAD$"
)


def ref_ok(ref: object) -> bool:
    """Return whether ``ref`` is a branch name as git allows one, in UTF-8."""
    if not isinstance(ref, str):
        return False
    try:
        size = len(ref.encode())
    except UnicodeError:  # stray bytes from the environment: not a name to ask about
        return False
    return 0 < size <= 255 and not _BAD_REF.search(ref)


def git(root: Path, *args: str) -> str:
    """Run git in ``root`` with no inherited ``GIT_*`` variables and return its output."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(
        ["git", "-C", str(root), *args], env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def is_merge_ref(root: Path) -> bool:
    """Return whether HEAD has two parents, as GitHub's pull request merge ref does.

    Its first parent is the base branch, so ``HEAD^1..HEAD`` is exactly the PR's change.
    """
    return len(git(root, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3


def file_at(root: Path, revision: str, path: str) -> str:
    """Return ``path``'s text at ``revision``, or ``""`` when it does not exist there."""
    try:
        return git(root, "show", f"{revision}:{path}")
    except subprocess.CalledProcessError:
        return ""
