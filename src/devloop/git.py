"""Small git helpers shared by the PR checks.

Every git call here is bounded: one that does not answer within its time is stopped and
raised as :class:`GitTimeout`, never returned as an empty answer.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from devloop import stops

#: How long a local git read may take: far above a slow read of a large repository, far
#: below any job's limit. It bounds a git that hangs (a held lock, a prompt), not speed.
LOCAL_TIMEOUT = 60.0
#: How long a git call that asks a remote may take: devloop's own limit on GitHub's
#: failures (decision 0012).
NETWORK_TIMEOUT = 120.0

#: A full commit id, SHA-1 or SHA-256. A shorter or longer run of hex digits can be a
#: branch's name.
FULL_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

#: The empty tree of each object format. Diffs and merges read their attributes from it,
#: so no ``.gitattributes`` (the pull request's, the base's or the working tree's) changes
#: what they show: ``* -diff`` once made every file binary and counted 0 lines.
EMPTY_TREES = {
    "sha1": "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    "sha256": "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}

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


#: git's global options whose value is the next argument, never the command.
_TAKES_VALUE = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--attr-source"}
)


#: git commands named with their subcommand (``worktree add``): the command alone says
#: too little.
_WITH_SUBCOMMAND = frozenset({"worktree"})


def _verb(args: Sequence[str]) -> str:
    """Return the git command in ``args``, or ``"git"`` when there is none.

    It is the first argument that is neither an option nor a global option's value, with
    its subcommand for the commands of :data:`_WITH_SUBCOMMAND`.
    """
    skip = False
    for index, arg in enumerate(args):
        if skip:
            skip = False
        elif arg in _TAKES_VALUE:
            skip = True
        elif not arg.startswith("-"):
            rest = args[index + 1 : index + 2]
            if arg in _WITH_SUBCOMMAND and rest and not rest[0].startswith("-"):
                return f"{arg} {rest[0]}"
            return arg
    return "git"


class GitTimeout(TimeoutError):
    """Git did not answer within its time and was stopped.

    It is an ``OSError`` ("git could not be run"), never a ``CalledProcessError``,
    which callers read as an answer. The message names only the git command and the
    seconds: never a path, a revision or anything git printed.
    """

    def __init__(self, args: Sequence[str], seconds: float) -> None:
        """Say which git command (from ``args``) did not answer within ``seconds``."""
        super().__init__(f"git {_verb(args)} did not answer within {seconds:g}s")


def git(
    root: Path,
    *args: str,
    timeout: float | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> str:
    """Run git in ``root`` with no inherited ``GIT_*`` variables and return its output.

    ``extra_env`` is added after the inherited ``GIT_*`` variables are removed. The call
    is stopped after ``timeout`` seconds (default :data:`LOCAL_TIMEOUT`, read at call
    time); a timeout is never an empty answer.

    Raises:
        GitTimeout: git did not answer in time.
        subprocess.CalledProcessError: git failed.

    """
    seconds = LOCAL_TIMEOUT if timeout is None else timeout
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(extra_env or {})
    try:
        done = stops.run(
            ["git", "-C", str(root), *args],
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=seconds,
        )
    except subprocess.TimeoutExpired:
        raise GitTimeout(args, seconds) from None
    return done.stdout


class UnknownObjectFormat(ValueError):
    """The repository's object format is not one devloop knows the empty tree of."""

    def __init__(self, form: str) -> None:
        """Name the format git gave (at most 40 characters of it)."""
        super().__init__(f"unknown object format {form[:40]!r}")


def empty_tree(root: Path) -> str:
    """Return the empty tree's id in the object format of the repository at ``root``.

    The format is read every time, never assumed: there is no SHA-1 default.

    Raises:
        UnknownObjectFormat: the format is not in :data:`EMPTY_TREES`.
        GitTimeout: git did not answer in time.
        subprocess.CalledProcessError: git failed (for example, ``root`` is no repository).

    """
    form = git(root, "rev-parse", "--show-object-format").strip()
    if form not in EMPTY_TREES:
        raise UnknownObjectFormat(form)
    return EMPTY_TREES[form]


def git_raw(root: Path, *args: str) -> bytes:
    """Run git in ``root`` as :func:`git` does and return its output as bytes, undecoded.

    For output that need not be text, such as a binary file's diff. git's standard error
    is decoded (bad bytes replaced) so :func:`failure` can name it.

    Raises:
        GitTimeout: git did not answer within :data:`LOCAL_TIMEOUT`, read at call time.
        subprocess.CalledProcessError: git failed.

    """
    seconds = LOCAL_TIMEOUT
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    try:
        done = stops.run(
            ["git", "-C", str(root), *args],
            env=env,
            check=False,
            capture_output=True,
            timeout=seconds,
        )
    except subprocess.TimeoutExpired:
        raise GitTimeout(args, seconds) from None
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace")
        raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, said)
    return done.stdout


#: The most of git's own words a failure's reason keeps.
_SAID = 200


def failure(error: OSError | ValueError | subprocess.CalledProcessError) -> str:
    """Say in one line why a git read failed, for a check that could not judge.

    A timeout says which command and how long; a failed command, which command, its
    exit code and git's reason from standard error (at most 200 characters): its last
    ``fatal:`` or ``error:`` line, else its first line that is not a ``hint:`` (git
    writes advice, such as the grafts deprecation, before its reason); output that is
    not UTF-8 (git's file names or error text), so. Never the command line, which holds
    the root and the revisions.
    """
    if isinstance(error, subprocess.CalledProcessError):
        argv = error.cmd if isinstance(error.cmd, list) else []
        said = error.stderr if isinstance(error.stderr, str) else ""
        # Matched at the start of the raw line: an indented one is a path git lists.
        raw = [line for line in said.splitlines() if line.strip()]
        lines = [line for line in raw if not line.startswith("hint:")]
        reasons = [line for line in lines if line.startswith(("fatal:", "error:"))]
        first = (reasons[-1] if reasons else next(iter(lines), "")).strip()
        reason = f"git {_verb([str(a) for a in argv[1:]])} exited {error.returncode}"
        return f"{reason}: {first[:_SAID]}" if first else reason
    if isinstance(error, UnicodeDecodeError):
        return "git's output is not UTF-8 text: a file name, or git's own error text"
    if isinstance(error, GitTimeout):
        return str(error)
    if isinstance(error, OSError):
        return f"git could not be run: {error.strerror or error}"
    return f"git's output could not be read: {error}"


def stops_at_head(root: Path) -> bool:
    """Return whether the clone is shallow and stops at HEAD, so HEAD's parents are not there.

    git then shows HEAD with no parents: one that is a merge cannot be told from one
    that is not.
    """
    if git(root, "rev-parse", "--is-shallow-repository").strip() != "true":
        return False
    shallow = Path(git(root, "rev-parse", "--git-path", "shallow").strip())
    head = git(root, "rev-parse", "HEAD").strip()
    cut = (shallow if shallow.is_absolute() else root / shallow).read_text(encoding="utf-8")
    return head in cut.split()


def is_merge_ref(root: Path) -> bool:
    """Return whether HEAD has two parents, as GitHub's pull request merge ref does.

    Its first parent is the base branch, so ``HEAD^1..HEAD`` is exactly the PR's change.
    """
    return len(git(root, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3


def file_at(root: Path, revision: str, path: str) -> str:
    """Return ``path``'s text at ``revision``, or ``""`` when it does not exist there.

    A git that does not answer raises :class:`GitTimeout`: it never reads as "absent".
    """
    try:
        return git(root, "show", f"{revision}:{path}")
    except subprocess.CalledProcessError:
        return ""
