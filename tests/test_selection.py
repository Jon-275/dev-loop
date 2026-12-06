"""Test selection by the module import graph: any doubt runs everything.

End state first: for any graph and any change, the scope is ``full``, or the selection
holds every test whose imports reach a changed module and every changed test, and the
selected and deselected files add up to every test file.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Mapping, Sequence

import pytest

from devloop import selection
from devloop.config import Checks, Docs
from devloop.gate import rules as gate
from devloop.selection import Change, Scope, select

CHECKS = Checks(sources=("src",))


def _scope(
    tree: Mapping[str, str],
    *changed: str,
    status: str = "M",
    full: tuple[str, ...] = (),
    test_paths: tuple[str, ...] = ("tests",),
    tests: tuple[str, ...] = Checks(sources=()).tests,
) -> Scope:
    """Select for ``changed`` on a tree given as {path: text}."""
    checks = Checks(sources=("src",), full=full, test_paths=test_paths, tests=tests)
    return select(
        [Change(status, path) for path in changed], sorted(tree), tree.__getitem__, checks, Docs()
    )


TREE = {
    "src/p/__init__.py": "",
    "src/p/a.py": "from p import b\n",
    "src/p/b.py": "import json\n",
    "src/p/c.py": "def f():\n    from . import b\n",
    "src/p/lone.py": "x = 1\n",
    "src/p/other.py": "x = 1\n",
    "tests/helpers.py": "import p.c\n",
    "tests/test_a.py": "from p.a import x\n",
    "tests/test_b.py": "import p.b\n",
    "tests/test_c.py": "import helpers\n",
    "tests/test_none.py": "import p.other\n",
    "README.md": "# r\n",
}


def test_a_change_selects_every_test_that_reaches_it_and_no_other() -> None:
    scope = _scope(TREE, "src/p/b.py")
    assert scope.kind == "selected"
    # a imports b; c imports b inside a function; helpers imports c.
    assert scope.selected == ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py")
    assert scope.deselected == ("tests/test_none.py",)
    assert scope.total == 4


def test_a_change_to_a_package_s_init_reaches_every_module_in_it() -> None:
    scope = _scope(
        dict(TREE, **{"tests/test_x.py": "import json\nimport os.path\n"}), "src/p/__init__.py"
    )
    assert scope.kind == "full" and scope.reason == "every test file is selected"
    tree = dict(TREE, **{"src/q/__init__.py": "", "tests/test_q.py": "import q\n"})
    assert set(_scope(tree, "src/p/__init__.py").deselected) == {"tests/test_q.py"}


@pytest.mark.parametrize(
    ("changed", "status", "why"),
    [
        ("pyproject.toml", "M", "decides how tests are found"),
        ("tests/conftest.py", "M", "decides how tests are found"),
        ("uv.lock", "M", "holds settings"),
        ("devloop.toml", "M", "holds settings"),
        (".github/workflows/ci.yml", "M", "workflow or control"),
        ("src/p/new.py", "A", "added, removed or renamed"),
        ("src/p/a.py", "D", "added, removed or renamed"),
        ("scripts/x.py", "M", "not a document, a test or a module"),
        ("src/p/data.json", "M", "not a document, a test or a module"),
        ("src/p/lone.py", "M", "no test imports src/p/lone.py"),
        ("src/p/a b.py", "M", "command line"),
    ],
)
def test_every_doubt_runs_everything_and_says_why(changed: str, status: str, why: str) -> None:
    tree = dict(TREE, **{changed: "x = 1\n"}) if status != "D" else TREE
    scope = _scope(tree, changed, status=status)
    assert scope.kind == "full" and why in scope.reason, scope.reason


@pytest.mark.parametrize("path", [".pytest.ini", ".pytest.toml", "tests/.pytest.ini"])
def test_a_dot_pytest_settings_file_runs_everything_even_when_docs_name_it(path: str) -> None:
    """A dot-prefixed pytest settings file runs everything, even when ``docs.files`` names it."""
    tree = dict(TREE, **{path: "[pytest]\n"})
    docs = Docs(files=("*.md", "*.ini", "*.toml", "tests/*"))
    scope = select([Change("M", path)], sorted(tree), tree.__getitem__, CHECKS, docs)
    assert scope.kind == "full" and "decides how tests are found" in scope.reason, scope


def test_a_file_that_is_not_python_or_a_module_in_two_places_runs_everything() -> None:
    assert "could not be read" in _scope(dict(TREE, **{"src/p/b.py": "def ("}), "src/p/a.py").reason
    twice = dict(TREE, **{"tests/p/a.py": ""})
    assert "both" in _scope(twice, "src/p/a.py", test_paths=("tests",)).reason


def test_checks_full_adds_paths_and_documents_alone_are_docs() -> None:
    assert _scope(TREE, "src/p/b.py", full=("src/p/*",)).reason == "src/p/b.py matches checks.full"
    assert _scope(TREE, "README.md").kind == "docs"


def test_a_test_that_starts_a_process_or_reads_files_beside_it_always_runs() -> None:
    tree = dict(
        TREE,
        **{
            "tests/test_cli.py": "import subprocess\n",
            "tests/test_file.py": "from pathlib import Path\nROOT = Path(__file__)\n",
            "tests/test_via.py": "import runner\n",
            "tests/runner.py": "import sys\ndef go():\n    return sys.executable\n",
            "tests/test_pyt.py": "def test_x(pytester):\n    pass\n",
        },
    )
    scope = _scope(tree, "src/p/b.py")
    always = dict(scope.always)
    assert always["tests/test_cli.py"] == "uses import subprocess"
    assert always["tests/test_file.py"] == "uses __file__"
    assert always["tests/test_via.py"] == "uses executable through tests/runner.py"
    assert always["tests/test_pyt.py"] == "uses pytester"
    assert set(always) <= set(scope.selected)
    assert "tests/test_none.py" in scope.deselected


def test_a_source_module_that_starts_python_makes_its_tests_always_run() -> None:
    tree = dict(TREE, **{"src/p/b.py": "import sys\nCMD = [sys.executable, '-m', 'p']\n"})
    scope = _scope(tree, "src/p/a.py")
    assert dict(scope.always)["tests/test_b.py"] == "uses executable through src/p/b.py"
    tree = dict(TREE, **{"src/p/b.py": "import subprocess\n"})  # git and the like: not first-party
    assert _scope(tree, "src/p/a.py").always == ()


def test_documents_beside_code_add_the_tests_that_read_documents() -> None:
    tree = dict(TREE, **{"tests/test_other.py": "import p.other\n"})
    scope = select(
        [Change("M", "src/p/b.py"), Change("M", "README.md")],
        sorted(tree),
        tree.__getitem__,
        Checks(sources=("src",)),
        Docs(),
        doc_tests=("tests/test_none.py",),
    )
    assert dict(scope.always)["tests/test_none.py"] == "reads documents, and a document changed"
    assert scope.kind == "selected" and scope.deselected == ("tests/test_other.py",)


def _random_tree(rng: random.Random) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Return a random package and tests, and each file's direct first-party imports."""
    count = rng.randint(1, 8)
    modules = [f"m{i}" for i in range(count)]
    tree = {"src/q/__init__.py": ""}
    edges: dict[str, set[str]] = {"src/q/__init__.py": set()}
    for name in modules:
        picks = {other for other in modules if other != name and rng.random() < 0.3}
        style = rng.choice(
            [
                "import q.{0}",
                "from q import {0}",
                "from . import {0}",
                "def f():\n    from q.{0} import x",
            ]
        )
        tree[f"src/q/{name}.py"] = (
            "".join(style.format(p) + "\n" for p in sorted(picks)) or "x = 1\n"
        )
        edges[f"src/q/{name}.py"] = {f"src/q/{p}.py" for p in picks} | {"src/q/__init__.py"}
    for i in range(rng.randint(1, 6)):
        picks = {m for m in modules if rng.random() < 0.3}
        tree[f"tests/test_{i}.py"] = "".join(f"import q.{p}\n" for p in sorted(picks)) or "x = 1\n"
        edges[f"tests/test_{i}.py"] = {f"src/q/{p}.py" for p in picks} | (
            {"src/q/__init__.py"} if picks else set()
        )
    return tree, edges


def _reach(edges: Mapping[str, set[str]], start: str) -> set[str]:
    """Return everything ``start`` reaches in ``edges``, and ``start``."""
    seen, todo = {start}, [start]
    while todo:
        for nxt in edges.get(todo.pop(), set()) - seen:
            seen.add(nxt)
            todo.append(nxt)
    return seen


@pytest.mark.parametrize("seed", range(40))
def test_end_state_for_any_graph_and_change_nothing_reached_is_ever_deselected(seed: int) -> None:
    """The property: full, or a superset of the true selection; every file counted once.

    Adding a changed path never turns ``full`` into ``selected``, and never shrinks the
    selection.
    """
    rng = random.Random(seed)
    for _ in range(25):
        tree, edges = _random_tree(rng)
        paths = sorted(p for p in tree if p != "src/q/__init__.py")
        changed = rng.sample(paths, rng.randint(1, min(3, len(paths))))
        tests = {p for p in tree if p.startswith("tests/test_")}
        scope = _scope(tree, *changed)
        assert scope.kind in ("selected", "full")
        if scope.kind == "selected":
            must = {t for t in tests if any(c in _reach(edges, t) for c in changed)}
            assert must <= set(scope.selected), (changed, scope)
            assert set(scope.selected) | set(scope.deselected) == tests
            assert not set(scope.selected) & set(scope.deselected)
        more = _scope(tree, *changed, *[p for p in paths if p not in changed][:1])
        if scope.kind == "full":
            assert more.kind == "full"
        elif more.kind == "selected":
            assert set(scope.selected) <= set(more.selected)


