"""The import graph of a project's modules and tests, read with :mod:`ast` (``[checks]``).

Nothing here runs git or reads the network: the caller passes the files and a reader.

- **Nodes** are the Python files under ``checks.sources`` and ``checks.test_paths``,
  named as Python imports them, and every test file and ``conftest.py``.
- **Edges** are every ``import`` anywhere in a file (inside a function or under
  ``TYPE_CHECKING`` too: more edges, never fewer), relative imports resolved, each
  module's parent packages, a helper beside a file by its bare name, the modules a
  ``pytest_plugins`` list names, and, in a test or a helper, a string that names a
  module of the project (``mock.patch("p.b.f")``).
- **Hidden reach** is a sign that a file reaches code past its edges: starting a
  process, importing by name, reading files beside it or by a path into the source
  tree. :mod:`devloop.selection` always runs a test whose closure has one.

Anything that cannot be read is :class:`Doubt`: the caller runs every test.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from devloop.config import Checks

#: Modules whose import, in a test or a test helper, means it starts a process.
PROCESS_MODULES = frozenset({"subprocess", "runpy", "pty", "multiprocessing", "pexpect"})
#: Names that, written anywhere in a file, mean it starts Python or imports by name.
SOURCE_NAMES = frozenset(
    {
        "executable",
        "import_module",
        "__import__",
        "entry_points",
        "run_path",
        "run_module",
        "spec_from_file_location",
        "exec_module",
        "resolve_name",
        "locate",
    }
)
#: The same in a test or a test helper, plus reading the files beside it, pytester, and
#: running code held in a string (``exec``, ``eval``, ``compile``).
TEST_NAMES = SOURCE_NAMES | {
    "__file__",
    "system",
    "popen",
    "importorskip",
    "pytester",
    "spawnv",
    "execv",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "exec",
    "eval",
    "compile",
}
#: The start of a name that, in a test or a helper, starts a process.
PROCESS_PREFIXES = ("execv", "execl", "spawn", "posix_spawn")


@dataclass
class Graph:
    """Modules by name, each file's imports, and each file's sign of hidden reach."""

    modules: dict[str, str] = field(default_factory=dict)
    imports: dict[str, set[str]] = field(default_factory=dict)
    reach: dict[str, str] = field(default_factory=dict)


class Doubt(Exception):
    """A reason to run every test."""


def module_name(path: str, roots: Sequence[str]) -> str | None:
    """Return the dotted module name of ``path`` under the first root holding it."""
    for root in roots:
        if path.startswith(f"{root.rstrip('/')}/") and path.endswith(".py"):
            parts = list(PurePosixPath(path[len(root.rstrip("/")) + 1 : -3]).parts)
            if parts and parts[-1] == "__init__":
                parts.pop()
            return ".".join(parts) if parts else None
    return None


def imported(tree: ast.AST, name: str, is_package: bool) -> set[str]:
    """Return every module name ``tree`` may import, with each one's parent packages."""
    found: set[str] = set()
    package = name if is_package else name.rpartition(".")[0]
    for node in ast.walk(tree):
        targets: list[str] = []
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytest_plugins" for t in node.targets
        ):
            # pytest_plugins = ["helper"]: each name is imported, by a string.
            targets = [
                n.value
                for n in ast.walk(node.value)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            ]
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                if node.level - 1 >= len(parts):
                    raise Doubt(f"a relative import in {name} goes above its top package")
                kept = parts[: len(parts) - (node.level - 1)]
                base = ".".join([*kept, base] if base else kept)
            targets = [base] + [
                f"{base}.{alias.name}" if base else alias.name for alias in node.names
            ]
        for target in targets:
            pieces = target.split(".")
            found.update(".".join(pieces[: i + 1]) for i in range(len(pieces)) if pieces[0])
    return found


def hidden_reach(tree: ast.AST, is_source: bool) -> str | None:
    """Return the first sign that code in ``tree`` reaches past the import graph, or ``None``.

    In a source module: starting Python (``sys.executable``, ``runpy``) or importing by
    name. In a test or a helper also: importing a process module, ``os.system``,
    ``os.popen``, ``os.exec*`` and ``os.spawn*``, ``__file__``, and pytester.
    """
    names = SOURCE_NAMES if is_source else TEST_NAMES
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            modules = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
            )
            for module in modules:
                if module.split(".")[0] in PROCESS_MODULES and (not is_source or module == "runpy"):
                    return f"import {module}"
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in names or (
                        not is_source and alias.name.startswith(PROCESS_PREFIXES)
                    ):
                        return alias.name
        if (
            not is_source
            and isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "os"
        ):
            return "getattr(os, ...)"
        word = None
        if isinstance(node, ast.Name):
            word = node.id
        elif isinstance(node, ast.Attribute):
            word = node.attr
        elif isinstance(node, ast.arg):
            word = node.arg
        if word is not None and (
            word in names or (not is_source and word.startswith(PROCESS_PREFIXES))
        ):
            return word
    return None


