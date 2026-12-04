"""``devloop sync``: render skills and adapters from one source into every tool's location.

The desired state is computed in full before anything is written, so a refused sync
changes nothing. Sync replaces and deletes only its own files: the adapters, the rendered
copies its manifest lists, and whatever else is in a rendered skill's folder, which is
sync's. A skill the project keeps by hand in a target is never lost.

A checked-out branch chooses the project's links and its manifest, so neither says where
sync may write: no write or delete goes through a linked folder to somewhere else
(:func:`_refuse_links`), and an adapter that is itself a link is written through only to
a file inside the project (:func:`_link_target`).

Each file is replaced in one step, and the manifest lists every rendered file on disk at
every moment, so a sync that is stopped part-way is finished by the next one.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from devloop.agents_md import AGENTS_FILE, BlockError, apply_blocks, render_template
from devloop.config import Config
from devloop.hook import claude as claude_settings
from devloop.hook.settings import SETTINGS
from devloop.skills import Skill, SkillError, framework_skills, is_junk, load_skills

MANIFEST = ".devloop/manifest.json"
#: Keeps agents' hand-off notes (``.devloop/notes/``, never committed) out of git, from a
#: file devloop owns, so the project's own ``.gitignore`` is never edited.
IGNORE = ".devloop/.gitignore"
#: Where a file is written before it takes its place. The folder is devloop's own, so
#: whatever is in it was left by a stopped sync and is removed by the next one, and no
#: file of the project can be taken for a temporary one, whatever its name.
TEMPORARY_DIR = ".devloop/tmp"
#: Held while a sync changes the project, so two syncs never run over each other.
LOCK = ".devloop/sync.lock"
#: ``IGNORE``'s lines: the hand-off notes, and devloop's own working files, the record
#: a stopped ``devloop upgrade`` leaves (``devloop.upgrade_record.RECORD``) included.
IGNORED = b"notes/\ntmp/\nsync.lock\nupgrade.json\n"
CLAUDE_FILE = "CLAUDE.md"
CLAUDE_IMPORT = "@AGENTS.md"
GEMINI_SETTINGS = ".gemini/settings.json"
#: Claude Code's project settings, where ``[agents.permissions]`` is rendered.
CLAUDE_SETTINGS = SETTINGS
#: The files a tool reads its instructions from. A project may keep one as a link.
ADAPTERS = (AGENTS_FILE, CLAUDE_FILE, GEMINI_SETTINGS, CLAUDE_SETTINGS)

Action = Literal["create", "update", "delete"]


class SyncError(ValueError):
    """Raised when the sources are invalid or a sync would overwrite unmanaged files."""


@dataclass(frozen=True)
class Change:
    """One file that sync creates, rewrites or deletes."""

    path: str
    action: Action


def _read(root: Path, rel: str) -> bytes | None:
    """Return the bytes of ``root/rel``, or None if it does not exist."""
    path = root / rel
    return path.read_bytes() if path.is_file() else None


def _skills(root: Path, config: Config) -> dict[str, Skill]:
    """Return the framework skills the config includes plus the project's own skills."""
    project_dir = PurePosixPath(config.skills.project)
    for target in config.agents.skills_targets:
        tpath = PurePosixPath(target)
        if project_dir == tpath or tpath in project_dir.parents or project_dir in tpath.parents:
            raise SyncError(f"skills.project {project_dir} overlaps skills target {target}")
    try:
        shipped = framework_skills()
        project = load_skills(root / config.skills.project)
    except SkillError as exc:
        raise SyncError(str(exc)) from exc
    chosen: dict[str, Skill] = {}
    for name in config.skills.include:
        if name not in shipped:
            raise SyncError(f"skills.include: unknown framework skill {name!r}")
        chosen[name] = shipped[name]
    for name, skill in project.items():
        if name in shipped:
            raise SyncError(f"skill {name!r} is both a framework and a project skill; rename it")
        chosen[name] = skill
    return chosen


def _claude_md(current: bytes | None) -> bytes:
    """Return CLAUDE.md with the ``@AGENTS.md`` import, keeping any existing text."""
    if current is None:
        return f"{CLAUDE_IMPORT}\n".encode()
    text = current.decode("utf-8")
    if any(line.strip() == CLAUDE_IMPORT for line in text.splitlines()):
        return current
    return f"{CLAUDE_IMPORT}\n\n{text}".encode()


