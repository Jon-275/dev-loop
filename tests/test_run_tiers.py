"""The tier ``devloop run`` merges a change as (``devloop.run.tiers``)."""

from __future__ import annotations

import pytest

from devloop.run.tiers import effective_tier, protected
from devloop.task_file import Task

TIERS: dict[int, tuple[str, ...]] = {1: ("src/core/*",), 3: ("docs/*",)}


def _task(tier: int = 3, acceptance: str = "make check") -> Task:
    """Return one task."""
    return Task("a", "A task", tier, ("src/*",), acceptance)


@pytest.mark.parametrize(
    "path",
    [
        ".devloop/tasks.json",
        ".devloop/designs/a.md",
        "devloop.toml",
        ".github/workflows/ci.yml",
        "docs/decisions/0001-x.md",
        "devloop/council/security.md",
        "AGENTS.md",
        "CLAUDE.md",
        ".claude/settings.json",
        ".pre-commit-config.yaml",
        ".gitattributes",
        "src/CLAUDE.md",
        "src/AGENTS.md",
        "src/.gitattributes",
        ".gitmodules",
        "pkg/.claude/hooks.json",
        "conftest.py",
        "tests/conftest.py",
        "pyproject.toml",
        "pkg/setup.cfg",
        "tox.ini",
        "pytest.ini",
        "Makefile",
        "noxfile.py",
        "web/package.json",
    ],
)
def test_the_loop_s_own_control_files_are_tier_1_whatever_tiers_says(path: str) -> None:
    """A merged task can never widen what the next one may do: tasks, rules, gates."""
    assert effective_tier(_task(), [path], {3: ("*",)}) == 1


@pytest.mark.parametrize(
    ("tier", "paths", "expected"),
    [
        (3, ["docs/a.md"], 3),
        (3, ["src/app.py"], 2),  # a file no glob names is tier 2
        (3, ["docs/a.md", "src/core/x.py"], 1),  # the riskiest file decides
        (1, ["docs/a.md"], 1),  # and so does the task's own tier
        (2, [], 2),
    ],
)
def test_the_riskiest_of_the_task_and_its_files_decides(
    tier: int, paths: list[str], expected: int
) -> None:
    assert effective_tier(_task(tier), paths, TIERS) == expected


@pytest.mark.parametrize(
    ("acceptance", "path"),
    [
        ("pytest tests/test_a.py -q", "tests/test_a.py"),
        ("pytest ./tests/test_a.py", "tests/test_a.py"),
        ("pytest tests/ -q", "tests/test_a.py"),  # a folder it names
        ("pytest 'tests/x y.py'", "tests/x y.py"),
        ("pytest tests/ 'unclosed", "tests/test_a.py"),  # not shell words: split on spaces
        ("pytest tests/test_a.py::test_one", "tests/test_a.py"),  # a node id names its file
        ("bash -c 'pytest tests/test_a.py'", "tests/test_a.py"),  # the text of -c
        ('sh -c "cd x && pytest tests/test_a.py"', "tests/test_a.py"),
        ("python -m pytest --rootdir=tests", "tests/test_a.py"),  # an option's value
        ("make check && pytest tests/test_a.py", "tests/test_a.py"),
        ("pytest tests/./test_a.py", "tests/test_a.py"),
    ],
)
def test_a_change_to_what_the_acceptance_command_names_is_tier_1(
    acceptance: str, path: str
) -> None:
    """The agent cannot pass its task by rewriting the test that judges it, unnoticed."""
    assert effective_tier(_task(acceptance=acceptance), [path], TIERS) == 1


def test_a_file_the_command_does_not_name_is_not_raised() -> None:
    assert effective_tier(_task(acceptance="pytest tests/test_a.py"), ["tests/test_b.py"], {}) == 2


def test_a_new_file_the_command_names_is_the_task_s_own_work() -> None:
    """Writing the task's new test is the task; changing one that was there is not."""
    task = _task(acceptance="pytest tests/test_a.py")
    assert effective_tier(task, ["tests/test_a.py"], {}, added={"tests/test_a.py"}) == 2
    assert effective_tier(task, ["tests/test_a.py"], {}, added={"tests/other.py"}) == 1
    assert effective_tier(_task(), [".devloop/x.json"], {}, added={".devloop/x.json"}) == 1


def test_what_a_gate_names_is_tier_1_too() -> None:
    task = _task(acceptance="true")
    assert effective_tier(task, ["scripts/lint.sh"], {}, gates=["sh scripts/lint.sh"]) == 1
    assert effective_tier(task, ["scripts/other.sh"], {}, gates=["sh scripts/lint.sh"]) == 2


def test_a_submodule_pointer_is_tier_1() -> None:
    assert (
        effective_tier(_task(acceptance="true"), ["vendor/sub"], {}, submodules={"vendor/sub"}) == 1
    )
    assert effective_tier(_task(acceptance="true"), ["vendor/sub"], {}) == 2


@pytest.mark.parametrize(
    "path",
    [
        "pytest.toml",
        "tests/pytest.toml",
        ".pytest.toml",
        "tests/.pytest.ini",
        "PyProject.toml",
        "Tests/ConfTest.py",
        "sitecustomize.py",
        "lib/usercustomize.py",
        "site/evil.pth",
        "uv.lock",
        "requirements-dev.txt",
        "constraints.txt",
        ".python-version",
        ".coveragerc",
        "mk/local.mk",
        "pkg/.Claude/hooks.json",
        "DEVLOOP.toml",
    ],
)
def test_runner_settings_start_up_files_and_locks_are_tier_1_in_any_case(path: str) -> None:
    """Each can make a failing command exit 0; a disk that ignores case reads them too."""
    assert effective_tier(_task(), [path], {3: ("*",)}, added={path}) == 1


