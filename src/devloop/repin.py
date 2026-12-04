"""Move a project's workflows and ``devloop.toml`` to another devloop release, in memory.

What ``devloop upgrade`` writes, computed without writing anything:

- a caller ``devloop init --callers`` wrote (its seal verifies, at its own path) is
  rendered again from its seal at the new ref;
- any other workflow that names dev-loop has only its refs moved, while the project
  names one other ref (a commit or tag), the file installs no wheel pin, and once moved
  it passes doctor's pin checks alone;
- ``devloop.toml`` has only its ``framework.version`` line changed, and must load to the
  same settings but the version.

Anything else is refused, each file named, before anything is written.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from devloop.config import CONFIG_FILE
from devloop.init import _SEAL, InitError, _digest, caller_path, render
from devloop.pins import file_problems, has_wheel_pin, is_pin, refs, repinned
from devloop.sync import SyncError

_TABLE = re.compile(r"\s*\[\s*([A-Za-z0-9_-]+)\s*\]\s*(?:#.*)?")
_VERSION = re.compile(r"(\s*version\s*=\s*)([\"'])([^\"'\\]*)\2(\s*(?:#.*)?)")


class Refused(SyncError):
    """The project is not one ``devloop upgrade`` may change as it is; nothing was written."""


def _sealed(rel: str, data: bytes) -> tuple[str, str | None, tuple[tuple[str, str], ...]] | str:
    """Return the caller, branch and reviewers a caller file's seal names, or why it has none.

    Only a file at the caller's own path whose seal verifies counts: anything else was
    written or changed by someone, so upgrade does not rewrite it.
    """
    try:
        first, _, body = data.replace(b"\r\n", b"\n").decode("utf-8").partition("\n")
    except UnicodeDecodeError:
        return "not UTF-8 text"
    seal = _SEAL.fullmatch(first)
    if seal is None:
        return "not written by devloop init"
    if _digest(first[: seal.start("hash")], body) != seal["hash"]:
        return "changed since devloop init wrote it"
    if caller_path(seal["name"]) != rel:
        return f"sealed as caller {seal['name']!r}, whose file is {caller_path(seal['name'])}"
    keys = tuple(
        (provider, secret)
        for provider, _, secret in (k.partition(":") for k in (seal["reviewers"] or "").split(","))
        if provider
    )
    return seal["name"], seal["branch"], keys


def _by_hand(rel: str, data: bytes, ref: str, version: str, others: set[str]) -> str:
    """Return why a workflow init did not write cannot have its refs moved, or ``""``.

    Its refs may be moved, and nothing else in it, only while the project names one
    other ref of dev-loop (a commit or a tag; ``ref`` itself too, after a run that
    stopped), the file installs no wheel pin (its hash is in the release's notes, which
    upgrade does not read), and once moved it passes doctor's pin checks alone.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return "it is not UTF-8 text"
    if len(others) > 1 or not all(is_pin(other) for other in others):
        return (
            f"the workflows name {len(others)} refs other than {ref}: {', '.join(sorted(others))}"
        )
    if has_wheel_pin(text):
        return "it installs devloop by a wheel pin: copy the new pin from the release's notes"
    if found := file_problems(rel, repinned(text, ref), version):
        return "; ".join(found)
    return ""