def _gemini_settings(current: bytes | None) -> bytes:
    """Return Gemini CLI settings whose ``context.fileName`` loads AGENTS.md.

    Other settings are kept, and a file that already loads AGENTS.md is returned as is.
    """
    try:
        data = json.loads(current) if current is not None else {}
    except json.JSONDecodeError as exc:
        raise SyncError(f"{GEMINI_SETTINGS} is not valid JSON: {exc}") from exc
    context = data.get("context", {}) if isinstance(data, dict) else None
    if not isinstance(data, dict) or not isinstance(context, dict):
        raise SyncError(f"{GEMINI_SETTINGS} must be an object with an object 'context'")
    names = context.get("fileName", ["GEMINI.md"])
    names = [names] if isinstance(names, str) else names
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise SyncError(f"{GEMINI_SETTINGS}: context.fileName must be a string or list")
    if AGENTS_FILE in names and current is not None:
        return current
    if AGENTS_FILE not in names:
        names = [AGENTS_FILE, *names]
    data["context"] = {**context, "fileName": names}
    return (json.dumps(data, indent=2) + "\n").encode()


def _permissions(root: Path, config: Config) -> tuple[dict[str, bytes], set[str]]:
    """Return Claude Code's settings with ``[agents.permissions]`` merged in, and its record.

    The merge never weakens a setting the project has (:mod:`devloop.hook.claude`). The
    record of the entries devloop added is deleted once there are no permissions.
    """
    if (root / CLAUDE_SETTINGS).is_symlink():  # the file it leads to may be the agent's
        raise SyncError(f"{CLAUDE_SETTINGS} is a link; make it a file and sync again")
    # Without Claude Code selected, only devloop's own entries are taken out.
    permissions = config.agents.permissions if "claude" in config.agents.tools else None
    try:
        record = claude_settings.read_record(_read(root, claude_settings.RECORD))
        content, added = claude_settings.render(_read(root, CLAUDE_SETTINGS), permissions, record)
    except claude_settings.SettingsError as exc:
        raise SyncError(str(exc)) from exc
    files = {} if content is None else {CLAUDE_SETTINGS: content}
    if permissions is not None:
        files[claude_settings.RECORD] = claude_settings.write_record(added)
        return files, set()
    return files, {claude_settings.RECORD} if (root / claude_settings.RECORD).is_file() else set()


def _agents_md(root: Path, config: Config) -> bytes:
    """Return AGENTS.md with current managed blocks (the starter document if absent)."""
    blocks, starter = render_template(config)
    current = _read(root, AGENTS_FILE)
    if current is None:
        return starter.encode()
    try:
        return apply_blocks(current.decode("utf-8"), blocks).encode()
    except BlockError as exc:
        raise SyncError(f"{AGENTS_FILE}: {exc}") from exc