def test_a_test_that_imports_no_project_module_always_runs() -> None:
    """It may reach the code by a string (mock.patch, monkeypatch, resolve_name)."""
    tree = dict(TREE, **{"tests/test_str.py": "def test_x(monkeypatch):\n    pass\n"})
    scope = _scope(tree, "src/p/b.py")
    assert dict(scope.always)["tests/test_str.py"].startswith("imports no module of the project")


def test_a_fixture_in_conftest_carries_its_imports_to_the_tests_below_it() -> None:
    fixture = "import pytest\n@pytest.fixture\ndef thing():\n    import p.lone\n"
    tree = dict(
        TREE,
        **{
            "tests/sub/conftest.py": fixture,
            "tests/sub/test_fix.py": "import p.other\ndef test_x(thing):\n    pass\n",
        },
    )
    scope = _scope(tree, "src/p/lone.py")
    assert scope.selected == ("tests/sub/test_fix.py",)
    plugins = dict(
        TREE,
        **{
            "tests/sub/conftest.py": 'pytest_plugins = ["plug"]\n',
            "tests/plug.py": "import p.lone\n",
            "tests/sub/test_fix.py": "import p.other\n",
        },
    )
    assert _scope(plugins, "src/p/lone.py").selected == ("tests/sub/test_fix.py",)


def test_a_changed_test_file_selects_the_tests_that_import_it() -> None:
    tree = dict(
        TREE,
        **{
            "tests/test_const.py": "import p.other\nVALUE = 1\n",
            "tests/test_user.py": "from test_const import VALUE\n",
        },
    )
    scope = _scope(tree, "tests/test_const.py")
    assert {"tests/test_const.py", "tests/test_user.py"} <= set(scope.selected)


def test_a_helper_beside_a_test_by_its_bare_name_is_an_edge() -> None:
    tree = dict(
        TREE,
        **{"tests/sub/helper.py": "import p.lone\n", "tests/sub/test_s.py": "import helper\n"},
    )
    assert "tests/sub/test_s.py" in _scope(tree, "src/p/lone.py").selected


@pytest.mark.parametrize(
    "text",
    [
        "import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec('x')\n",
        "import os\nos.posix_spawn('x', [], {})\n",
    ],
)
def test_more_ways_to_start_a_process_always_run(text: str) -> None:
    scope = _scope(dict(TREE, **{"tests/test_proc.py": "import p.other\n" + text}), "src/p/b.py")
    assert "tests/test_proc.py" in dict(scope.always)


def test_a_source_that_loads_by_a_dotted_name_makes_its_tests_always_run() -> None:
    tree = dict(TREE, **{"src/p/b.py": "import pkgutil\nX = pkgutil.resolve_name('p.lone:x')\n"})
    assert "resolve_name" in dict(_scope(tree, "src/p/a.py").always)["tests/test_b.py"]


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("tests/a_test.py", "import p.a\n"),
        ("tests/checks_x.py", "def test_x():\n    pass\n"),
        ("tests/more.py", "class TestThing:\n    pass\n"),
        ("src/p/test_inline.py", "def test_x():\n    pass\n"),
        ("scripts/check_test.py", "x = 1\n"),
    ],
)
def test_a_test_file_the_globs_miss_runs_everything(path: str, text: str) -> None:
    scope = _scope(dict(TREE, **{path: text}), "src/p/b.py", tests=("tests/test_*.py",))
    assert scope.kind == "full" and path in scope.reason


def test_pytest_s_other_test_file_name_is_a_default_glob() -> None:
    scope = _scope(dict(TREE, **{"tests/a_test.py": "import p.b\n"}), "src/p/b.py")
    assert "tests/a_test.py" in scope.selected


