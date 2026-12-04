"""A project as an older devloop release left it, for the upgrade tests."""

from __future__ import annotations

import os
from pathlib import Path

from devloop import __version__
from devloop.init import Request, init_callers

MINOR = ".".join(__version__.split(".")[:2])
MAJOR, NUMBER = (int(n) for n in MINOR.split("."))
OLDER = f"{MAJOR}.{NUMBER - 1}" if NUMBER else "0.0"
OLD, NEW = "a" * 40, "b" * 40
GEMINI = (("gemini", "GEMINI_API_KEY"),)
CALLERS = ("validation", "size", "council", "reviews", "review-replies")


def _tree(root: Path) -> dict[str, bytes | str]:
    """Every file under ``root`` but ``.git`` and the lock: its bytes, or a link's target."""
    return {
        p.relative_to(root).as_posix(): os.readlink(p) if p.is_symlink() else p.read_bytes()
        for p in sorted(root.rglob("*"))
        if (p.is_file() or p.is_symlink())
        and p.relative_to(root).parts[0] != ".git"
        and p.name != "sync.lock"
    }


def _old(root: Path, version: str = OLDER) -> Path:
    """Write a project as an older release left it: callers at OLD, an older version."""
    (root / ".git").mkdir(parents=True)
    init_callers(root, Request(CALLERS, OLD, "main", GEMINI))
    config = root / "devloop.toml"
    text = config.read_text("utf-8")
    config.write_text(
        "# kept\n" + text.replace(f'version = "{MINOR}"', f'version = "{version}"  # pin'),
        "utf-8",
    )
    return root


def _mine(ref: str, workflow: str = "metrics.yml", install: str = "") -> str:
    """Return a caller written by hand, with a comment and its own layout."""
    install = install or f"git+https://github.com/Jon-275/dev-loop@{ref}"
    return (
        "# my own caller\non: push\njobs:\n  weekly:\n"
        f"    uses: Jon-275/dev-loop/.github/workflows/{workflow}@{ref}  # pinned\n"
        f'    with: {{ devloop: "{install}" }}\n'
    )


def _hand(root: Path) -> Path:
    """Add a caller written by hand at the old ref."""
    (root / ".github/workflows/mine.yml").write_text(_mine(OLD), "utf-8")
    return root
