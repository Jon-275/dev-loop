"""The scope of a push for ``devloop changes``: read the change with git, then select.

``docs``, ``selected`` or ``full`` (:mod:`devloop.selection`). In CI the change is the
merge ref's ``HEAD^1..HEAD`` and the rules are the base's; locally (``--local``) it is the
working tree against where it left ``--base``, judged by the working tree's rules, as a
preview. Every doubt is ``full`` with its reason, and a selection is ``selected`` only
when ``[checks]`` is set, the rules came from the base, and the event is a pull request.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from devloop.changes import decide, doc_tests
from devloop.config import Checks, Config
from devloop.git import git, is_merge_ref
from devloop.selection import Change, Doubt, Scope, select

UNRELATED = "imports none of the changed modules"
#: Why ``--merge`` with ``[checks]`` is not judged: the selection reads the working tree.
NO_SELECTION = (
    "--merge with a [checks] table: the test selection reads the working tree, not the "
    "merge, so the scope is not judged"
)


def changes_from(name_status: str) -> list[Change]:
    """Return the changes in ``git diff --name-status -z --no-renames`` output.

    Raises:
        Doubt: the list has a rename or copy, or ends part-way through an entry.

    """
    words = [word for word in name_status.split("\0") if word]
    found = []
    while words:
        status = words.pop(0)
        if status[:1] in ("R", "C"):
            raise Doubt("git reported a rename or copy: the change is read without renames")
        if not words:
            raise Doubt("git's list of changes ended part-way")
        found.append(Change(status[:1], words.pop(0)))
    return found


def _tracked(root: Path, *extra: str) -> list[str]:
    """Return every tracked path (and the untracked ones with ``extra`` options)."""
    return [p for p in git(root, "ls-files", "-z", *extra).split("\0") if p]


def for_pull_request(
    event: str, root: Path, config: Config, from_base: bool, rev: str | None = None
) -> Scope:
    """Return the scope of the pull request checked out at ``root`` (a merge ref).

    With ``rev`` it is that merge's, read as git objects; only without ``[checks]``.

    Raises:
        ValueError: ``rev`` with ``[checks]``, whose selection reads the working tree.

    """
    skills = (config.skills.project, *config.agents.skills_targets)
    if rev is not None and config.checks is not None:
        raise ValueError(NO_SELECTION)
    if config.checks is None:
        code, _ = decide(event, root, config.docs, skills, rev)
        if not code:
            return Scope("docs", "every changed file is a document")
        return Scope("full", "no [checks] table: every test runs on a code change")
    if event != "pull_request":
        return Scope("full", f"a {event or 'unnamed'} event runs every test")
    if not from_base:
        return Scope("full", "the rules are not the base's, so they cannot narrow the run")
    try:
        if not is_merge_ref(root):
            return Scope("full", "HEAD is not a pull request's merge ref")
        listed = git(root, "diff", "--name-status", "-z", "--no-renames", "HEAD^1", "HEAD")
        files = _tracked(root)
        tests = doc_tests(root, config.docs)
    except (OSError, subprocess.CalledProcessError) as error:
        return Scope("full", f"git could not read the change: {type(error).__name__}")
    return _select(listed, files, root, config, config.checks, tests)


def local(root: Path, base: str, config: Config) -> Scope:
    """Return the scope of the working tree against where it left ``base`` (a preview)."""
    if config.checks is None:
        return Scope("full", "no [checks] table: every test runs on a code change")
    try:
        start = git(root, "merge-base", base, "HEAD").strip()
        listed = git(root, "diff", "--name-status", "-z", "--no-renames", start)
        new = _tracked(root, "--others", "--exclude-standard")
        listed += "".join(f"A\0{path}\0" for path in new)
        files = _tracked(root) + new
        tests = doc_tests(root, config.docs)
    except (OSError, subprocess.CalledProcessError) as error:
        return Scope("full", f"git could not read the change: {type(error).__name__}")
    return _select(listed, files, root, config, config.checks, tests)


def _select(
    listed: str,
    files: Sequence[str],
    root: Path,
    config: Config,
    checks: Checks,
    tests: Sequence[str],
) -> Scope:
    """Select for git's list of changes; a list that cannot be read is ``full``."""
    try:
        changed = changes_from(listed)
    except Doubt as doubt:
        return Scope("full", str(doubt))
    skills = (config.skills.project, *config.agents.skills_targets)

    def read(path: str) -> str:
        """Return a file of the checkout as text."""
        return (root / path).read_text(encoding="utf-8")

    return select(changed, files, read, checks, config.docs, tests, skills)


def one_line(text: str) -> str:
    """Return ``text`` on one line of printable characters, safe as an Actions output."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def outputs(scope: Scope, doc_test_files: Sequence[str]) -> Mapping[str, str]:
    """Return the outputs a workflow reads; ``code`` and ``doc_tests`` keep their meaning."""
    return {
        "code": "false" if scope.kind == "docs" else "true",
        "doc_tests": " ".join(doc_test_files) if scope.kind == "docs" else "",
        "scope": scope.kind,
        "reason": one_line(scope.reason),
        "selected_count": str(len(scope.selected)),
        "total_count": str(scope.total),
    }


#: The characters Markdown reads as markup, escaped wherever a path may appear.
_MARKUP = re.compile(r"([\\`*_{}\[\]()<>#+!|~-])")


def markdown(text: str) -> str:
    """Return ``text`` on one line with every Markdown character escaped.

    GitHub also makes links of bare ``www.`` and ``scheme://`` text: both are broken up.
    """
    escaped = _MARKUP.sub(r"\\\1", one_line(text))
    return escaped.replace("www.", "www\\.").replace("://", ":\\/\\/")


def summary(scope: Scope, *, plain: bool = False) -> str:
    """Return the scope as Markdown: counts first, then every file and why.

    Paths and reasons are escaped: a file name cannot make a link or other markup.
    ``plain`` leaves them as they are, for a terminal.
    """
    show = one_line if plain else markdown
    if scope.kind != "selected":
        return f"Scope: {scope.kind}. {show(scope.reason)}.\n"
    always = dict(scope.always)
    selected, total = len(scope.selected), scope.total
    lines = [
        f"Scope: selected, {selected} of {total} test files ({show(scope.reason)}).",
        f"Not run here: {len(scope.deselected)} test file(s); all run in Full checks.",
        f"Coverage and the time budget: not judged (partial run: {selected} of {total} "
        "test files).",
        "",
        f"Selected ({selected}), of which {len(always)} always run:",
    ]
    lines += [
        f"- {show(path)}" + (f" (always: {show(always[path])})" if path in always else "")
        for path in scope.selected
    ]
    lines += ["", f"Deselected ({len(scope.deselected)}), each because it {UNRELATED}:"]
    lines += [f"- {show(path)}" for path in scope.deselected]
    return "\n".join(lines) + "\n"
