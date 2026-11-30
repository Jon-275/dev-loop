"""Renew build-constraints.txt and every workflow's copy of it.

Run from the repository root: ``uv run python scripts/renew_build_constraints.py``.
It resolves the build backend ``pyproject.toml`` names and everything it needs
(``uv pip compile``), keeps one wheel hash for each (PyPI's file list says which
file is the wheel), writes one line per package, and replaces the old text in each
workflow step. The tests then build devloop under the new list.
"""

from __future__ import annotations

import json
import re
import subprocess
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "build-constraints.txt"
_PINNED = re.compile(r"^([a-z0-9-]+)==(\S+)", re.M)


def wheel_hash(name: str, version: str) -> str:
    """Return the sha256 of the one wheel PyPI has for ``name`` at ``version``."""
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    with urllib.request.urlopen(url, timeout=30) as reply:  # noqa: S310 - a fixed https host
        files = json.load(reply)["urls"]
    wheels = [f["digests"]["sha256"] for f in files if f["packagetype"] == "bdist_wheel"]
    if len(wheels) != 1:
        raise SystemExit(f"{name} {version} has {len(wheels)} wheels; pick one by hand")
    return str(wheels[0])


def lines(compiled: str) -> str:
    """Return the file's text for the packages a ``uv pip compile`` output pins."""
    pins = sorted(_PINNED.findall(compiled))
    return "".join(f"{n}=={v} --hash=sha256:{wheel_hash(n, v)}\n" for n, v in pins)


def replace_copies(old: str, new: str, root: Path = ROOT) -> list[str]:
    """Replace ``old`` with ``new`` in every workflow step; return the files changed."""
    changed = []
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        text = path.read_text(encoding="utf-8")
        indented = re.compile(
            "".join(rf"^( *){re.escape(line)}\n" for line in old.splitlines()), re.M
        )
        fresh = indented.sub(
            lambda m: "".join(f"{m.group(1)}{line}\n" for line in new.splitlines()), text
        )
        if fresh != text:
            path.write_text(fresh, encoding="utf-8")
            changed.append(path.name)
    return changed


def stale_copies(new: str, root: Path = ROOT) -> list[str]:
    """Return the workflows that name a build tool but do not carry ``new`` whole."""
    stale = []
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
        copies = sum(line.startswith("hatchling==") for line in lines)
        whole = "\n".join(lines).count(new.strip())
        if copies != whole:
            stale.append(path.name)
    return stale


def main() -> None:
    """Resolve, write the file, and update every copy."""
    requires = tomllib.loads((ROOT / "pyproject.toml").read_text())["build-system"]["requires"]
    compiled = subprocess.run(
        ["uv", "pip", "compile", "--only-binary", ":all:", "--python-version", "3.12", "-q", "-"],
        input="\n".join(requires),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    old, new = FILE.read_text(encoding="utf-8"), lines(compiled)
    FILE.write_text(new, encoding="utf-8")
    print(f"{FILE.name}: {len(new.splitlines())} packages")
    print("workflows updated:", ", ".join(replace_copies(old, new)) or "none")
    stale = stale_copies(new)
    if stale:
        raise SystemExit("a copy differs from the file, fix it by hand: " + ", ".join(stale))


if __name__ == "__main__":
    main()