def _manifest(root: Path, targets: tuple[str, ...]) -> set[str]:
    """Return the rendered skill files the previous sync recorded.

    Sync deletes what the manifest lists, so every entry must be a relative path inside a
    configured skills target; anything else is an error, never a deletion.
    """
    current = _read(root, MANIFEST)
    if current is None:
        return set()
    try:
        paths = json.loads(current)["files"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise SyncError(f"{MANIFEST} is unreadable; delete it and sync again: {exc}") from exc
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise SyncError(f"{MANIFEST}: 'files' must be a list of paths")
    for path in paths:
        pure = PurePosixPath(path)
        inside = not pure.is_absolute() and ".." not in pure.parts and "\\" not in path
        if not inside or not any(t in pure.parents for t in map(PurePosixPath, targets)):
            raise SyncError(
                f"{MANIFEST} lists {path!r}, which is not inside a skills target; "
                "remove that entry (and delete any folder of a target you dropped)"
            )
    return set(paths)


def _same(a: bytes, b: bytes) -> bool:
    """Return whether two files match, ignoring CRLF versus LF line endings."""
    return a == b or a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n")


def desired(root: Path, config: Config) -> tuple[dict[str, bytes], set[str]]:
    """Return every file sync owns with its content, and the paths to delete."""
    skills = _skills(root, config)
    skill_dirs = [f"{t}/{n}" for t in config.agents.skills_targets for n in skills]
    rendered: dict[str, bytes] = {}
    for target in config.agents.skills_targets:
        for name, skill in skills.items():
            for rel, content in skill.files.items():
                rendered[f"{target}/{name}/{rel}"] = content
    previous = _manifest(root, config.agents.skills_targets)
    tools = config.agents.tools
    # Permissions are Claude Code's settings only while there are some, or a record of them.
    permissions = ("claude" in tools and config.agents.permissions is not None) or (
        root / claude_settings.RECORD
    ).is_file()
    adapters = {AGENTS_FILE} | {
        adapter
        for tool, adapter in (("claude", CLAUDE_FILE), ("gemini", GEMINI_SETTINGS))
        if tool in tools
    }
    adapters |= {CLAUDE_SETTINGS} if permissions else set()
    _refuse_links(root, config, set(rendered) | previous, adapters)
    # Only now is an adapter read or a skill folder walked: the links are judged first.
    files: dict[str, bytes] = {AGENTS_FILE: _agents_md(root, config)}
    if "claude" in config.agents.tools:
        files[CLAUDE_FILE] = _claude_md(_read(root, CLAUDE_FILE))
    if "gemini" in config.agents.tools:
        files[GEMINI_SETTINGS] = _gemini_settings(_read(root, GEMINI_SETTINGS))
    retired: set[str] = set()
    if permissions:
        rendered_settings, retired = _permissions(root, config)
        files.update(rendered_settings)
    if _links_to(root, CLAUDE_FILE, AGENTS_FILE):
        files.pop(CLAUDE_FILE, None)  # a link to AGENTS.md: Claude Code reads the rules through it
    for path, content in rendered.items():
        on_disk = _read(root, path)
        if on_disk is not None and not _same(on_disk, content) and path not in previous:
            raise SyncError(
                f"{path} exists but is not managed by devloop; move that skill to the "
                "project skills folder (skills.project) and delete the copy"
            )
    stale = {p for p in previous if p not in rendered}
    for folder in skill_dirs:
        base = root / folder
        if base.is_dir():
            managed = any(p.startswith(f"{folder}/") for p in previous)
            for found in base.rglob("*"):
                rel = found.relative_to(root).as_posix()
                junk = any(is_junk(part) for part in found.relative_to(base).parts)
                if not found.is_file() or rel in rendered or junk:
                    continue
                if not managed:
                    raise SyncError(f"{rel} is in a skill folder devloop does not manage yet")
                stale.add(rel)
    files.update(rendered)
    manifest = {"files": sorted(rendered)}
    files[MANIFEST] = (json.dumps(manifest, indent=2) + "\n").encode()
    files[IGNORE] = IGNORED
    _check_targets(root, files)
    delete = {p for p in stale if (root / p).is_file()} | retired
    return files, delete | _leftovers(root)


def plan(root: Path, config: Config) -> list[Change]:
    """Return what sync would change, without writing anything."""
    files, delete = desired(root, config)
    changes: list[Change] = []
    for path, content in sorted(files.items()):
        current = _read(root, path)
        if current is None:
            changes.append(Change(path, "create"))
        elif not _same(current, content) or _replaced_link(root, path):
            changes.append(Change(path, "update"))
    changes.extend(Change(p, "delete") for p in sorted(delete))
    return changes


def _temporary(root: Path, rel: str) -> Path:
    """Return the temporary file :func:`_write` uses for the project path ``rel``.

    It is in ``TEMPORARY_DIR``, named by a hash of the whole path and nothing else: two
    files with one name in different folders never share it, and a file whose own name
    is as long as the file system allows still has a temporary name that fits.
    """
    return root / TEMPORARY_DIR / hashlib.sha256(rel.encode()).hexdigest()[:32]


def _temporary_folder(root: Path) -> None:
    """Make ``TEMPORARY_DIR``, open to its owner only.

    A file is written there before it takes its place, so the folder must not show its
    contents to anyone the file's own folder would not: a settings file kept in a
    private folder is not readable on its way there.
    """
    folder = root / TEMPORARY_DIR
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)


