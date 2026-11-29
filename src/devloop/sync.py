"""``devloop sync``: render skills and adapters from one source into every tool's location.

The desired state is computed in full before anything is written, so an error leaves the
project untouched. Rendered skill files are listed in a manifest; only listed files are
ever replaced or deleted, so a skill the project keeps by hand in a target is never lost.
Each file is replaced in one step, and the manifest lists every rendered file on disk at
every moment, so a sync that is stopped part-way is finished by the next one.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from devloop.agents_md import AGENTS_FILE, BlockError, apply_blocks, render_template
from devloop.config import Config
from devloop.skills import Skill, SkillError, framework_skills, is_junk, load_skills

MANIFEST = ".devloop/manifest.json"
#: Keeps agents' hand-off notes (``.devloop/notes/``, never committed) out of git, from a
#: file devloop owns, so the project's own ``.gitignore`` is never edited.
IGNORE = ".devloop/.gitignore"
#: The end of the name of a file being written; :func:`_write` renames it into place.
TEMPORARY = ".devloop-tmp"
CLAUDE_FILE = "CLAUDE.md"
CLAUDE_IMPORT = "@AGENTS.md"
GEMINI_SETTINGS = ".gemini/settings.json"
#: The files a tool reads its instructions from. A project may keep one as a link.
ADAPTERS = (AGENTS_FILE, CLAUDE_FILE, GEMINI_SETTINGS)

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
    files: dict[str, bytes] = {AGENTS_FILE: _agents_md(root, config)}
    if "claude" in config.agents.tools:
        files[CLAUDE_FILE] = _claude_md(_read(root, CLAUDE_FILE))
    if "gemini" in config.agents.tools:
        files[GEMINI_SETTINGS] = _gemini_settings(_read(root, GEMINI_SETTINGS))
    skills = _skills(root, config)
    skill_dirs = [f"{t}/{n}" for t in config.agents.skills_targets for n in skills]
    rendered: dict[str, bytes] = {}
    for target in config.agents.skills_targets:
        for name, skill in skills.items():
            for rel, content in skill.files.items():
                rendered[f"{target}/{name}/{rel}"] = content
    previous = _manifest(root, config.agents.skills_targets)
    for path, content in rendered.items():
        on_disk = _read(root, path)
        if on_disk is not None and not _same(on_disk, content) and path not in previous:
            raise SyncError(
                f"{path} exists but is not managed by devloop; move that skill to the "
                "project skills folder (skills.project) and delete the copy"
            )
    stale = {p for p in previous if p not in rendered}
    temporaries = {_temporary_rel(p) for p in previous | set(rendered)}
    for folder in skill_dirs:
        base = root / folder
        if base.is_dir():
            managed = any(p.startswith(f"{folder}/") for p in previous)
            for found in base.rglob("*"):
                rel = found.relative_to(root).as_posix()
                junk = any(is_junk(part) for part in found.relative_to(base).parts)
                if not found.is_file() or rel in rendered or junk:
                    continue
                if rel in temporaries:  # a stopped sync's; see _leftovers
                    continue
                if not managed:
                    raise SyncError(f"{rel} is in a skill folder devloop does not manage yet")
                stale.add(rel)
    files.update(rendered)
    manifest = {"files": sorted(rendered)}
    files[MANIFEST] = (json.dumps(manifest, indent=2) + "\n").encode()
    files[IGNORE] = b"notes/\n"
    delete = {p for p in stale if (root / p).is_file()}
    return files, delete | _leftovers(root, set(files), previous)


def plan(root: Path, config: Config) -> list[Change]:
    """Return what sync would change, without writing anything."""
    files, delete = desired(root, config)
    changes: list[Change] = []
    for path, content in sorted(files.items()):
        current = _read(root, path)
        if current is None:
            changes.append(Change(path, "create"))
        elif not _same(current, content):
            changes.append(Change(path, "update"))
    changes.extend(Change(p, "delete") for p in sorted(delete))
    return changes


def _temporary_name(name: str) -> str:
    """Return the name of the temporary file :func:`_write` uses for the file ``name``."""
    return f".{name}{TEMPORARY}"


def _temporary(path: Path) -> Path:
    """Return the temporary file :func:`_write` uses for ``path``, beside it."""
    return path.with_name(_temporary_name(path.name))


def _temporary_rel(rel: str) -> str:
    """Return the temporary file's path for the project path ``rel``."""
    pure = PurePosixPath(rel)
    return pure.with_name(_temporary_name(pure.name)).as_posix()


def _link_target(root: Path, rel: str) -> Path | None:
    """Return the file an adapter that is a link names, or ``None`` when it is no link.

    Only the adapters (``AGENTS.md``, ``CLAUDE.md``, the Gemini settings) are written
    through a link: a project may keep one as a link to its real file. The file it names
    must be inside the project and outside ``.git``; anything else is an error, and that
    file is not written. Every other file sync owns is its own copy, and a link in its
    place is replaced by the file. This judges the file itself, not the folders above
    it: a folder that is a link is followed, as it always was.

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


def _write(root: Path, rel: str, content: bytes) -> None:
    """Replace the file at ``rel`` with ``content`` in one step, so it is never half written.

    The bytes go to a temporary file beside the file, which then takes its name. A sync
    that stops in between leaves that temporary file; the next sync removes it
    (:func:`_leftovers`). What the file was is kept:

    - an adapter that is a link is written through to the file it names, so the link
      stays (:func:`_link_target`); a link at any other file is replaced by the file;
    - an existing file keeps its permissions, so a script stays executable;
    - a file or link at the temporary name is removed first and never written through.
    """
    path = _link_target(root, rel) or root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = _temporary(path)
    temporary.unlink(missing_ok=True)
    temporary.write_bytes(content)
    if path.is_file() and not path.is_symlink():
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
    os.replace(temporary, path)


def _leftovers(root: Path, written: set[str], before: set[str]) -> set[str]:
    """Return the temporary files a stopped sync left beside a file sync owns.

    Sync owns the files it writes now (``written``), the rendered files of the previous
    manifest (``before``) and the adapters, whether or not their tool is still
    configured. For an adapter that is a link, the temporary file is beside the file it
    names. Nothing else is looked at, so a file the project keeps is never removed,
    whatever its name.
    """
    base = root.resolve()
    names = {_temporary_rel(rel) for rel in written | before | set(ADAPTERS)}
    for rel in written | set(ADAPTERS):
        try:
            real = _link_target(root, rel)
        except SyncError:
            if rel in written:  # refused here, so before any write
                raise
            continue  # not written, so never written through: nothing of sync's is there
        if real is not None:
            names.add(_temporary(real).relative_to(base).as_posix())
    return {name for name in names if (root / name).is_file() or (root / name).is_symlink()}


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
    files, _ = desired(root, config)
    changes = plan(root, config)
    if not changes:
        return changes
    final = files[MANIFEST]
    rendered = set(json.loads(final)["files"])
    both = sorted(rendered | _manifest(root, config.agents.skills_targets))
    _write(root, MANIFEST, (json.dumps({"files": both}, indent=2) + "\n").encode())
    for change in changes:
        if change.action != "delete" and change.path != MANIFEST:
            _write(root, change.path, files[change.path])
    for change in changes:
        if change.action == "delete":
            path = root / change.path
            path.unlink(missing_ok=True)  # two targets may be one folder via a symlink
            _prune(path.parent, root)
    _write(root, MANIFEST, final)
    return changes


def _prune(folder: Path, root: Path) -> None:
    """Remove ``folder`` and its empty parents, stopping at ``root``."""
    while folder != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent
