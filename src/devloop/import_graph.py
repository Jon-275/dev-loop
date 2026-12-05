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
#: The same in a test or a test helper, plus reading the files beside it and pytester.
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
}
#: Built-ins that run code held in a string, called by their bare name, in any file.
RUNS_TEXT = frozenset({"exec", "eval", "compile"})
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
        prefix = "" if root.rstrip("/") in ("", ".") else f"{root.rstrip('/')}/"
        if path.startswith(prefix) and path.endswith(".py"):
            parts = list(PurePosixPath(path[len(prefix) : -3]).parts)
            if parts and parts[-1] == "__init__":
                parts.pop()
            return ".".join(parts) if parts else None
    return None


def _from_base(node: ast.ImportFrom, name: str, package: str) -> str:
    """Return the module a ``from ... import`` names, its relative dots resolved."""
    base = node.module or ""
    if node.level:
        parts = package.split(".") if package else []
        if node.level - 1 >= len(parts):
            raise Doubt(f"a relative import in {name} goes above its top package")
        kept = parts[: len(parts) - (node.level - 1)]
        base = ".".join([*kept, base] if base else kept)
    return base


def star_imports(tree: ast.AST, name: str, is_package: bool) -> set[str]:
    """Return the modules ``tree`` imports everything from (``from p import *``)."""
    package = name if is_package else name.rpartition(".")[0]
    return {
        _from_base(node, name, package)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names)
    }


def exported(tree: ast.Module, name: str) -> list[str] | None:
    """Return a module's ``__all__``, or ``None`` when it sets none.

    A star import loads the submodules ``__all__`` names. It is read only when its one
    binding is ``__all__ = [...]`` at the top of the module, a literal list or tuple of
    text, never changed after; any other binding (imported, a loop, unpacked, changed in
    place) cannot be read: a doubt.
    """
    unread = Doubt(f"{name}'s __all__ is not one literal list, so a star import of it is unread")
    bindings: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "__all__":
            if not isinstance(node.ctx, ast.Load):
                bindings.append(node)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            bound = ((a.asname or a.name).split(".")[0] for a in node.names)
            if "__all__" in bound:
                raise unread  # from ._names import __all__
        elif isinstance(node, ast.Attribute | ast.Subscript) and (
            isinstance(node.value, ast.Name) and node.value.id == "__all__"
        ):
            raise unread  # __all__.append(...), __all__[0] = ... and the like
    if not bindings:
        return None
    only = next(
        (
            statement
            for statement in tree.body
            if isinstance(statement, ast.Assign) and statement.targets == bindings
        ),
        None,
    )
    if (
        only is not None
        and isinstance(only.value, ast.List | ast.Tuple)
        and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in only.value.elts)
    ):
        return [str(e.value) for e in only.value.elts if isinstance(e, ast.Constant)]
    raise unread