def test_an_agent_instruction_beside_code_runs_everything() -> None:
    assert _scope(TREE, "src/p/b.py", "AGENTS.md").kind == "full"


def test_a_test_that_names_a_module_by_a_string_reaches_it() -> None:
    tree = dict(
        TREE,
        **{
            "tests/test_patch.py": (
                "import p.other\ndef test_x(mocker):\n    mocker.patch('p.lone.f')\n"
            )
        },
    )
    assert "tests/test_patch.py" in _scope(tree, "src/p/lone.py").selected


def test_a_test_that_reads_a_source_file_by_path_always_runs() -> None:
    tree = dict(
        TREE,
        **{
            "tests/test_read.py": (
                "import p.other\nfrom pathlib import Path\nT = Path('src/p/b.py')\n"
            )
        },
    )
    assert dict(_scope(tree, "src/p/a.py").always)["tests/test_read.py"] == (
        "uses a path into the source tree"
    )


def test_getattr_on_os_counts_as_starting_a_process() -> None:
    text = "import p.other\nimport os\ngetattr(os, 'system')('x')\n"
    scope = _scope(dict(TREE, **{"tests/test_os.py": text}), "src/p/b.py")
    assert dict(scope.always)["tests/test_os.py"] == "uses getattr(os, ...)"


@pytest.mark.parametrize("setting", ["--doctest-modules", "--doctest-glob='*.md'"])
def test_doctests_pytest_collects_run_everything(setting: str) -> None:
    tree = dict(TREE, **{"pyproject.toml": f'[tool.pytest.ini_options]\naddopts = "{setting}"\n'})
    scope = _scope(tree, "src/p/b.py")
    assert scope.kind == "full" and "doctests" in scope.reason


@pytest.mark.parametrize(
    ("name", "text"),
    [
        (".pytest.ini", "[pytest]\naddopts = --doctest-modules\n"),
        (".pytest.toml", '[pytest]\naddopts = ["--doctest-modules"]\n'),
    ],
)
def test_doctests_set_in_a_dot_prefixed_settings_file_run_everything(name: str, text: str) -> None:
    scope = _scope(dict(TREE, **{name: text}), "src/p/b.py")
    assert scope.kind == "full" and name in scope.reason


@pytest.mark.parametrize(
    ("settings", "text"),
    [
        ("pyproject.toml", '[tool.pytest.ini_options]\npython_files = ["check_*.py"]\n'),
        ("pyproject.toml", '[tool.pytest]\npython_files = ["check_*.py"]\n'),
        ("pytest.toml", '[pytest]\npython_files = ["check_*.py"]\n'),
        (".pytest.toml", '[pytest]\npython_files = ["check_*.py"]\n'),
        (".pytest.ini", "[pytest]\npython_files = check_*.py\n"),
        ("pytest.ini", "[pytest]\npython_files = check_*.py\n"),
        ("setup.cfg", "[tool:pytest]\npython_files = check_*.py\n"),
        ("tox.ini", "[pytest]\npython_files = check_*.py other_*.py\n"),
    ],
)
def test_pytest_s_own_file_names_are_read_from_its_settings(settings: str, text: str) -> None:
    tree = dict(TREE, **{settings: text, "other/check_x.py": "def test_x():\n    pass\n"})
    scope = _scope(tree, "src/p/b.py")
    assert scope.kind == "full" and "other/check_x.py" in scope.reason


def test_settings_pytest_cannot_read_run_everything() -> None:
    scope = _scope(dict(TREE, **{"pyproject.toml": "[tool.pytest\n"}), "src/p/b.py")
    assert scope.kind == "full" and "pyproject.toml could not be read" in scope.reason


@pytest.mark.parametrize("hook", ["pytest_collect_file", "pytest_collect_directory"])
def test_a_conftest_that_collects_tests_itself_runs_everything(hook: str) -> None:
    tree = dict(TREE, **{"tests/sub/conftest.py": f"def {hook}(file_path, parent):\n    pass\n"})
    scope = _scope(tree, "src/p/b.py")
    assert scope.kind == "full" and hook in scope.reason


@pytest.mark.parametrize(
    "path", ["docs/schema.md", "AGENTS.md", ".github/PULL_REQUEST_TEMPLATE.md"]
)
def test_a_document_that_is_also_a_full_path_runs_everything_on_its_own(path: str) -> None:
    tree = dict(TREE, **{path: "# x\n"})
    scope = _scope(tree, path, full=("docs/schema.md",))
    assert scope.kind == "full", path