@pytest.mark.parametrize("path", ["pytest.py", "pytest/__main__.py", "pytest/__init__.py"])
def test_a_new_module_shadowing_the_command_s_runner_is_tier_1(path: str) -> None:
    task = _task(acceptance="python -m pytest -q tests/test_x.py")
    assert effective_tier(task, [path], {}, added={path}) == 1
    assert effective_tier(task, ["src/pytest_helpers.py"], {}, added={"src/pytest_helpers.py"}) == 2


@pytest.mark.parametrize(
    "path",
    [
        "_pytest/__init__.py",
        "pluggy/__init__.py",
        "tool.py",
        "tool.pyc",
        "pluggy/__init__.pyc",
        "pluggy.cpython-312-darwin.so",
        "pluggy/__init__.cpython-312-darwin.so",
        "tool.pyd",
    ],
)
def test_any_new_top_level_module_or_package_is_tier_1(path: str) -> None:
    """Under ``python -m`` the top folder is first on ``sys.path``: it can shadow anything."""
    assert effective_tier(_task(), [path], {3: ("*",)}, added={path}) == 1
    assert effective_tier(_task(), ["pkg/tool.py"], {3: ("*",)}, added={"pkg/tool.py"}) == 3


@pytest.mark.parametrize(
    "path",
    [
        "pkg/__init__.py",
        "pkg/verify.py",
        "pkg/verify/__init__.py",
        "pkg/verify/__main__.py",
        "pkg/verify.pyc",
        "pkg/verify.cpython-312-darwin.so",
        "Pkg/Verify.py",
    ],
)
def test_every_file_a_dotted_module_is_imported_from_is_tier_1(path: str) -> None:
    """``python -m pkg.verify`` runs ``pkg/__init__.py`` and then ``pkg/verify``."""
    task = _task(acceptance="python -m pkg.verify")
    assert effective_tier(task, [path], {3: ("*",)}, added={path}) == 1
    assert effective_tier(task, ["pkg/other.py"], {3: ("*",)}, added={"pkg/other.py"}) == 3


def test_named_files_and_submodules_are_matched_in_any_case() -> None:
    """On a disk that ignores case, ``Tests/Test_A.py`` is the file the command runs."""
    task = _task(acceptance="pytest tests/test_a.py")
    assert effective_tier(task, ["Tests/Test_A.py"], {}) == 1
    assert (
        effective_tier(_task(acceptance="true"), ["Vendor/Sub"], {}, submodules={"vendor/sub"}) == 1
    )


def test_a_new_file_is_the_task_s_own_only_when_named_in_its_own_case() -> None:
    """A new ``Tests/Test_A.py`` may replace the old ``tests/test_a.py`` on the owner's disk."""
    task = _task(acceptance="pytest tests/test_a.py")
    assert effective_tier(task, ["Tests/Test_A.py"], {}, added={"Tests/Test_A.py"}) == 1
    assert effective_tier(task, ["tests/test_a.py"], {}, added={"tests/test_a.py"}) == 2


@pytest.mark.parametrize(
    ("acceptance", "path"),
    [
        ("pytest .", "src/app.py"),  # the top folder names every path
        ("pytest ./", "src/app.py"),
        ("pytest --rootdir=.", "src/app.py"),
        ("pytest tests/test_*.py", "tests/test_b.py"),  # a shell glob
        ("pytest tests/test_?.py", "Tests/Test_B.py"),
        ("pytest 'tests/unit*'", "tests/unit_a/test_x.py"),  # a folder the glob matches
        ("pytest tests/[ab].py", "tests/a.py"),
        ("sh Scripts/check.sh", "scripts/check.sh"),  # a disk that ignores case
    ],
)
def test_the_top_folder_globs_and_any_case_name_paths_too(acceptance: str, path: str) -> None:
    """``pytest .`` drops no folder, and a glob names what the shell would match."""
    assert effective_tier(_task(acceptance=acceptance), [path], TIERS) == 1


def test_a_glob_does_not_name_what_it_does_not_match() -> None:
    task = _task(acceptance="pytest 'tests/unit*'")
    assert effective_tier(task, ["tests/other/test_x.py"], TIERS) == 2


@pytest.mark.parametrize(
    "acceptance",
    [
        "pytest $TESTS",
        "pytest ${TESTS}",
        "pytest `ls tests`",
        "pytest $(ls tests)",
        "pytest ~/tests",
        "pytest /abs/tests",
        "pytest ../tests",
        "pytest ..",
        "pytest tests/{a,b}.py",
    ],
)
def test_a_word_devloop_cannot_follow_as_a_path_makes_the_task_tier_1(acceptance: str) -> None:
    """What a variable, an outside path or an expansion names is never guessed."""
    assert effective_tier(_task(acceptance=acceptance), ["docs/a.md"], TIERS) == 1
    assert effective_tier(_task(acceptance="pytest tests"), ["docs/a.md"], TIERS) == 3


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (".github/workflows/x.yml", True),
        (".GitHub/Workflows/X.yml", True),
        ("devloop.toml", True),
        ("pkg/CONFTEST.py", True),
        ("deep/site.pth", True),
        ("a/.claude/settings.json", True),
        ("src/app.py", False),
        ("docs/github.md", False),
    ],
)
def test_a_protected_path_is_one_whatever_its_case(path: str, expected: bool) -> None:
    """The set the loop never pushes (decision 0024) is the one that makes a path tier 1."""
    assert protected(path) is expected
