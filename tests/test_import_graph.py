"""The import graph: every edge a test can reach code by, and every sign it reaches past them.

"More edges, never fewer": an edge too many only runs a test more; one too few lets a
change skip a test that would fail. What cannot be read is a doubt, never "no edges".
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from devloop.config import Checks
from devloop.import_graph import (
    Doubt,
    build,
    closure,
    conftests_above,
    hidden_reach,
    imported,
    module_name,
)

ROOT = Path(__file__).resolve().parents[1]
CHECKS = Checks(sources=("src",))


def test_a_file_is_named_as_python_imports_it() -> None:
    assert module_name("src/p/a.py", ["src"]) == "p.a"
    assert module_name("src/p/__init__.py", ["src"]) == "p"
    assert module_name("tests/helper.py", ["src", "tests"]) == "helper"
    assert module_name("scripts/x.py", ["src"]) is None


@pytest.mark.parametrize(
    ("text", "name", "package", "want"),
    [
        ("import a.b.c\n", "x", False, {"a", "a.b", "a.b.c"}),
        ("from a.b import c\n", "x", False, {"a", "a.b", "a.b.c"}),
        ("def f():\n    import a\n", "x", False, {"a"}),
        ("from . import b\n", "p.a", False, {"p", "p.b"}),
        ("from .q import r\n", "p", True, {"p", "p.q", "p.q.r"}),
        ('pytest_plugins = ["plug", "p.fix"]\n', "conftest", False, {"plug", "p", "p.fix"}),
        ('pytest_plugins: list[str] = ["plug"]\n', "conftest", False, {"plug"}),
        ('pytest_plugins = ["plug"]\npytest_plugins += ("q",)\n', "conftest", False, {"plug", "q"}),
        ('pytest_plugins = "plug"\n', "conftest", False, {"plug"}),
    ],
)
def test_every_import_is_an_edge_with_its_parent_packages(
    text: str, name: str, package: bool, want: set[str]
) -> None:
    assert imported(ast.parse(text), name, package) == want


@pytest.mark.parametrize(
    ("text", "name", "package"),
    [
        ("from ... import x\n", "p.a", False),
        ("from .. import x\n", "p.a", False),  # one level above p: there is none
        ("from . import x\n", "conftest", False),  # a top-level module has no package
    ],
)
def test_a_relative_import_above_the_top_package_is_a_doubt(
    text: str, name: str, package: bool
) -> None:
    with pytest.raises(Doubt):
        imported(ast.parse(text), name, package)


@pytest.mark.parametrize(
    "text",
    [
        "pytest_plugins = make()\n",
        'pytest_plugins: list[str] = ["plug", NAME]\n',
        "pytest_plugins += EXTRA\n",
        "from p.names import PLUGINS as pytest_plugins\n",
        "import pytest_plugins\n",
        "pytest_plugins, other = ['plug'], 1\n",
        "for pytest_plugins in [['plug']]:\n    pass\n",
        "pytest_plugins = ['plug']\npytest_plugins.append('q')\n",
        "pytest_plugins = ['plug']\npytest_plugins[0] = 'q'\n",
    ],
)
def test_a_pytest_plugins_that_is_not_a_literal_list_is_a_doubt(text: str) -> None:
    with pytest.raises(Doubt, match="pytest_plugins"):
        imported(ast.parse(text), "conftest", False)


def test_a_relative_import_outside_the_roots_is_a_doubt() -> None:
    tree = {"src/p/__init__.py": "", "elsewhere/test_r.py": "from . import helper\n"}
    with pytest.raises(Doubt, match="relatively"):
        build(sorted(tree), {"elsewhere/test_r.py"}, CHECKS, tree.__getitem__)


@pytest.mark.parametrize(
    ("text", "sign"),
    [
        ("import subprocess\n", "import subprocess"),
        ("import os\nos.system('x')\n", "system"),
        ("import os\nos.posix_spawn('x', [], {})\n", "posix_spawn"),
        ("import os\ngetattr(os, 'system')\n", "getattr(os, ...)"),
        ("import sys\nX = sys.executable\n", "executable"),
        ("from importlib import import_module\n", "import_module"),
        ("from pathlib import Path\nP = Path(__file__)\n", "__file__"),
        ("def test_x(pytester):\n    pass\n", "pytester"),
        ("import p.a\ndef test_x():\n    exec('from p import b')\n", "exec()"),
        ("X = eval('1')\n", "eval()"),
        ("from os import posix_spawn\n", "posix_spawn"),
    ],
)
def test_a_test_that_reaches_past_its_imports_is_seen(text: str, sign: str) -> None:
    assert hidden_reach(ast.parse(text), is_source=False) == sign


def test_a_source_module_counts_only_starting_python_or_importing_by_name() -> None:
    assert hidden_reach(ast.parse("import subprocess\n"), is_source=True) is None
    assert hidden_reach(ast.parse("import runpy\n"), is_source=True) == "import runpy"
    text = "import pkgutil\npkgutil.resolve_name('p:x')\n"
    assert hidden_reach(ast.parse(text), is_source=True) == "resolve_name"


TREE = {
    "src/p/__init__.py": "",
    "src/p/a.py": "from p import b\n",
    "src/p/b.py": "x = 1\n",
    "tests/conftest.py": "import p.b\n",
    "tests/sub/helper.py": "import p.a\n",
    "tests/sub/test_s.py": "import helper\n",
    "tests/test_str.py": "def test_x(mocker):\n    mocker.patch('p.b.x')\n",
    "tests/test_path.py": "T = 'src/p/b.py'\n",
}


def test_a_test_reaches_through_helpers_beside_it_and_its_conftest() -> None:
    tests = {path for path in TREE if "/test_" in path}
    graph = build(sorted(TREE), tests, CHECKS, TREE.__getitem__)
    seen = closure(graph, "tests/sub/test_s.py", conftests_above("tests/sub/test_s.py", TREE))
    assert {"tests/sub/helper.py", "src/p/a.py", "src/p/b.py", "tests/conftest.py"} <= seen
    assert "src/p/b.py" in closure(graph, "tests/test_str.py")  # named by a string
    assert graph.reach["tests/test_path.py"] == "a path into the source tree"


@pytest.mark.parametrize(
    "extra", [{"src/p/c.py": "def ("}, {"tests/p/a.py": "x = 1\n"}, {"src/p/d.py": b"\xff"}]
)
def test_a_file_that_cannot_be_read_or_a_module_in_two_places_is_a_doubt(
    extra: dict[str, object],
) -> None:
    tree: dict[str, object] = {**TREE, **extra}

    def read(path: str) -> str:
        """Return a file's text, as a checkout's would be decoded."""
        value = tree[path]
        return value.decode("utf-8") if isinstance(value, bytes) else str(value)

    with pytest.raises(Doubt):
        build(sorted(tree), set(), Checks(sources=("src",), test_paths=("tests",)), read)


def test_on_this_repository_the_graph_holds_every_module_a_test_really_imports() -> None:
    """The oracle: import each test file for real and compare with the graph's closure.

    "More edges, never fewer": a first-party module a test file loads that its closure
    misses would let a change to it go unselected.
    """
    script = ROOT / "tests" / "selection_oracle.py"
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, check=True, cwd=ROOT
    )
    missed = json.loads(result.stdout)
    assert missed["checked"] > 50
    assert missed["missed"] == {}


def test_files_given_once_as_an_iterator_still_give_every_edge() -> None:
    tests = {path for path in TREE if "/test_" in path}
    graph = build(iter(sorted(TREE)), tests, CHECKS, TREE.__getitem__)
    seen = closure(graph, "tests/sub/test_s.py", conftests_above("tests/sub/test_s.py", TREE))
    assert {"tests/sub/helper.py", "tests/conftest.py"} <= seen


def test_a_helper_package_beside_a_test_and_what_it_imports_are_edges() -> None:
    tree = {
        "src/p/__init__.py": "",
        "src/p/b.py": "x = 1\n",
        "elsewhere/test_e.py": "import helpers.tools\n",
        "elsewhere/helpers/__init__.py": "",
        "elsewhere/helpers/tools.py": "import p.b\n",
    }
    graph = build(sorted(tree), {"elsewhere/test_e.py"}, CHECKS, tree.__getitem__)
    seen = closure(graph, "elsewhere/test_e.py")
    assert {"elsewhere/helpers/__init__.py", "elsewhere/helpers/tools.py", "src/p/b.py"} <= seen


def test_a_module_named_by_a_string_brings_its_parent_packages() -> None:
    tree = {"src/p/__init__.py": "", "src/p/b.py": "", "tests/test_m.py": "T = 'p.b.f'\n"}
    graph = build(sorted(tree), {"tests/test_m.py"}, CHECKS, tree.__getitem__)
    assert {"src/p/__init__.py", "src/p/b.py"} <= closure(graph, "tests/test_m.py")


@pytest.mark.parametrize("is_source", [True, False])
@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("run = exec\nrun('from p import b')\n", "exec()"),
        ("def call(f):\n    return f('1')\nX = call(eval)\n", "eval()"),
        ("import re\nX = re.compile('x')\n", None),
        ("def f(m):\n    return m.eval('x')\n", None),
    ],
)
def test_any_use_of_the_builtins_that_run_text_is_hidden_reach(
    text: str, want: str | None, is_source: bool
) -> None:
    assert hidden_reach(ast.parse(text), is_source=is_source) == want


def test_running_code_from_text_is_hidden_reach_in_sources_too_but_only_the_builtins() -> None:
    assert hidden_reach(ast.parse("exec('from p import b')\n"), is_source=True) == "exec()"
    for text in ("import re\nX = re.compile('x')\n", "def f(m):\n    return m.eval()\n"):
        assert hidden_reach(ast.parse(text), is_source=True) is None, text
        assert hidden_reach(ast.parse(text), is_source=False) is None, text


STAR = {
    "src/p/__init__.py": "__all__ = ['b']\n",
    "src/p/b.py": "x = 1\n",
    "src/p/c.py": "y = 1\n",
    "tests/test_star.py": "from p import *\n",
}


def test_a_star_import_brings_the_submodules_all_names() -> None:
    graph = build(sorted(STAR), {"tests/test_star.py"}, CHECKS, STAR.__getitem__)
    seen = closure(graph, "tests/test_star.py")
    assert "src/p/b.py" in seen and "src/p/c.py" not in seen


def test_a_star_import_of_an_unreadable_all_is_a_doubt() -> None:
    tree = dict(STAR, **{"src/p/__init__.py": "__all__ = ['b'] + EXTRA\n"})
    with pytest.raises(Doubt, match="__all__"):
        build(sorted(tree), {"tests/test_star.py"}, CHECKS, tree.__getitem__)


@pytest.mark.parametrize(
    "init",
    [
        "__all__ = ['b']\n__all__ += ['c']\n",
        "__all__ = ['b']\n__all__.append('c')\n",
        "__all__ = ['b']\nif FLAG:\n    __all__ = ['b', 'c']\n",
        "if FLAG:\n    __all__ = ['b']\n",
        "from ._names import __all__\n",
        "for __all__ in [['b']]:\n    pass\n",
        "__all__ = ['b']\n__all__[0] = 'c'\n",
    ],
)
def test_an_all_changed_after_it_is_set_is_a_doubt(init: str) -> None:
    tree = dict(STAR, **{"src/p/__init__.py": init})
    with pytest.raises(Doubt, match="__all__"):
        build(sorted(tree), {"tests/test_star.py"}, CHECKS, tree.__getitem__)


def test_a_packaged_test_brings_the_init_files_pytest_loads() -> None:
    tree = {
        "src/p/__init__.py": "",
        "src/p/b.py": "",
        "src/p/other.py": "",
        "tests/sub/__init__.py": "import p.b\n",
        "tests/sub/test_x.py": "import p.other\n",
    }
    graph = build(sorted(tree), {"tests/sub/test_x.py"}, CHECKS, tree.__getitem__)
    assert {"tests/sub/__init__.py", "src/p/b.py"} <= closure(graph, "tests/sub/test_x.py")


def test_a_relative_import_in_a_packaged_tests_folder_is_an_edge() -> None:
    tree = {
        "src/p/__init__.py": "",
        "tests/__init__.py": "",
        "tests/helper.py": "import p\n",
        "tests/test_r.py": "from . import helper\n",
    }
    graph = build(sorted(tree), {"tests/test_r.py"}, CHECKS, tree.__getitem__)
    assert "tests/helper.py" in closure(graph, "tests/test_r.py")


def test_a_packaged_tests_folders_own_init_is_its_package() -> None:
    tree = {
        "src/p/__init__.py": "",
        "tests/__init__.py": "from . import helper\n",
        "tests/helper.py": "import p\n",
        "tests/test_r.py": "x = 1\n",
    }
    graph = build(sorted(tree), {"tests/test_r.py"}, CHECKS, tree.__getitem__)
    assert graph.modules["tests"] == "tests/__init__.py"
    assert "src/p/__init__.py" in closure(graph, "tests/test_r.py")


def test_an_init_reached_by_an_import_brings_the_inits_above_it() -> None:
    tree = {
        "src/p/__init__.py": "",
        "src/p/b.py": "",
        "tests/sub/__init__.py": "import p.b\n",
        "tests/sub/deeper/__init__.py": "",
        "tests/test_a.py": "from sub import deeper\n",
    }
    graph = build(sorted(tree), {"tests/test_a.py"}, CHECKS, tree.__getitem__)
    assert "tests/sub/__init__.py" in graph.imports["tests/sub/deeper/__init__.py"]


def test_a_flat_layout_with_sources_at_the_root_names_its_modules() -> None:
    tree = {"p/__init__.py": "", "p/a.py": "", "tests/test_a.py": "import p.a\n"}
    flat = Checks(sources=(".",))
    assert module_name("p/a.py", ["."]) == "p.a"
    graph = build(sorted(tree), {"tests/test_a.py"}, flat, tree.__getitem__)
    assert "p/a.py" in closure(graph, "tests/test_a.py")


def test_a_flat_layout_names_test_helpers_by_their_test_root_too() -> None:
    tree = {
        "p/__init__.py": "",
        "p/a.py": "",
        "conftest.py": "TARGET = 'p.a.f'\n",
        "tests/conftest.py": "",
        "tests/helper.py": "import p\n",
        "tests/sub/test_h.py": "import helper\n",
        "tests/test_path.py": "TEXT = open('p/a.py').read()\n",
        "m.py": "",
        "tests/test_m.py": "TEXT = open('m.py').read()\n",
    }
    flat = Checks(sources=(".",), test_paths=("tests",))
    graph = build(
        sorted(tree),
        {"tests/sub/test_h.py", "tests/test_path.py", "tests/test_m.py"},
        flat,
        tree.__getitem__,
    )
    assert "tests/helper.py" in closure(graph, "tests/sub/test_h.py")
    # The root conftest.py is a test file, not source: its strings and signs are read.
    assert "p/a.py" in graph.imports["conftest.py"]
    assert graph.reach["tests/test_path.py"] == "a path into the source tree"
    assert graph.reach["tests/test_m.py"] == "a path into the source tree"


def test_a_star_import_of_a_package_beside_the_test_is_a_doubt() -> None:
    """In prepend mode pytest loads ``helpers/`` beside the test; its __all__ is unread."""
    tree = {
        "src/p/__init__.py": "",
        "src/p/b.py": "",
        "tests/sub/helpers/__init__.py": "__all__ = ['tools']\n",
        "tests/sub/helpers/tools.py": "import p.b\n",
        "tests/sub/test_x.py": "from helpers import *\n",
    }
    with pytest.raises(Doubt, match="beside"):
        build(sorted(tree), {"tests/sub/test_x.py"}, CHECKS, tree.__getitem__)


def test_with_a_test_root_at_the_top_every_file_gets_a_test_s_checks() -> None:
    """Any file may be a helper there: its strings are edges and its signs count."""
    tree = {
        "p/__init__.py": "",
        "p/b.py": "",
        "helpers.py": "from unittest import mock\nPATCH = mock.patch('p.b.f')\nimport subprocess\n",
        "test_a.py": "import helpers\n",
    }
    flat = Checks(sources=(".",), test_paths=(".",))
    graph = build(sorted(tree), {"test_a.py"}, flat, tree.__getitem__)
    assert "p/b.py" in closure(graph, "test_a.py")
    assert graph.reach["helpers.py"] == "import subprocess"
