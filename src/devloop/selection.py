"""Which test files a change needs, read from the module import graph (``[checks]``).

Nothing here runs git or reads the network: the caller passes the changed paths, the
tracked files and a reader. The answer is a :class:`Scope`:

- ``docs``: every changed path is a document.
- ``selected``: the test files that changed, every test file whose imports reach a
  changed module (directly or through other modules, a module's parent packages
  included), every test that always runs, and, when a document changed, the tests that
  read documents. Every other test file is deselected, counted and named.
- ``full``: anything else. Each reason is said.

Invariants:

1. **Any doubt runs everything.** A path that is not a document, a test or a module the
   graph knows; a module added, removed or renamed; a control or lock file, anything
   under ``.github/``, ``devloop.toml`` or a ``checks.full`` path; any file the merge
   gate calls a control file (:func:`devloop.gate.rules.is_control`: any hidden file or
   folder, at any depth, whatever ``docs.files`` says); a file that cannot be
   read or parsed; a module in two places; a changed module that no test imports; or a
   selection that is empty: each gives ``full``. Only a change that every rule
   classified can give ``selected``, and it is built in one place.
2. **Code outside the import graph is never pruned.** A test that starts a subprocess
   (the CLI, a wheel, a workflow's shell step), imports by name, or reads files next to
   it (``__file__``) always runs, and so does a test whose imports reach a module that
   starts Python or imports by name. Each is named with the reason.
3. **More edges, never fewer.** Every ``import`` anywhere in a file counts, inside a
   function or under ``TYPE_CHECKING`` too.
4. **Every test file is counted:** selected + deselected = all.
"""

from __future__ import annotations

import ast
import configparser
import re
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from devloop.changes import is_document
from devloop.config import CONFIG_FILE, Checks, Docs
from devloop.gate.rules import CONTROL_FILES, CONTROL_FOLDERS, CONTROL_NAMES, is_control
from devloop.import_graph import Doubt as Doubt
from devloop.import_graph import build, closure, conftests_above

#: Changes to these run every test, whatever the configuration (by name, in any folder).
FULL_NAMES = (
    *CONTROL_NAMES,
    "*.lock",
    "requirements*.txt",
    "constraints*.txt",
    "build-constraints.txt",
    "noxfile.py",
    "manage.py",
)
#: pytest's own default test file names: one of these that ``checks.tests`` misses is a doubt.
PYTEST_FILES = ("test_*.py", "*_test.py")
#: The characters a selected path may hold: it is passed to pytest on a command line.
PLAIN = re.compile(r"[A-Za-z0-9._/-]+")


@dataclass(frozen=True)
class Change:
    """One changed path and git's letter for the change: A, M, D, R, C, T."""

    status: str
    path: str


@dataclass(frozen=True)
class Scope:
    """What a push runs: ``docs``, ``selected`` or ``full``, with why and the counts."""

    kind: str
    reason: str
    selected: tuple[str, ...] = ()
    always: tuple[tuple[str, str], ...] = ()
    deselected: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        """Return every test file counted: selected and deselected."""
        return len(self.selected) + len(self.deselected)


def _table_of(data: object, name: str, *keys: str) -> dict[str, object]:
    """Return the TOML table at ``keys`` ({} when absent); anything not a table is a doubt."""
    for key in keys:
        if not isinstance(data, dict):
            raise Doubt(f"{name}: {'.'.join(keys)} is not a table")
        data = data.get(key, {})
    if not isinstance(data, dict):
        raise Doubt(f"{name}: {'.'.join(keys)} is not a table")
    return data


def _names(value: object, where: str) -> list[str]:
    """Return a ``python_files`` value as names: a string or a list of strings."""
    if value is None:
        return []
    if isinstance(value, str):
        return value.split()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise Doubt(f"{where}'s python_files is neither text nor a list of text")


