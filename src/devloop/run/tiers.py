"""The tier devloop run merges a change as: the riskiest of its task's and its files'.

A change the loop may merge must be tier 2 or 3 (decision 0017), so what counts as tier 1
here decides what an agent can land. A change cannot edit what judges it: the loop's own
control files, the agents' instructions, the test runner's settings, and every file the
acceptance command or a gate names are tier 1.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Collection, Mapping, Sequence
from fnmatch import fnmatchcase

from devloop.task_file import Task

#: The loop's own control files, by path from the top: a change to one is tier 1
#: whatever ``[tiers]`` says, so a merged task can never widen what the next may do.
PROTECTED = (
    ".devloop/*",
    "devloop.toml",
    ".github/*",
    "docs/decisions/*",
    "devloop/*",
)
#: Files that are tier 1 wherever they are, by name, compared without case (the owner's
#: disk may not tell ``PyProject.toml`` from ``pyproject.toml``): what an agent reads as
#: instructions, what decides how files are read, what Python runs at start-up, what
#: decides which packages a command gets, and the test runner's and build's settings,
#: any of which can make a failing command pass (a ``conftest.py`` can set the exit
#: status; ``pytest.toml`` beside the tests can add ``--collect-only``).
PROTECTED_NAMES = frozenset(
    name.casefold()
    for name in (
        "AGENTS.md",
        "CLAUDE.md",
        ".gitattributes",
        ".gitmodules",
        ".pre-commit-config.yaml",
        "conftest.py",
        "pytest.ini",
        ".pytest.ini",
        "pytest.toml",
        ".pytest.toml",
        "pyproject.toml",
        "setup.cfg",
        "setup.py",
        "tox.ini",
        "noxfile.py",
        ".coveragerc",
        "sitecustomize.py",
        "usercustomize.py",
        ".python-version",
        "uv.lock",
        "uv.toml",
        "Makefile",
        "GNUmakefile",
        "package.json",
    )
)
#: Name patterns that are tier 1 wherever they are, compared without case: a ``.pth``
#: file runs code when Python starts; requirements and constraints decide what is
#: installed.
PROTECTED_PATTERNS = ("*.pth", "requirements*.txt", "constraints*.txt", "*.mk")
#: Folders that are tier 1 wherever they are: an agent tool's own settings and hooks.
PROTECTED_FOLDERS = frozenset({".claude"})
#: What Python imports as a module: a source, a compiled file with no source, an extension.
_IMPORTABLE = (".py", ".pyc", ".so", ".pyd")
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
_OPTION = re.compile(r"^--?[A-Za-z0-9-]+=")
#: A shell glob's special characters: such a word names every path it matches.
_GLOB = re.compile(r"[*?\[]")
#: What makes a word a path devloop cannot follow: a variable, a command's output, a home
#: folder, a brace expansion, or a path outside the repository.
_UNCLEAR = re.compile(r"[$`{}]|^~|^/|^\.\.(/|$)")


def _words(command: str, depth: int = 0) -> set[str]:
    """Return the words of ``command`` that could name a file, the text of ``-c`` too.

    Shell operators split words; an option's value (``--rootdir=tests``) and a pytest
    node id's file (``tests/a.py::test``) are words; a word with spaces in it (the text
    of ``bash -c '...'``) is split again, and kept whole. Text the shell cannot split
    is split on spaces.
    """
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        words = command.replace("'", " ").replace('"', " ").split()
    found: set[str] = set()
    for word in words:
        if any(space in word for space in " \t\n") and depth < 3:
            found |= _words(word, depth + 1)  # and the word itself: a name with a space
        word = _OPTION.sub("", word).split("::", 1)[0]
        word = posixpath.normpath(word) if word else word
        if word:
            found.add(word)  # ``.`` is the top folder: every path is in it
    return found


def _is_module_file(name: str, stem: str) -> bool:
    """Return whether ``name`` is module ``stem`` as a file Python imports, any form."""
    return name == stem or (name.startswith(f"{stem}.") and name.endswith(_IMPORTABLE))


def _module_file(parts: list[str], module: list[str]) -> bool:
    """Return whether the path ``parts`` is a file Python reads to import ``module``.

    For ``pkg.verify`` that is ``pkg/__init__.py``, ``pkg/verify.py``,
    ``pkg/verify/__init__.py`` and ``pkg/verify/__main__.py``, as source, compiled or an
    extension; both lists are casefolded.
    """
    *folders, name = parts
    if folders == module[: len(folders)] and folders and _is_module_file(name, "__init__"):
        return True
    if folders == module and _is_module_file(name, "__main__"):
        return True
    return folders == module[:-1] and _is_module_file(name, module[-1])


def _names(path: str, word: str) -> bool:
    """Return whether command word ``word`` names ``path`` or a folder it is in.

    Compared as given (the caller casefolds both for a disk that ignores case). ``.``
    names every path; a glob names what it matches and everything in a folder it
    matches (its ``*`` matches ``/`` too: wider than the shell, never narrower).
    """
    if word == ".":
        return True
    if _GLOB.search(word):
        parts = path.split("/")
        return any(fnmatchcase("/".join(parts[:end]), word) for end in range(1, len(parts) + 1))
    return path == word or path.startswith(f"{word}/")


def _package_init(name: str) -> bool:
    """Return whether ``name`` is a package's ``__init__`` in any importable form."""
    return name.startswith("__init__.") and name.endswith(_IMPORTABLE)


