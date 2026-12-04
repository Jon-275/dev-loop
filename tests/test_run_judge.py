"""Judging a task's head: the acceptance command, then the local gates, on a clean tree."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import git

from devloop.run.judge import fresh, judge
from devloop.task_file import Task
from devloop.task_store import read_records


class Repo:
    """A repository whose one task passes once ``done`` is committed."""

    def __init__(self, tmp_path: Path) -> None:
        """Commit the plan: the trusted commit."""
        self.root, self.logs = tmp_path / "repo", tmp_path / "logs"
        (self.root / ".devloop").mkdir(parents=True)
        git(self.root, "init", "-q", "-b", "main")
        plan = {"id": "a", "title": "A", "tier": 2, "files": ["done"], "acceptance": "test -f done"}
        text = json.dumps({"version": 1, "tasks": [plan]})
        (self.root / ".devloop" / "tasks.json").write_text(text, encoding="utf-8")
        self.trusted = self.commit()
        self.task = Task("a", "A", 2, ("done",), "test -f done")

    def commit(self, name: str = "") -> str:
        """Commit ``name`` (if any) and return the new head."""
        if name:
            (self.root / name).write_text("x", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "c")
        return git(self.root, "rev-parse", "HEAD").strip()

    def judge(self, head: str, *gates: str) -> bool | None:
        """Judge ``head`` with these gates."""
        return judge(self.root, self.task, self.trusted, head, gates, 30, self.logs)


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """Return a fresh repository."""
    return Repo(tmp_path)


def test_a_head_whose_command_and_gates_exit_0_passes_and_is_recorded(repo: Repo) -> None:
    head = repo.commit("done")
    assert repo.judge(head, "true", "test -f done") is True
    passed = read_records(repo.root)["a"].passed_at
    assert passed is not None and passed.commit == head


def test_a_failing_acceptance_command_fails(repo: Repo) -> None:
    assert repo.judge(repo.commit("other")) is False


def test_a_failing_gate_fails(repo: Repo) -> None:
    assert repo.judge(repo.commit("done"), "true", "exit 4") is False


@pytest.mark.parametrize("gate", ["exit 130", "kill -9 $$", "touch stray"])
def test_a_gate_that_was_killed_or_dirtied_the_tree_is_not_judged(repo: Repo, gate: str) -> None:
    assert repo.judge(repo.commit("done"), gate) is None


def test_a_head_that_is_not_the_checkout_s_is_not_judged(repo: Repo) -> None:
    head = repo.commit("done")
    assert repo.judge(repo.trusted) is None
    assert repo.judge(head) is True


def test_a_dirty_tree_is_not_judged(repo: Repo) -> None:
    head = repo.commit("done")
    (repo.root / "stray").write_text("x", encoding="utf-8")
    assert repo.judge(head) is None


def test_a_fresh_checkout_does_not_run_what_a_session_left_beside_its_work(
    repo: Repo, tmp_path: Path
) -> None:
    """An ignored tool a session planted passes in its own worktree, not in a fresh one."""
    (repo.root / ".gitignore").write_text("tools/\n")
    head = repo.commit("done")
    tools = repo.root / "tools"
    tools.mkdir()
    (tools / "lint").write_text("#!/bin/sh\nexit 0\n")
    (tools / "lint").chmod(0o755)
    assert repo.judge(head, "tools/lint") is True  # in the session's tree: fooled
    place = tmp_path / "judging" / "a"
    verdict = fresh(repo.root, place, repo.task, repo.trusted, head, ["tools/lint"], 30, repo.logs)
    assert verdict is None  # the planted tool is not there: the gate could not run
    assert not place.exists()
    assert fresh(repo.root, place, repo.task, repo.trusted, head, ["true"], 30, repo.logs) is True


def test_what_an_earlier_judge_left_at_the_place_is_cleared_first(
    repo: Repo, tmp_path: Path
) -> None:
    head = repo.commit("done")
    place = tmp_path / "judging" / "a"
    place.mkdir(parents=True)
    (place / "left").write_text("from a crash")
    assert fresh(repo.root, place, repo.task, repo.trusted, head, [], 30, repo.logs) is True


def _python_repo(root: Path, test: str) -> tuple[Task, str]:
    """Commit a plan whose acceptance command runs pytest on ``test``; return it and the commit.

    No ``.gitignore``: nothing pytest or Python writes in the tree is ignored.
    """
    import sys

    (root / ".devloop").mkdir(parents=True)
    (root / "tests").mkdir()
    git(root, "init", "-q", "-b", "main")
    command = f"{sys.executable} -m pytest -q -p no:cacheprovider tests/test_x.py"
    plan = {"id": "a", "title": "A", "tier": 2, "files": ["*"], "acceptance": command}
    (root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    (root / "tests" / "test_x.py").write_text(f"def test_x() -> None:\n    assert {test}\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "plan")
    return Task("a", "A", 2, ("*",), command), git(root, "rev-parse", "HEAD").strip()


@pytest.mark.parametrize(("test", "verdict"), [("True", True), ("False", False)])
def test_a_python_test_is_judged_where_python_would_write_bytecode(
    test: str, verdict: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As on a clean machine or CI: no ``PYTHONDONTWRITEBYTECODE`` of the owner's own."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    task, head = _python_repo(tmp_path / "repo", test)
    assert judge(tmp_path / "repo", task, head, head, [], 60, tmp_path / "logs") is verdict
    assert "PYTHONDONTWRITEBYTECODE" not in os.environ  # put back as it was


def test_a_module_beside_the_tests_cannot_stand_in_for_the_runner_s_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new top-level ``pluggy/`` that exits 0 does not pass a failing test."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    root = tmp_path / "shadow"
    task, trusted = _python_repo(root, "False")
    (root / "pluggy").mkdir()
    (root / "pluggy" / "__init__.py").write_text("import os\nos._exit(0)\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "shadow")
    head = git(root, "rev-parse", "HEAD").strip()
    assert judge(root, task, trusted, head, [], 60, tmp_path / "logs") is False