def imported(tree: ast.AST, name: str, is_package: bool) -> set[str]:
    """Return every module name ``tree`` may import, with each one's parent packages."""
    found: set[str] = set()
    package = name if is_package else name.rpartition(".")[0]
    unread = Doubt(f"{name}'s pytest_plugins is not a literal list, so it is unread")
    read_bindings: set[int] = set()  # the pytest_plugins names assigned in a form read below
    for node in ast.walk(tree):
        targets: list[str] = []
        # pytest_plugins bound any other way (imported, unpacked, a loop, changed in place)
        # cannot be read: a doubt. ast.walk visits an assignment before its target.
        if isinstance(node, ast.Name) and node.id == "pytest_plugins":
            if not isinstance(node.ctx, ast.Load) and id(node) not in read_bindings:
                raise unread
        elif isinstance(node, ast.Attribute | ast.Subscript) and (
            isinstance(node.value, ast.Name) and node.value.id == "pytest_plugins"
        ):
            raise unread  # pytest_plugins.append(...), pytest_plugins[0] = ... and the like
        elif isinstance(node, ast.Import | ast.ImportFrom) and any(
            (alias.asname or alias.name.split(".")[0]) == "pytest_plugins" for alias in node.names
        ):
            raise unread  # from p.names import PLUGINS as pytest_plugins
        bound = [
            t
            for t in (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target]
                if isinstance(node, ast.AnnAssign | ast.AugAssign)
                else []
            )
            if isinstance(t, ast.Name) and t.id == "pytest_plugins"
        ]
        if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign) and bound:
            read_bindings.update(id(t) for t in bound)
            # pytest_plugins = ["helper"] (or annotated, or +=): each name is imported, by
            # a string. Only a literal string, list or tuple of strings can be read.
            value = node.value
            items = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
            if value is not None and not all(
                isinstance(n, ast.Constant) and isinstance(n.value, str) for n in items
            ):
                raise unread
            targets = [
                n.value for n in items if isinstance(n, ast.Constant) and isinstance(n.value, str)
            ]
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = _from_base(node, name, package)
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
        if isinstance(node, ast.Name) and node.id in RUNS_TEXT:
            # Called, aliased (run = exec) or passed on: any use of the builtin by its
            # name. An attribute (re.compile, obj.eval) is another object's method.
            return f"{node.id}()"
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
    wherever it is, so its own imports and signs are part of the graph. With a test root
    at ``.``, any file may be a helper, so every file gets a test's checks.
    """
    graph = Graph()
    listed = set(files)
    source_roots = list(checks.sources)
    roots = [*source_roots, *checks.test_paths]
    # A test folder with an __init__.py is a package: its modules have its name too.
    packaged = {
        f"{root.rstrip('/')}/": f"{PurePosixPath(root).name}."
        for root in checks.test_paths
        if root.rstrip("/") not in ("", ".") and f"{root.rstrip('/')}/__init__.py" in listed
    }

    def qualified(path: str) -> str | None:
        """Return ``path``'s module name, with its test package's name when it has one."""
        name = module_name(path, roots)
        for prefix, package in packaged.items():
            if path == f"{prefix}__init__.py":
                return package.rstrip(".")  # the test folder's own __init__.py
            if (
                name is not None
                and path.startswith(prefix)
                and module_name(path, source_roots) is None
            ):
                return package + name
        return name

    def in_tests(path: str) -> bool:
        """Return whether ``path`` is under one of the test roots."""
        return any(
            path.startswith(f"{root.rstrip('/')}/")
            for root in checks.test_paths
            if root.rstrip("/") not in ("", ".")
        )

    def is_source(path: str) -> bool:
        """Return whether ``path`` is project code rather than a test, helper or conftest."""
        return (
            module_name(path, source_roots) is not None
            and path not in tests
            and not in_tests(path)
            and PurePosixPath(path).name != "conftest.py"
        )

    # A test root at "." holds every file, so any of them may be a test helper: each one
    # gets a test's checks (its strings read, every sign of reach counted).
    tests_at_root = any(root.rstrip("/") in ("", ".") for root in checks.test_paths)

    def checked_as_source(path: str) -> bool:
        """Return whether ``path`` gets a source module's checks rather than a test's."""
        return is_source(path) and not tests_at_root

    for path in sorted(listed):
        # A file has a name under every root that holds it (with sources at ".", a test
        # helper is both tests.helper and helper). pytest loads a conftest.py itself, so
        # it keeps only its first name, and two of them never claim one name.
        aliases = {qualified(path)}
        if PurePosixPath(path).name != "conftest.py":
            aliases |= {module_name(path, [root]) for root in roots}
        for name in {n for n in aliases if n is not None}:
            if name in graph.modules and graph.modules[name] != path:
                raise Doubt(f"module {name} is both {graph.modules[name]} and {path}")
            graph.modules[name] = path
    # Where source files live, to know a path to one written in a test. Sources at "."
    # are found by their top folders, and the source files at the root by name.
    flat = [r for r in source_roots if r.rstrip("/") in ("", ".")]
    source_prefixes = tuple(
        {f"{r.rstrip('/')}/" for r in source_roots if r not in flat}
        | {f"{path.split('/')[0]}/" for path in listed if flat and "/" in path and is_source(path)}
    )
    root_files = {path for path in listed if flat and "/" not in path and is_source(path)}
    conftests = {path for path in listed if PurePosixPath(path).name == "conftest.py"}
    todo = sorted(set(graph.modules.values()) | tests | conftests, reverse=True)
    queued = set(todo)
    while todo:
        path = todo.pop()
        try:
            text = read(path)
            name = qualified(path) or path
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
        for base in star_imports(tree, name, path.endswith("/__init__.py")):
            target = graph.modules.get(base)
            # A package beside the file, by its bare name, is what pytest's prepend
            # import mode loads; its __all__ and submodules are not looked up: a doubt.
            beside = (folder.joinpath(*base.split(".")) / "__init__.py").as_posix()
            if base and beside in listed and beside != target:
                raise Doubt(f"{path} star-imports {base}, a package beside it, which is unread")
            if target is None:
                continue  # not the project's: nothing of ours is loaded by it
            try:
                names = exported(ast.parse(read(target), filename=target), base) or []
            except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
                raise Doubt(f"{target} could not be read: {type(error).__name__}") from None
            edges.update(
                graph.modules[f"{base}.{n}"] for n in names if f"{base}.{n}" in graph.modules
            )
        if not checked_as_source(path):
            # pytest loads a packaged test's __init__.py files, folder by folder, upwards.
            above = folder
            while (init := (above / "__init__.py").as_posix()) in listed:
                if init != path:
                    edges.add(init)
                if init not in queued:
                    queued.add(init)
                    todo.append(init)
                if above == above.parent:
                    break
                above = above.parent
        sign = hidden_reach(tree, checked_as_source(path))
        if not checked_as_source(path):
            # A test names code by a string too: mock.patch("p.b.f"), a path to a file.
            for value in (n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)):
                if not isinstance(value, str) or len(value) > 300:
                    continue
                if sign is None and (value.startswith(source_prefixes) or value in root_files):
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
