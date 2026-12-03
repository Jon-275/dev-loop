"""The tier ``devloop run`` merges a change as (``devloop.run.tiers``)."""

from __future__ import annotations

import pytest

from devloop.run.tiers import effective_tier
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