@pytest.mark.parametrize(
    "text",
    [
        "tool = 1\n",
        "[tool]\npytest = true\n",
        "[tool.pytest]\npython_files = 1\n",
        "[tool.pytest]\nini_options = 3\n",
    ],
)
def test_pytest_settings_of_the_wrong_kind_run_everything(text: str) -> None:
    scope = _scope(dict(TREE, **{"pyproject.toml": text}), "src/p/b.py")
    assert scope.kind == "full" and "pyproject.toml" in scope.reason


def test_pytest_s_defaults_stay_when_a_settings_file_names_others() -> None:
    """Only one settings file counts: an empty pytest.ini beats pyproject's python_files."""
    tree = dict(
        TREE,
        **{
            "pytest.ini": "[pytest]\n",
            "pyproject.toml": '[tool.pytest.ini_options]\npython_files = ["check_*.py"]\n',
            "integration/test_api.py": "def test_x():\n    pass\n",
        },
    )
    scope = _scope(tree, "src/p/b.py")
    assert scope.kind == "full" and "integration/test_api.py" in scope.reason


#: Hidden tool settings a wide ``docs.files`` glob can match.
HIDDEN = (
    ".coveragerc",
    ".flake8",
    ".pre-commit-config.yaml",
    ".vscode/settings.json",
    ".mcp.json",
    ".Coveragerc",
    ".GitHub/ci.md",
    ".Claude/settings.json",
    "docs/.hidden/a.md",
    "a/b/.c/d.md",
    "src/p/.cfg",
)
#: A ``docs.files`` that names every path, so only the control-file rule can say ``full``.
EVERYTHING = Docs(files=("*", "**"))


def _lone(path: str, status: str = "M", docs: Docs = EVERYTHING) -> Scope:
    """Select for one changed ``path`` on :data:`TREE` with ``path`` added to it."""
    tree = dict(TREE, **{path: "x = 1\n"})
    return select([Change(status, path)], sorted(tree), tree.__getitem__, CHECKS, docs)


@pytest.mark.parametrize("path", HIDDEN)
@pytest.mark.parametrize("status", ["M", "A", "D"])
def test_a_hidden_file_runs_everything_even_when_docs_name_it(path: str, status: str) -> None:
    """A hidden file or folder is a control file to the gate, so selection runs everything."""
    scope = _lone(path, status)
    assert scope.kind == "full" and scope.reason.startswith(f"{path} is a "), scope


@pytest.mark.parametrize("path", HIDDEN)
def test_a_hidden_file_beside_a_module_change_runs_everything(path: str) -> None:
    tree = dict(TREE, **{path: "x = 1\n"})
    changes = [Change("M", "src/p/b.py"), Change("M", path)]
    scope = select(changes, sorted(tree), tree.__getitem__, CHECKS, EVERYTHING)
    assert scope.kind == "full" and path in scope.reason, scope


@pytest.mark.parametrize("path", ["docs/guide.md", "docs/v1.2.md", "my.docs/a.md", "docs/a..md"])
def test_a_dot_inside_a_name_is_not_hidden(path: str) -> None:
    assert _lone(path).kind == "docs", path


def _paths() -> list[str]:
    """Paths of one to three parts, hidden and not, plus every built-in gate control name."""
    parts = ("x", "X.md", "docs", ".x", ".GitHub", ".coveragerc", ".", "..")
    found = ["/".join(p) for n in (1, 2, 3) for p in itertools.product(parts, repeat=n)]
    found += [*gate.CONTROL_FILES, *(f"{folder}/x.md" for folder in gate.CONTROL_FOLDERS)]
    found += [f"docs/{name.replace('*', 'x')}" for name in gate.CONTROL_NAMES]
    return found


def test_selection_and_the_gate_agree_on_every_hidden_name() -> None:
    """Every path with a hidden part is a control file to the gate and runs everything."""
    disagree: list[str] = []
    for path in _paths():
        hidden = any(part.startswith(".") for part in path.split("/"))
        control = gate.is_control(path)
        if hidden and not control or control and _lone(path).kind != "full":
            disagree.append(path)
    assert not disagree, disagree


def test_selection_asks_the_gate_which_files_are_control_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One rule, not two copies: what the gate's ``is_control`` says, selection follows."""

    def only(path: str, extra: Sequence[str] = ()) -> bool:
        return path == "docs/x.md"

    monkeypatch.setattr(selection, "is_control", only)
    scope = _lone("docs/x.md")
    assert scope.kind == "full" and "docs/x.md is a hidden file or folder" in scope.reason