def _pytest_files(files: Iterable[str], read: Callable[[str], str]) -> tuple[str, ...]:
    """Return every file name pytest may collect tests from.

    pytest's defaults, always, and every ``python_files`` any settings file at the root
    sets (``pyproject.toml``, ``pytest.toml``, ``pytest.ini``, their dot-prefixed forms,
    ``setup.cfg``, ``tox.ini``): pytest reads only one of them, and a pattern too many
    only runs more.
    A settings file that cannot be read, or holds a value of the wrong kind, is a doubt.
    """
    listed = set(files)
    found: list[str] = list(PYTEST_FILES)
    for name in PYTEST_SETTINGS:
        if name not in listed:
            continue
        try:
            text = read(name)
            if name.endswith(".toml"):
                data = tomllib.loads(text)
                where = ("pytest",) if name.endswith("pytest.toml") else ("tool", "pytest")
                native = _table_of(data, name, *where)
                # pytest 9 reads its native table; the ini_options table as before.
                found += _names(native.get("python_files"), name)
                options = _table_of(native, name, "ini_options")
                found += _names(options.get("python_files"), name)
            else:
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(text)
                section = "tool:pytest" if name == "setup.cfg" else "pytest"
                found += parser.get(section, "python_files", fallback="").split()
        except (OSError, UnicodeDecodeError, ValueError, configparser.Error) as error:
            raise Doubt(f"{name} could not be read: {type(error).__name__}") from None
    return tuple(dict.fromkeys(found))


def _no_stray_tests(
    files: Iterable[str],
    tests: set[str],
    checks: Checks,
    read: Callable[[str], str],
    patterns: tuple[str, ...] = PYTEST_FILES,
) -> None:
    """Refuse a file pytest would collect as tests that ``checks.tests`` misses.

    Such a file is never selected, counted or named, so its tests would go unseen: any
    tracked Python file, anywhere, named as pytest names test files (``patterns``: its
    ``python_files``), or one under ``test_paths`` defining a ``test`` function or a
    ``Test`` class, that no ``checks.tests`` glob matches.
    """
    roots = tuple(f"{root.rstrip('/')}/" for root in checks.test_paths)
    for path in files:
        if path in tests or not path.endswith(".py"):
            continue
        name = PurePosixPath(path).name
        if any(fnmatchcase(name, pattern) for pattern in patterns):
            raise Doubt(f"{path} is named as a test file but matches no checks.tests glob")
        if name == "conftest.py" or not path.startswith(roots):
            continue
        try:
            tree = ast.parse(read(path), filename=path)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
            raise Doubt(f"{path} could not be read as Python: {type(error).__name__}") from None
        for node in tree.body:
            if (
                isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
                and node.name.startswith("test")
            ) or (isinstance(node, ast.ClassDef) and node.name.startswith("Test")):
                raise Doubt(f"{path} defines tests but matches no checks.tests glob")


#: The files pytest reads its options from, at the root (pytest also reads the dot-prefixed
#: ``.pytest.ini`` and ``.pytest.toml``).
PYTEST_SETTINGS = (
    "pyproject.toml",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    "setup.cfg",
    "tox.ini",
)


def _no_doctests(files: Iterable[str], read: Callable[[str], str]) -> None:
    """Refuse a selection when pytest is set to collect doctests, which it never names.

    ``--doctest-modules`` or ``--doctest-glob`` turn every module or text file into tests
    the import graph does not count: the scope is ``full``.
    """
    listed = set(files)
    for name in PYTEST_SETTINGS:
        if name in listed:
            try:
                text = read(name)
            except (OSError, UnicodeDecodeError) as error:
                raise Doubt(f"{name} could not be read: {type(error).__name__}") from None
            if "doctest-modules" in text or "doctest-glob" in text:
                raise Doubt(f"{name} has pytest collect doctests, which are not selected")


#: The pytest hooks by which a ``conftest.py`` collects tests from files of its choosing.
COLLECT_HOOKS = re.compile(r"\bdef\s+pytest_collect_(file|directory)\b")


def _no_collect_hooks(files: Iterable[str], read: Callable[[str], str]) -> None:
    """Refuse a selection when a ``conftest.py`` collects tests the selector never names."""
    for path in files:
        if PurePosixPath(path).name != "conftest.py":
            continue
        try:
            text = read(path)
        except (OSError, UnicodeDecodeError) as error:
            raise Doubt(f"{path} could not be read: {type(error).__name__}") from None
        hook = COLLECT_HOOKS.search(text)
        if hook is not None:
            raise Doubt(f"{path} collects tests itself (pytest_collect_{hook.group(1)})")