def protected(path: str) -> bool:
    """Return whether ``path`` is one of the loop's protected paths, whatever its case.

    A control file (:data:`PROTECTED`, ``.github/`` included), a protected name or name
    pattern, or a path in a protected folder: each is tier 1 in :func:`effective_tier`,
    and a head that changes one is never pushed by the loop (decision 0024).
    """
    folded = path.casefold()
    parts = folded.split("/")
    return bool(
        any(fnmatchcase(folded, glob.casefold()) for glob in PROTECTED)
        or parts[-1] in PROTECTED_NAMES
        or any(fnmatchcase(parts[-1], pattern) for pattern in PROTECTED_PATTERNS)
        or PROTECTED_FOLDERS.intersection(parts[:-1])
    )


def effective_tier(
    task: Task,
    paths: Sequence[str],
    tiers: Mapping[int, tuple[str, ...]],
    added: Collection[str] = frozenset(),
    gates: Sequence[str] = (),
    submodules: Collection[str] = frozenset(),
) -> int:
    """Return the tier a change is merged as: the riskiest of the task's and its files'.

    ``paths`` must hold both sides of every rename. A path is tier 1 when ``[tiers]``
    puts it there; when it is a control file (:data:`PROTECTED`), has a protected name
    or name pattern, or is in a protected folder, anywhere, whatever its case; when it is
    a submodule pointer (in ``submodules``); when it is a top-level module, or a
    top-level package's ``__init__.py`` or ``__main__.py``, named like a word of the
    acceptance command or a gate (``pytest.py`` or ``pytest/__main__.py`` shadows
    ``python -m pytest``), new or not; when it is any top-level module or package
    ``__init__`` at all, as source, compiled with no source (``.pyc``) or an extension
    (``.so``, ``.pyd``) (under ``python -m`` the top folder comes first on
    ``sys.path``, so ``_pytest/`` or ``pluggy/`` there replaces what pytest imports); or
    when the command or a gate names it or a folder it is in and it is not new (not in
    ``added``): writing the task's own new test is the task, changing one that was there
    before is the owner's call. A word names a path in any case; ``.`` names every path;
    a glob names what it matches. A new file is the task's own only when a word names it
    in its own case. A file the command reaches only by discovery is not named, so it is
    tier 2 unless its name is protected. A word that may name a file devloop cannot see
    (a variable, a command's output, ``~``, a brace expansion, an absolute path or one
    above the top folder) makes the whole change tier 1. A dotted ``-m pkg.verify``
    protects every file Python reads to import it, ``pkg/__init__.py`` included.
    """
    named: set[str] = set()
    for command in (task.acceptance, *gates):
        named |= _words(command)
    if any(_UNCLEAR.search(word) for word in named):
        return 1  # a word that may name a file devloop cannot see: never guess
    folded_named = {word.casefold() for word in named}
    modules = [word.split(".") for word in folded_named if _MODULE.fullmatch(word)]
    pointers = {path.casefold() for path in submodules}
    control = [glob.casefold() for glob in tiers.get(1, ())]

    def tier(path: str) -> int:
        """Return one path's tier."""
        folded = path.casefold()
        parts = folded.split("/")
        if (
            protected(path)
            or any(fnmatchcase(folded, glob) for glob in control)
            or any(_module_file(parts, module) for module in modules)
            or (len(parts) == 1 and parts[0].endswith(_IMPORTABLE))
            or (len(parts) == 2 and _package_init(parts[1]))
            or folded in pointers
        ):
            return 1
        if any(_names(folded, word) for word in folded_named):
            # New is the task's own work only when a word names it in its own case: on
            # a disk that ignores case, a new ``Tests/A.py`` is the old ``tests/a.py``.
            if path not in added or not any(_names(path, word) for word in named):
                return 1
        return 3 if any(fnmatchcase(path, glob) for glob in tiers.get(3, ())) else 2

    return min([task.tier, *(tier(path) for path in paths)])