def _link_target(root: Path, rel: str) -> Path | None:
    """Return the file an adapter that is a link names, or ``None`` when it is no link.

    Only the adapters (``AGENTS.md``, ``CLAUDE.md``, the Gemini settings) are written
    through a link: a project may keep one as a link to its real file. The file it names
    must be inside the project and outside ``.git``; anything else is an error, and that
    file is not written. Every other file sync owns is its own copy, and a link in its
    place is replaced by the file. This judges the file itself; the folders above it
    are judged by :func:`_refuse_links`.

    Raises:
        SyncError: the link leads out of the project or into ``.git``.

    """
    path = root / rel
    if rel not in ADAPTERS or not path.is_symlink():
        return None
    real, base = path.resolve(), root.resolve()
    # Folded: on a file system that ignores case, ".GIT" is git's folder too.
    if not real.is_relative_to(base) or ".git" in map(str.casefold, real.relative_to(base).parts):
        raise SyncError(f"{rel} is a link that leads out of the project or into .git")
    return real


def _replaced_link(root: Path, rel: str) -> bool:
    """Return whether ``rel`` is a link that sync replaces by its own copy of the file.

    That is a link at any file sync owns except an adapter, even one whose target
    already holds the right bytes: the copy must not depend on a file elsewhere.
    """
    return rel not in ADAPTERS and (root / rel).is_symlink()


def _links_to(root: Path, link: str, other: str) -> bool:
    """Return whether ``link`` is a link that names the project file ``other``.

    The file need not exist yet: on a new project the link can come first.
    """
    return (root / link).is_symlink() and (root / link).resolve() == (root / other).resolve()


def _own_folder(root: Path, rel: str) -> None:
    """Refuse a working file of devloop's (its temporary folder, its lock) reached by a link.

    Sync deletes what is in its temporary folder and creates its lock, so both must be
    the project's own: no part of the path may be a link, ``.devloop`` included.

    Raises:
        SyncError: ``rel``, or a folder above it, is a link.

    """
    if (root / rel).is_symlink() or (root / rel).resolve() != root.resolve() / rel:
        raise SyncError(f"{rel} is reached through a link; remove the link and sync again")


def _first_link(root: Path, rel: str, below: str = "") -> tuple[str, str] | None:
    """Return the first part of the project path ``rel`` that is a link, and where it leads.

    With ``below``, a folder ``rel`` is inside, the search starts under that folder: a
    link at or above it is not the one being looked for.
    """
    place = PurePosixPath(below)
    for part in PurePosixPath(rel).relative_to(below).parts:
        place /= part
        if (root / place).is_symlink():
            return place.as_posix(), os.readlink(root / place)
    return None


def _real(path: Path) -> Path | None:
    """Return where ``path`` really is, or ``None`` when its links go round in a loop."""
    try:
        real = path.resolve()
    except (OSError, RuntimeError):  # RuntimeError: a link loop, before Python 3.13
        return None
    # From Python 3.13 a loop does not raise: the path comes back with a link still in it.
    return None if any(part.is_symlink() for part in (real, *real.parents)) else real


def _in_git(parts: tuple[str, ...]) -> bool:
    """Return whether a path with these parts is in git's own folder, however it is spelt."""
    return ".git" in map(str.casefold, parts)  # folded: ".GIT" is git's folder too