def _forces_full(path: str, checks: Checks) -> str | None:
    """Return why a change to ``path`` runs everything, or ``None``."""
    name = PurePosixPath(path).name.lower()
    lower = path.lower()
    if path == CONFIG_FILE or lower in CONTROL_FILES:
        return f"{path} holds settings the checks read"
    if lower.startswith(".github/") or any(lower.startswith(f"{f}/") for f in CONTROL_FOLDERS):
        return f"{path} is a workflow or control file"
    if any(fnmatchcase(name, pattern) for pattern in FULL_NAMES):
        return f"{path} decides how tests are found, built or run"
    if any(fnmatchcase(path, pattern) for pattern in checks.full):
        return f"{path} matches checks.full"
    if is_control(path):  # the gate's own rule, so the two never disagree
        return f"{path} is a hidden file or folder, or another control file to the merge gate"
    return None


def select(
    changes: Sequence[Change],
    files: Sequence[str],
    read: Callable[[str], str],
    checks: Checks,
    docs: Docs,
    doc_tests: Sequence[str] = (),
    code_dirs: Sequence[str] = (),
) -> Scope:
    """Return the scope of ``changes`` on a tree of ``files`` (see the module's rules)."""
    try:
        return _select(changes, files, read, checks, docs, doc_tests, code_dirs)
    except Doubt as doubt:
        return Scope("full", str(doubt))


def _select(
    changes: Sequence[Change],
    files: Sequence[str],
    read: Callable[[str], str],
    checks: Checks,
    docs: Docs,
    doc_tests: Sequence[str],
    code_dirs: Sequence[str],
) -> Scope:
    """Do :func:`select`'s work; every doubt is raised as :class:`Doubt`."""
    if not changes:
        raise Doubt("no changed file was read")
    for change in changes:  # a control file or a checks.full path runs everything first
        why = _forces_full(change.path, checks)
        if why is not None:
            raise Doubt(why)
    if all(is_document(change.path, docs, code_dirs) for change in changes):
        return Scope("docs", "every changed file is a document")
    tests = {path for path in files if any(fnmatchcase(path, p) for p in checks.tests)}
    if not tests:
        raise Doubt("no test file matches checks.tests")
    _no_stray_tests(files, tests, checks, read, _pytest_files(files, read))
    _no_doctests(files, read)
    _no_collect_hooks(files, read)
    graph = build(files, tests, checks, read)
    changed_tests: set[str] = set()
    changed_modules: set[str] = set()
    docs_changed = False
    for change in changes:
        path = change.path
        if not PLAIN.fullmatch(path):
            raise Doubt(f"{path!r} has a character a command line cannot carry plainly")
        why = _forces_full(path, checks)
        if why is not None:
            raise Doubt(why)
        if is_document(path, docs, code_dirs):
            docs_changed = True
            continue
        if change.status != "M":
            raise Doubt(f"{path} was added, removed or renamed ({change.status})")
        if path in tests:
            changed_tests.add(path)
        elif path in graph.imports:
            changed_modules.add(path)
        else:
            raise Doubt(f"{path} is not a document, a test or a module the graph knows")
    reached: dict[str, set[str]] = {
        test: closure(graph, test, conftests_above(test, files)) for test in sorted(tests)
    }
    picked: set[str] = set()
    # A changed test file selects itself and every test that imports it as a helper.
    for module in sorted(changed_modules | changed_tests):
        hits = {test for test, seen in reached.items() if module in seen}
        if not hits:
            raise Doubt(f"no test imports {module}: it may be reached another way")
        picked |= hits
    always: dict[str, str] = {}
    for test, seen in reached.items():
        if any(fnmatchcase(test, pattern) for pattern in checks.always):
            always[test] = "matches checks.always"
            continue
        for path in sorted(seen):
            if path in graph.reach:
                where = "" if path == test else f" through {path}"
                always[test] = f"uses {graph.reach[path]}{where}"
                break
        else:
            if not graph.imports.get(test):
                always[test] = "imports no module of the project: it may reach one another way"
    if docs_changed:
        for test in doc_tests:
            if test in tests:
                always.setdefault(test, "reads documents, and a document changed")
    if not picked:
        raise Doubt("code changed, but no test was selected for it")
    selected = picked | set(always)
    if selected == tests:
        raise Doubt("every test file is selected")
    for path in selected:
        if not PLAIN.fullmatch(path):
            raise Doubt(f"{path!r} has a character a command line cannot carry plainly")
    reasons = ", ".join(sorted(changed_tests | changed_modules)[:3])
    more = len(changed_tests | changed_modules) - 3
    return Scope(
        "selected",
        f"{reasons}{f' and {more} more' if more > 0 else ''} changed",
        tuple(sorted(selected)),
        tuple(sorted(always.items())),
        tuple(sorted(tests - selected)),
    )
