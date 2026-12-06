"""A pull request's merge, read as git objects: ``REV^1..REV``, never the working tree.

``devloop size``, ``changes`` and ``changelog check`` take ``--merge REV``, so a caller
can judge a pull request it fetched into a ref without checking it out (decision 0032).
The merge is the event's pull request's only when it has two parents and the second is
the payload's ``pull_request.head.sha``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from devloop.git import git, git_raw
from devloop.github import head_sha

#: The events whose pull request is judged; another that carries one is not judged.
PR_EVENTS = ("pull_request", "pull_request_target")
#: Why a payload with a pull request but no head commit leaves the merge unchecked.
NO_HEAD = (
    "the event names no pull request head commit, so the merge cannot be checked as this "
    "pull request's."
)


def merge_ref(rev: str) -> tuple[str, str]:
    """Return the merge ``rev``'s first parent (the base) and the merge itself."""
    return f"{rev}^1", rev


def is_revision(rev: str) -> bool:
    """Return whether ``rev`` may be given to git as a revision: not empty, not an option."""
    return bool(rev) and not rev.startswith("-")


def commits(root: Path, rev: str) -> list[str]:
    """Return ``rev``'s commit, then its parents' (git's ``rev-list --parents``)."""
    return git(root, "rev-list", "--parents", "-n", "1", "--end-of-options", rev).split()


def is_merge(root: Path, rev: str) -> bool:
    """Return whether ``rev`` has two parents, as GitHub's pull request merge ref does."""
    return len(commits(root, rev)) == 3


def not_this_merge(rev: str, found: Sequence[str], head: str) -> str:
    """Return why ``rev`` (``found``: it, then its parents) is not ``head``'s merge, or ""."""
    if len(found) != 3:
        return (
            f"{rev} is not a merge ref, so the pull request was not measured. Check out "
            "GitHub's merge ref for the pull request (actions/checkout does so on pull_request)."
        )
    if found[2] != head:
        return (
            f"{rev} is a merge, but not this pull request's: its second parent is "
            f"{found[2]}, the event's pull request head is {head[:64]}, so the pull "
            "request was not measured. Check out GitHub's merge ref for this pull request."
        )
    return ""


def payload_head(event_path: str | None) -> tuple[str, str]:
    """Return (the payload's pull request head commit, "") or ("", why there is none).

    A payload that is missing or cannot be read names no head: the merge is not judged.
    """
    head = head_sha(event_path)
    return (head, "") if head else ("", NO_HEAD)


def merge_doubt(root: Path, rev: str, event_path: str | None) -> str:
    """Return why ``rev`` is not the event's pull request's merge, or "" when it is."""
    head, doubt = payload_head(event_path)
    return doubt or not_this_merge(rev, commits(root, rev), head)


def tree_entries(root: Path, rev: str, folder: str = "") -> list[tuple[str, str, str]]:
    """Return (mode, type, path) for every entry of ``rev``'s tree, under ``folder`` if given.

    The whole tree is walked; folders themselves are not listed.
    """
    spec = ["--", f"{folder}/"] if folder else []
    out = git(root, "ls-tree", "-r", "-z", "--full-tree", "--end-of-options", rev, *spec)
    found = []
    for entry in out.split("\0"):
        if entry:
            meta, _, path = entry.partition("\t")
            mode, kind, _ = meta.split(" ", 2)
            found.append((mode, kind, path))
    return found


def blob_paths(root: Path, rev: str) -> list[str]:
    """Return the path of every file (blob) in ``rev``'s tree."""
    return [path for _, kind, path in tree_entries(root, rev) if kind == "blob"]


def blob_text(root: Path, rev: str, path: str, errors: str = "strict") -> str:
    """Return the text of ``path`` in ``rev``'s tree, decoded as UTF-8 with ``errors``."""
    return git_raw(root, "cat-file", "blob", f"{rev}:{path}").decode("utf-8", errors=errors)