def _beside(folder: PurePosixPath, found: str, listed: set[str]) -> set[str]:
    """Return the files beside ``folder`` that a bare import of ``found`` may load.

    pytest's prepend import mode puts a test's own folder on the path, so ``import h``
    or ``import h.sub`` may load ``h.py``, or the package ``h/`` and its modules.
    """
    parts = found.split(".")
    hits = set()
    for end in range(1, len(parts) + 1):
        stem = folder.joinpath(*parts[:end])
        for candidate in (f"{stem.as_posix()}.py", f"{stem.as_posix()}/__init__.py"):
            if candidate in listed:
                hits.add(candidate)
    return hits


def build(
    files: Iterable[str], tests: set[str], checks: Checks, read: Callable[[str], str]
) -> Graph:
    """Return the import graph of every module under the roots, and of every test file.

    ``files`` is read once. A helper found beside a test by its bare name is parsed too,
    wherever it is, so its own imports and signs are part of the graph.
    """
    graph = Graph()
    listed = set(files)
    source_roots = list(checks.sources)
    roots = [*source_roots, *checks.test_paths]
    for path in sorted(listed):
        name = module_name(path, roots)
        if name is not None:
            if name in graph.modules and graph.modules[name] != path:
                raise Doubt(f"module {name} is both {graph.modules[name]} and {path}")
            graph.modules[name] = path
    conftests = {path for path in listed if PurePosixPath(path).name == "conftest.py"}
    todo = sorted(set(graph.modules.values()) | tests | conftests, reverse=True)
    queued = set(todo)
    while todo:
        path = todo.pop()
        try:
            text = read(path)
            name = module_name(path, roots) or path
            tree = ast.parse(text, filename=path)
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
            raise Doubt(f"{path} could not be read as Python: {type(error).__name__}") from None
        if name == path and any(
            isinstance(node, ast.ImportFrom) and node.level for node in ast.walk(tree)
        ):
            # Outside the roots the file has no package to import relative to.
            raise Doubt(f"{path} imports relatively, outside checks.sources and test_paths")
        edges = set()
        folder = PurePosixPath(path).parent
        for found in imported(tree, name, path.endswith("/__init__.py")):
            if found in graph.modules:
                edges.add(graph.modules[found])
            # A helper beside the file, by its bare name (pytest's prepend import mode).
            for beside in _beside(folder, found, listed) - {path}:
                edges.add(beside)
                if beside not in queued:
                    queued.add(beside)
                    todo.append(beside)
        is_source = module_name(path, source_roots) is not None and path not in tests
        sign = hidden_reach(tree, is_source)
        if not is_source:
            # A test names code by a string too: mock.patch("p.b.f"), a path to a file.
            for value in (n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)):
                if not isinstance(value, str) or len(value) > 300:
                    continue
                if sign is None and value.startswith(
                    tuple(f"{r.rstrip('/')}/" for r in source_roots)
                ):
                    sign = "a path into the source tree"
                pieces = value.split(":")[0].split(".")
                for end in range(1, len(pieces) + 1):  # the module and its parent packages
                    if ".".join(pieces[:end]) in graph.modules:
                        edges.add(graph.modules[".".join(pieces[:end])])
        graph.imports[path] = edges
        if sign is not None:
            graph.reach[path] = sign
    return graph


def conftests_above(path: str, files: Iterable[str]) -> set[str]:
    """Return every ``conftest.py`` in ``path``'s folder and each folder above it."""
    listed = set(files)
    found = set()
    for folder in PurePosixPath(path).parents:
        candidate = (folder / "conftest.py").as_posix()
        if candidate in listed:
            found.add(candidate)
    return found


def closure(graph: Graph, start: str, also: Iterable[str] = ()) -> set[str]:
    """Return every file ``start`` (and ``also``) imports, directly or through others.

    ``start`` and ``also`` are in it: a test's ``conftest.py`` files are passed in
    ``also``, since pytest loads them for the test and their imports are its own.
    """
    seen = {start, *also}
    todo = list(seen)
    while todo:
        for nxt in graph.imports.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen
