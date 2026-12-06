"""``devloop changes``: tell CI whether a pull request changes only documentation.

It writes two outputs for GitHub Actions:

- ``code``: ``false`` only when the event is a pull request (``pull_request`` or
  ``pull_request_target``) and every file it changes matches ``docs.files``. Any doubt
  (another event, a head that is not a merge ref, a git error, an empty diff) gives
  ``true``, so every check runs.
- ``doc_tests``: the test files matching ``docs.tests`` that mention a ``.md`` file. A
  docs-only run still runs them, because they read documents.

No control file to the merge gate's built-in rules is documentation, whatever
``docs.files`` says (:func:`devloop.gate.rules.is_control`: any hidden file or folder in
any folder, ``.github/`` in any case, ``devloop.toml``, agent instructions and tool
settings), and neither is anything in a skills folder. So a workflow, skill, settings or
configuration change always runs every check.

The change is HEAD's merge, or with ``rev`` (``--merge REV``) that merge, read only as
git objects: the working tree is not read (decision 0032).
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from pathlib import Path

from devloop.config import Docs
from devloop.gate.rules import is_control
from devloop.git import git
from devloop.merge_rev import PR_EVENTS, blob_paths, blob_text, is_merge, merge_ref


def is_document(path: str, docs: Docs, code_dirs: Sequence[str] = ()) -> bool:
    """Return whether ``path`` is documentation (case-insensitive match on ``docs.files``).

    A control file to the merge gate (its built-in rules, the same ones test selection
    follows) and anything under ``code_dirs`` (the skills folders) are never documentation.
    """
    if is_control(path):
        return False
    if any(path.startswith(f"{folder}/") for folder in code_dirs):
        return False
    return any(fnmatchcase(path.lower(), pattern.lower()) for pattern in docs.files)


def docs_only(paths: Iterable[str], docs: Docs, code_dirs: Sequence[str] = ()) -> bool:
    """Return whether ``paths`` is non-empty and every path in it is documentation."""
    changed = list(paths)
    return bool(changed) and all(is_document(path, docs, code_dirs) for path in changed)


def doc_tests(root: Path, docs: Docs, rev: str | None = None) -> list[str]:
    """Return, sorted, every tracked test file matching ``docs.tests`` that mentions ``.md``.

    With ``rev`` the files are ``rev``'s blobs, not the working tree's.
    """
    names = git(root, "ls-files", "-z").split("\0") if rev is None else blob_paths(root, rev)
    found = []
    for rel in sorted(names):
        if rel and any(fnmatchcase(rel, pattern) for pattern in docs.tests):
            if rev is None:
                text = (root / rel).read_text(encoding="utf-8", errors="replace")
            else:
                text = blob_text(root, rev, rel, errors="replace")
            if ".md" in text:
                found.append(rel)
    return found


def decide(
    event: str, root: Path, docs: Docs, code_dirs: Sequence[str] = (), rev: str | None = None
) -> tuple[bool, list[str]]:
    """Return (code changed, changed files) for ``event`` on HEAD's merge, or ``rev``'s.

    Every doubt is "code changed". With ``rev`` a git error is raised, not swallowed.
    """
    if event not in PR_EVENTS:
        return True, []
    merge = rev or "HEAD"
    try:
        if not is_merge(root, merge):
            return True, []
        names = git(root, "diff", "--name-only", "-z", "--no-renames", *merge_ref(merge))
    except (OSError, subprocess.CalledProcessError):
        if rev is not None:
            raise
        return True, []
    files = [name for name in names.split("\0") if name]
    return not docs_only(files, docs, code_dirs), files
