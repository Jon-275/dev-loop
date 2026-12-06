"""``--root``: the one option every devloop command that reads a project takes.

It means the same everywhere: the project's folder, the current folder by default, a
relative path read from the current folder, and links followed. It is resolved as it is
parsed, so no command receives a root that was not.
"""

from __future__ import annotations

import argparse
from pathlib import Path

ROOT_HELP = "the project's folder (default: the current folder; a relative path is from it)"


def root_path(text: str) -> Path:
    """Return the folder ``text`` names: from the current folder, links followed."""
    return Path(text).resolve()


def add_root(parser: argparse.ArgumentParser, *, inherited: bool = False) -> None:
    """Add ``--root`` to ``parser``.

    ``inherited`` is for an action's parser whose command already takes ``--root``
    before the action: given after the action it wins, and left out it keeps the
    command's value rather than resetting it to the default.
    """
    default = argparse.SUPPRESS if inherited else "."
    parser.add_argument("--root", type=root_path, default=default, help=ROOT_HELP)