def _refuse_links(root: Path, config: Config, owned: set[str], adapters: set[str]) -> None:
    """Refuse every link that would take a write or a delete where sync does not write.

    A checked-out branch chooses the project's links and its manifest, so neither says
    where sync may write. The rule that does:

    - a skills target may be reached through a link only when it leads to a folder that
      is itself one of ``agents.skills_targets`` (two targets may be one folder);
    - below a target, no folder on the way to a file sync writes or deletes is a link;
    - the folder of an adapter sync writes (``.gemini``) is not a link;
    - no target is inside ``.git``, with or without a link.

    ``owned`` is every file under a target that sync writes or deletes: the rendered
    copies and what the previous manifest lists. ``adapters`` are the adapter files it
    writes. This runs before the stray scan walks any folder, before an adapter is read
    and before anything is written, and it names every such link in one error; a target
    whose own link is allowed is not among them. Sync never replaces or removes a
    linked folder: it is the project's. (A link at a file in a rendered skill's folder
    is another matter: it is replaced or deleted like any file there.)

    Raises:
        SyncError: one or more links, or a target, lead where sync does not write.

    """
    base = root.resolve()
    targets = config.agents.skills_targets
    allowed = {base / target for target in targets}
    refused: dict[str, str] = {}

    def refuse(rel: str, below: str = "") -> None:
        """Record the first link on the way to ``rel``, or ``rel`` itself, as refused."""
        link = _first_link(root, rel, below)
        if link is not None:
            # Named by where the link itself is, so one link seen through two targets
            # that are one folder is counted once.
            folder = _real((root / link[0]).parent)
            name = PurePosixPath(link[0]).name
            place = link[0]
            if folder is not None and folder.is_relative_to(base):
                place = (folder / name).relative_to(base).as_posix()
            refused[place] = f"a link to {link[1]}"
        else:  # no link to name, and still not where it should be: refuse the path itself
            refused[rel] = "not at its own place in the project"

    real: dict[str, Path] = {}
    for target in targets:
        place = _real(root / target)
        if _in_git(PurePosixPath(target).parts):
            refused[target] = "inside .git"
        elif place is None:
            refused[target] = "a link that leads back to itself"
        elif place not in allowed:
            refuse(target)
        else:
            real[target] = place
    for rel in sorted(owned):
        pure = PurePosixPath(rel)
        target = next(t for t in targets if PurePosixPath(t) in pure.parents)
        if target in real:
            below = pure.relative_to(target).parent
            if _real((root / rel).parent) != real[target] / below:
                refuse(rel, target)  # the target's own link is allowed: look below it
    for rel in adapters:
        folder = PurePosixPath(rel).parent
        if folder.parts and _real(root / folder) != base / folder:
            refuse(folder.as_posix())
    if refused:
        named = ", ".join(f"{place} ({why})" for place, why in sorted(refused.items()))
        count = "1 link leads" if len(refused) == 1 else f"{len(refused)} links lead"
        raise SyncError(
            f"{count} where sync does not write: {named}. A skills folder may be a link "
            "only to another folder in agents.skills_targets; nothing else sync writes "
            "may be reached through a link. Remove each link and sync again."
        )


def _check_targets(root: Path, files: dict[str, bytes]) -> None:
    """Refuse, before anything is written, a layout sync cannot write safely.

    Raises:
        SyncError: an adapter links out of the project or into ``.git``
            (:func:`_link_target`); two adapters with different contents are one file
            on disk, so the second write would undo the first; the temporary folder is
            reached through a link (:func:`_own_folder`).

    """
    _own_folder(root, TEMPORARY_DIR)
    seen: dict[Path, str] = {}
    for rel in sorted(set(files) & set(ADAPTERS)):
        real = (_link_target(root, rel) or root / rel).resolve()
        if real in seen and files[seen[real]] != files[rel]:
            raise SyncError(f"{seen[real]} and {rel} are one file on disk; keep them as two files")
        seen[real] = rel


def _write(root: Path, rel: str, content: bytes) -> None:
    """Replace the file at ``rel`` with ``content`` in one step, so it is never half written.

    The bytes go to a temporary file in ``TEMPORARY_DIR``, which then takes the file's
    place. A sync that stops in between leaves that temporary file; the next sync
    removes it (:func:`_leftovers`). What the file was is kept:

    - an adapter that is a link is written through to the file it names, so the link
      stays (:func:`_link_target`); a link at any other file is replaced by the file;
    - an existing file keeps its permissions, so a script stays executable;
    - a file or link at the temporary name is removed first and never written through.

    Where the file's folder is on another file system than the project (a folder that
    is a mount), a file cannot be moved into place in one step, and it is written in
    place, as it was before.
    """
    path = _link_target(root, rel) or root / rel
    # The real folder: a target that is a link to one not made yet cannot be made
    # through the link. Where it leads was judged by :func:`_refuse_links`.
    path.parent.resolve().mkdir(parents=True, exist_ok=True)
    temporary = _temporary(root, rel)
    _temporary_folder(root)
    temporary.unlink(missing_ok=True)
    temporary.write_bytes(content)
    if path.is_file() and not path.is_symlink():
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
    try:
        os.replace(temporary, path)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        if path.is_symlink():
            path.unlink()
        path.write_bytes(content)
        temporary.unlink()