def callers(texts: dict[str, str], ref: str, version: str, notes: list[str]) -> dict[str, bytes]:
    """Return the workflow files to rewrite at ``ref``, ``version`` being the new minor.

    A caller init wrote is rendered again from its seal; any other workflow that names
    dev-loop has only its refs moved (:func:`_by_hand`).

    Raises:
        Refused: a workflow names dev-loop and upgrade may not move it. Every one is named.

    """
    files: dict[str, bytes] = {}
    refused: dict[str, str] = {}
    others = set().union(*(refs(text) for text in texts.values())) - {ref}
    for rel, text in sorted(texts.items()):
        data = text.encode("utf-8")
        named = refs(text)
        if not named:
            continue
        sealed = _sealed(rel, data)
        if isinstance(sealed, str):
            why = "" if named == {ref} else _by_hand(rel, data, ref, version, others)
            if why:
                refused[rel] = f"{sealed}, and {why}"
            elif named == {ref}:  # judged with the whole tree, in :func:`plan`
                notes.append(f"{rel} is not a caller devloop init wrote; it names {ref} already")
            else:
                moved = repinned(text, ref)
                if refs(moved) != {ref}:  # a ref spelled with an escape is not moved
                    refused[rel] = (
                        f"{sealed}, and moved it would still name "
                        f"{', '.join(sorted(refs(moved) - {ref}))}: a ref written with an escape"
                    )
                    continue
                files[rel] = moved.encode("utf-8")
                notes.append(f"{rel} is not a caller devloop init wrote: only its refs moved")
            continue
        name, branch, keys = sealed
        try:
            wanted = render(name, ref, branch, keys)
            if data.split(b"\n", 1)[0].endswith(b"\r"):  # the caller's own line endings
                wanted = wanted.replace(b"\n", b"\r\n")
        except InitError as error:
            refused[rel] = f"the new templates cannot render it from its seal: {error}"
            continue
        if wanted != data:
            files[rel] = wanted
    if refused:
        listed = "; ".join(f"{rel!r} ({why})" for rel, why in sorted(refused.items()))
        raise Refused(
            f"{len(refused)} workflow file(s) cannot be moved to {ref}: {listed}. Nothing was "
            f"written. Point each at {ref} by hand (its `uses:` and its `devloop` input), or "
            "move it aside and write it with `devloop init --callers ... --ref "
            f"{ref}`, then run the same command again"
        )
    return files


def _framework_version(read: dict[str, object], new: str) -> None:
    """Refuse a parsed ``devloop.toml`` whose ``framework`` is not a table with a version.

    Raises:
        Refused: there is no such table, or its version is not a string.

    """
    framework = read.get("framework")
    if not isinstance(framework, dict) or not isinstance(framework.get("version"), str):
        raise Refused(
            f"{CONFIG_FILE}: framework.version is not a string in a [framework] table; set "
            f'it to "{new}" by hand. Nothing was written'
        )


def config_with_version(root: Path, new: str) -> bytes | None:
    """Return ``devloop.toml`` with ``framework.version`` set to ``new``; ``None`` if it is.

    Only that one value changes: every other byte, comments included, is kept, and the
    result must load to the same settings but the version.

    Raises:
        Refused: the file is a link, or its version is not one plain line in ``[framework]``.

    """
    path = root / CONFIG_FILE
    if path.is_symlink():
        raise Refused(f"{CONFIG_FILE} is a link; make it a file. Nothing was written")
    text = path.read_bytes().decode("utf-8")
    before = tomllib.loads(text)
    _framework_version(before, new)
    if before["framework"]["version"] == new:  # the real value, never a line that looks like it
        return None
    lines = text.splitlines(keepends=True)
    table, found = "", []
    for number, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        if heading := _TABLE.fullmatch(bare):
            table = heading[1]
        elif table == "framework" and re.match(r"\s*version\s*=", bare):
            found.append(number)
    match = _VERSION.fullmatch(lines[found[0]].rstrip("\r\n")) if len(found) == 1 else None
    if match is None:
        raise Refused(
            f'{CONFIG_FILE}: framework.version is not one line `version = "X.Y"` under '
            f'[framework]; set it to "{new}" by hand. Nothing was written'
        )
    line = lines[found[0]]
    ending = line[len(line.rstrip("\r\n")) :]
    lines[found[0]] = f"{match[1]}{match[2]}{new}{match[2]}{match[4]}{ending}"
    result = "".join(lines)
    after = tomllib.loads(result)
    _framework_version(after, new)
    before["framework"]["version"] = new
    if before != after:
        raise Refused(f"{CONFIG_FILE}: the version could not be changed alone; nothing was written")
    return result.encode("utf-8")
