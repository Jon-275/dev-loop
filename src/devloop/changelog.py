"""``devloop changelog``: check changelog fragments and build them into the changelog.

Each change adds one file, ``<changelog.dir>/<slug>.<section>.md``, instead of editing
the changelog, so open pull requests never edit the same lines. ``changelog.sections``
maps ``<section>`` to its ``###`` heading under ``## [Unreleased]``.

``check`` validates every fragment's name and section and that it is not empty. With
``rev`` (``--merge REV``) it reads the fragments from that commit's git objects, never
the working tree (decision 0032).
``build`` inserts each fragment's entries at the top of its section, in file name order,
and deletes it once every one of them is there; an entry already there is not inserted
again, so a second run changes nothing. A fragment may hold several entries.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path

from devloop.atomic import NotFlushed, replace_file
from devloop.config import Changelog
from devloop.git import git
from devloop.merge_rev import blob_text, is_merge, merge_ref, tree_entries

NOT_FRAGMENTS = frozenset({"README.md"})
NAME = re.compile(r"^(?P<slug>[a-z0-9][a-z0-9-]*)\.(?P<section>[a-z]+)\.md$")
UNRELEASED = "## [Unreleased]"


@dataclass(frozen=True)
class Fragment:
    """One changelog fragment: its file and the entry text it holds."""

    path: Path
    section: str
    text: str

    @property
    def entry(self) -> list[str]:
        """Return the fragment as list-item lines, adding ``- `` when the file omits it."""
        lines = _lines(self.text)
        if lines[0].startswith("- "):
            return [line.rstrip() for line in lines]
        return ["- " + lines[0].rstrip(), *[f"  {line}".rstrip() for line in lines[1:]]]

    @property
    def entries(self) -> list[tuple[str, ...]]:
        """Return the fragment's list items in order: one per top-level ``- `` line."""
        return list_items(self.entry)


def _lines(text: str) -> list[str]:
    """Return ``text``'s lines without the blank (or whitespace-only) lines around them."""
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _outside(text: str) -> bool:
    """Return whether a ``- `` fragment has a line in no entry: not blank, indented or ``- ``."""
    lines = _lines(text)
    return lines[0].startswith("- ") and any(
        line.strip() and not line.startswith((" ", "- ")) for line in lines[1:]
    )


def fragment_files(root: Path, log: Changelog) -> list[Path]:
    """Return the files in the fragment folder other than its README, sorted by name."""
    folder = root / log.dir
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.name not in NOT_FRAGMENTS)


def listed(
    root: Path, log: Changelog, rev: str | None = None
) -> list[tuple[str, bool, Callable[[], str]]]:
    """Return (name, is a symlink, reader) for each fragment folder file but its README.

    Sorted by name. With ``rev`` they are that commit's blobs (mode ``120000``: a symlink).
    """
    if rev is None:
        return [
            (path.name, path.is_symlink(), partial(path.read_text, encoding="utf-8"))
            for path in fragment_files(root, log)
        ]
    found = []
    for mode, kind, path in tree_entries(root, rev, log.dir):
        folder, _, name = path.rpartition("/")
        if kind == "blob" and folder == log.dir and name not in NOT_FRAGMENTS:
            found.append((name, mode == "120000", partial(blob_text, root, rev, path)))
    return sorted(found, key=lambda item: item[0])


def check(root: Path, log: Changelog, rev: str | None = None) -> list[str]:
    """Return one error per bad fragment name, unknown section, empty or stray line."""
    errors: list[str] = []
    for name, link, read in listed(root, log, rev):
        match = NAME.fullmatch(name)
        if link:  # a symlink could pull any file's text into the changelog
            errors.append(f"{name}: is a symlink; a fragment must be a file")
        elif match is None:
            errors.append(f"{name}: name must be <slug>.<section>.md (lower-case slug)")
        elif match["section"] not in log.sections:
            errors.append(
                f"{name}: unknown section {match['section']!r}; "
                f"use one of {', '.join(log.sections)}"
            )
        else:
            text = read()
            if not text.strip():
                errors.append(f"{name}: empty fragment")
            elif any(line.strip() == "-" for line in text.splitlines()):
                errors.append(f"{name}: a line holds only '-', an entry with no text")
            elif _outside(text):
                errors.append(f"{name}: a line is in no entry; indent it under its '- ' line")
    return errors


def load(root: Path, log: Changelog) -> list[Fragment]:
    """Return every fragment in file name order; raise ``ValueError`` if any is invalid."""
    errors = check(root, log)
    if errors:
        raise ValueError("; ".join(errors))
    fragments = []
    for path in fragment_files(root, log):
        section = path.name.split(".")[-2]
        fragments.append(Fragment(path, section, path.read_text(encoding="utf-8")))
    return fragments


def list_items(lines: Sequence[str]) -> list[tuple[str, ...]]:
    """Return the whole list items in ``lines``, in order: a ``- `` line and its indented lines.

    Blank lines inside an item belong to it; it ends at the next top-level ``- `` line
    or an unindented line such as a heading.
    """
    found: list[tuple[str, ...]] = []
    current: list[str] | None = None

    def close() -> None:
        """Record the item being read, without its trailing blank lines."""
        if current is not None:
            while current and current[-1] == "":
                current.pop()
            found.append(tuple(current))

    for line in lines:
        if line.startswith("- "):
            close()
            current = [line.rstrip()]
        elif current is not None and (line.startswith(" ") or not line.strip()):
            current.append(line.rstrip())
        elif current is not None:
            close()
            current = None
    close()
    return found


def entries_in(lines: Sequence[str]) -> set[tuple[str, ...]]:
    """Return the set of whole list items in ``lines`` (see ``list_items``)."""
    return set(list_items(lines))


def _unreleased(lines: Sequence[str]) -> tuple[int, int]:
    """Return the Unreleased block's (heading index, end index) in ``lines``."""
    if UNRELEASED not in lines:
        raise ValueError(f"the changelog has no {UNRELEASED!r} heading")
    start = list(lines).index(UNRELEASED)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def _section(lines: Sequence[str], heading: str) -> tuple[int, int] | None:
    """Return the (first body line, end) of ``heading`` in Unreleased, or None."""
    start, end = _unreleased(lines)
    try:
        at = list(lines).index(heading, start, end) + 1
    except ValueError:
        return None
    return at, next((i for i in range(at, end) if lines[i].startswith("### ")), end)


def present(text: str, fragment: Fragment, log: Changelog) -> bool:
    """Return whether every one of ``fragment``'s entries is whole in its Unreleased section."""
    lines = text.splitlines()
    span = _section(lines, f"### {log.sections[fragment.section]}")
    if span is None:
        return False
    known = entries_in(lines[span[0] : span[1]])
    entries = fragment.entries
    return bool(entries) and all(entry in known for entry in entries)


def insert(text: str, fragments: Sequence[Fragment], log: Changelog) -> str:
    """Return ``text`` with each fragment at the top of its Unreleased section."""
    lines = text.splitlines()
    _unreleased(lines)
    for section, title in log.sections.items():
        entries = [entry for f in fragments if f.section == section for entry in f.entries]
        heading = f"### {title}"
        span = _section(lines, heading)
        if span is None:
            if entries:
                raise ValueError(f"the Unreleased block has no {heading!r} heading")
            continue
        at, stop = span
        # Whole entries only: "- Fix parsing" is new beside "- Fix parsing for JSON",
        # and two identical fragments in one build insert one entry.
        known = entries_in(lines[at:stop])
        new = []
        for entry in entries:
            if entry not in known:
                known.add(entry)
                new.append(entry)
        if not new:
            continue
        added = [line for entry in new for line in entry]
        first = next((i for i in range(at, stop) if lines[i].startswith("- ")), None)
        if first is None:  # an empty section: after any intro, before the blank lines
            first = stop
            while first > at and lines[first - 1] == "":
                first -= 1
            added = ["", *added, ""] if first == stop < len(lines) else ["", *added]
        lines[first:first] = added
    return "\n".join(lines) + "\n"


def build(root: Path, log: Changelog, dry_run: bool = False) -> str:
    """Insert the fragments into the changelog and delete them; return the result.

    With ``dry_run`` nothing is written or deleted. The changelog is replaced whole; a
    fragment is deleted only once it is in place.
    """
    target = root / log.file
    current = target.read_text(encoding="utf-8")
    fragments = load(root, log)
    if not fragments:
        return current
    result = insert(current, fragments, log)
    if not dry_run:
        if result != current:
            try:
                replace_file(target, result)
            except NotFlushed as error:  # the changelog is in place
                print(f"warning: {error}", file=sys.stderr)
        for fragment in fragments:  # only a fragment whose entry landed is deleted
            if present(result, fragment, log):
                fragment.path.unlink()
    return result


def is_fragment(path: str, log: Changelog) -> bool:
    """Return whether ``path`` is a validly named fragment directly in the fragment folder."""
    folder, _, name = path.rpartition("/")
    match = NAME.fullmatch(name)
    return folder == log.dir and match is not None and match["section"] in log.sections


def needs_entry(changed: Sequence[tuple[str, str]], log: Changelog) -> bool:
    """Return whether ``changed`` touches code but adds no fragment or changelog edit.

    ``changed`` holds (git status letter, path) pairs. Only an added or modified valid
    fragment, or an edit to the changelog, counts as an entry.
    """
    if any(
        status in "ACMR" and (path == log.file or is_fragment(path, log))
        for status, path in changed
    ):
        return False
    return any(fnmatchcase(path, pattern) for _, path in changed for pattern in log.code)


def changed_files(root: Path, rev: str = "HEAD") -> list[tuple[str, str]] | None:
    """Return the PR's (status, path) pairs, or None when ``rev`` is not a merge ref."""
    if not is_merge(root, rev):
        return None
    out = git(root, "diff", "--name-status", "--diff-filter=ACMRD", *merge_ref(rev))
    return [(f[0][0], f[-1]) for f in (line.split("\t") for line in out.splitlines())]