def _leftovers(root: Path) -> set[str]:
    """Return the temporary files a stopped sync left, which the next sync removes.

    They are whatever is in ``TEMPORARY_DIR``. Only sync writes there, so nothing of
    the project's is ever among them.
    """
    folder = root / TEMPORARY_DIR
    if not folder.is_dir():
        return set()
    return {
        found.relative_to(root).as_posix()
        for found in folder.iterdir()
        if found.is_file() or found.is_symlink()
    }


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    """Hold the project's sync lock, so two syncs never change it at the same time.

    The lock belongs to the running process and ends with it, so a sync that was killed
    never blocks the next one. Where no such lock can be taken (Windows, a file system
    without locks, a lock file that cannot be opened), the sync runs without one, as it
    always did.

    Raises:
        SyncError: another sync holds the lock, or the lock file is reached through a link.

    """
    if sys.platform == "win32":
        yield
        return
    import fcntl

    _own_folder(root, LOCK)
    try:
        (root / LOCK).parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(root / LOCK, os.O_CREAT | os.O_RDWR, 0o644)
    except OSError:
        yield
        return
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SyncError(
                "another devloop sync or upgrade is running in this project; run it again when "
                "that one has finished"
            ) from None
        except OSError:
            pass  # this file system has no locks
        yield
    finally:
        os.close(handle)  # closing the file gives the lock up


def apply(root: Path, config: Config) -> list[Change]:
    """Bring the project to the rendered state and return what changed.

    Invariant: at every moment the manifest on disk lists every rendered skill file on
    disk, so a sync that stops part-way (a crash, a full disk, a file that cannot be
    removed) is finished by the next one and never leaves a copy nothing knows about.
    The order that keeps it:

    1. write a manifest listing the old files and the new ones together;
    2. write the new and changed files;
    3. delete the retired files;
    4. write the final manifest, which lists only what is rendered now.
    """
    if not plan(root, config):  # refused or nothing to do: nothing is created, not the lock
        return []
    with _locked(root):
        return _apply(root, config)


def _apply(root: Path, config: Config) -> list[Change]:
    """Do :func:`apply`'s work, under the lock: plan again, since another sync may have run."""
    files, _ = desired(root, config)
    changes = plan(root, config)
    if not changes:
        return changes
    final = files[MANIFEST]
    rendered = set(json.loads(final)["files"])
    both = sorted(rendered | _manifest(root, config.agents.skills_targets))
    _write(root, MANIFEST, (json.dumps({"files": both}, indent=2) + "\n").encode())
    if claude_settings.RECORD in files:  # like the manifest: old and new entries first
        old = claude_settings.read_record(_read(root, claude_settings.RECORD))
        new = claude_settings.read_record(files[claude_settings.RECORD])
        intent = claude_settings.write_record(sorted(set(old) | set(new)))
        _write(root, claude_settings.RECORD, intent)
    for change in changes:
        if change.action != "delete" and change.path != MANIFEST:
            _write(root, change.path, files[change.path])
    for change in changes:
        if change.action == "delete":
            path = root / change.path
            path.unlink(missing_ok=True)  # two targets may be one folder via a symlink
            _prune(path.parent, root)
    _write(root, MANIFEST, final)
    _prune(root / TEMPORARY_DIR, root)
    return changes


def _prune(folder: Path, root: Path) -> None:
    """Remove ``folder`` and its empty parents, stopping at ``root`` and at any link.

    A skills target that is a link to another target is the project's: when its last
    skill is retired the folder it leads to is emptied, and the link stays.
    """
    while (
        folder != root and not folder.is_symlink() and folder.is_dir() and not any(folder.iterdir())
    ):
        folder.rmdir()
        folder = folder.parent
