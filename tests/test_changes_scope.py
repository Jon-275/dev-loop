"""``devloop changes`` with ``[checks]``: the scope, its outputs, and its summary.

What must hold: the rules are the base's; any event but a pull request, a head that is
not a merge, or rules not from the base run everything; every selected and deselected
test file is written down; and a project without ``[checks]`` sees what it saw before.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import MergeRepo, git, pr_event
from test_size_doubts import _unrelated_head

from devloop.cli import main
from devloop.config import Checks, Config, Docs, Framework, parse_config
from devloop.scope import changes_from, for_pull_request, local, outputs, summary
from devloop.selection import Change, Doubt, Scope

RULES = '[framework]\nversion = "0.1"\n\n[checks]\nsources = ["src"]\n'
BASE = {
    "devloop.toml": RULES,
    "src/p/__init__.py": "",
    "src/p/a.py": "x = 1\n",
    "src/p/b.py": "y = 1\n",
    "tests/test_a.py": "from p import a\n",
    "tests/test_b.py": "from p import b\n",
    "src/p/c.py": "z = 1\n",
    "tests/test_docs.py": "from p import c\nREADME = 'README.md'\n",
}


def _cli(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Run ``devloop changes`` on a pull request and return its outputs."""
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    argv = ["changes", "--root", str(repo), "--event", "pull_request", "--config-from", "HEAD^1"]
    assert main([*argv, "--selection", str(tmp_path / "selected.txt")]) == 0
    text = out.read_text(encoding="utf-8")
    return dict(line.split("=", 1) for line in text.splitlines())


def test_a_change_to_one_module_selects_its_tests_and_writes_everything_down(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"src/p/a.py": "x = 2\n"}, base=BASE)
    found = _cli(repo, tmp_path, monkeypatch)
    assert found == {
        "code": "true",
        "doc_tests": "",
        "scope": "selected",
        "reason": "src/p/a.py changed",
        "selected_count": "1",
        "total_count": "3",
    }
    assert (tmp_path / "selected.txt").read_text(encoding="utf-8") == "tests/test_a.py\n"
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Scope: selected, 1 of 3 test files" in text
    assert "not judged (partial run: 1 of 3 test files)" in text
    assert "- tests/test\\_b.py\n- tests/test\\_docs.py" in text  # each deselected file named


def test_a_document_beside_code_adds_the_tests_that_read_documents(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"src/p/a.py": "x = 2\n", "README.md": "new\n"}, base=BASE)
    assert _cli(repo, tmp_path, monkeypatch)["selected_count"] == "2"
    selected = (tmp_path / "selected.txt").read_text(encoding="utf-8").split()
    assert selected == ["tests/test_a.py", "tests/test_docs.py"]


def test_documents_only_still_say_docs_with_the_doc_tests(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"README.md": "new\n"}, base=BASE)
    found = _cli(repo, tmp_path, monkeypatch)
    assert (found["code"], found["doc_tests"], found["scope"]) == (
        "false",
        "tests/test_docs.py",
        "docs",
    )


def test_a_pull_request_cannot_choose_its_own_rules(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base has no [checks]; the head adds it. The base's rules say: run everything."""
    base = dict(BASE, **{"devloop.toml": '[framework]\nversion = "0.1"\n'})
    repo = merge_repo({"devloop.toml": RULES, "src/p/a.py": "x = 2\n"}, base=base)
    found = _cli(repo, tmp_path, monkeypatch)
    assert found["scope"] == "full" and found["selected_count"] == "0"
    assert (tmp_path / "selected.txt").read_text(encoding="utf-8") == ""


def test_rules_that_are_not_the_base_s_never_select(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A revision with no devloop.toml falls back to the head's own file: never a selection."""
    repo = merge_repo({"src/p/a.py": "x = 2\n"}, base=BASE)
    found = for_pull_request("pull_request", repo, parse_config(RULES), from_base=False)
    assert (found.kind, found.reason) == (
        "full",
        "the rules are not the base's, so they cannot narrow the run",
    )
    empty = git(repo, "mktree").strip()
    bare = git(repo, "commit-tree", empty, "-m", "no rules").strip()
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    argv = ["changes", "--root", str(repo), "--event", "pull_request", "--config-from", bare]
    assert main(argv) == 0
    assert "scope=full\n" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "merge_group", ""])
def test_every_other_event_runs_everything(merge_repo: MergeRepo, event: str) -> None:
    repo = merge_repo({"src/p/a.py": "x = 2\n"}, base=BASE)
    found = for_pull_request(event, repo, parse_config(RULES), from_base=True)
    assert found.kind == "full" and "event runs every test" in found.reason


def test_a_head_that_is_not_a_merge_or_not_a_repository_runs_everything(tmp_path: Path) -> None:
    config = parse_config(RULES)
    assert "git could not read" in for_pull_request("pull_request", tmp_path, config, True).reason
    git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "one")
    assert (
        "not a pull request's merge ref"
        in for_pull_request("pull_request", tmp_path, config, True).reason
    )


def test_without_checks_the_answer_is_the_old_one(merge_repo: MergeRepo) -> None:
    config = Config(framework=Framework("0.1"))
    repo = merge_repo({"src/p/a.py": "x = 2\n"}, base=BASE)
    found = for_pull_request("pull_request", repo, config, True)
    assert (found.kind, found.reason) == (
        "full",
        "no [checks] table: every test runs on a code change",
    )


def test_the_local_preview_reads_the_working_tree_and_new_files(tmp_path: Path) -> None:
    for path, text in BASE.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    config = parse_config(RULES)
    (tmp_path / "src/p/b.py").write_text("y = 2\n", encoding="utf-8")
    found = local(tmp_path, "main", config)
    assert found.kind == "selected" and found.selected == ("tests/test_b.py",)
    (tmp_path / "src/p/d.py").write_text("z = 1\n", encoding="utf-8")  # untracked: new
    assert "added, removed or renamed" in local(tmp_path, "main", config).reason


def test_changes_from_git_reads_letters_and_refuses_renames() -> None:
    assert changes_from("M\0a.py\0A\0b.py\0") == [Change("M", "a.py"), Change("A", "b.py")]
    for text in ("R100\0a.py\0b.py\0", "M\0"):
        with pytest.raises(Doubt):
            changes_from(text)


def test_outputs_and_summary_carry_no_line_break_from_a_path() -> None:
    scope = Scope("full", "a\nscope=selected\r is odd")
    assert outputs(scope, [])["reason"] == "a scope=selected is odd"
    assert summary(scope) == "Scope: full. a scope=selected is odd.\n"
    assert Checks(sources=("src",)).tests and Docs().files  # the defaults the repos use


def test_a_path_cannot_make_markup_in_the_summary() -> None:
    scope = Scope("full", "src/[Re-run here](https://x.example).py could not be read")
    assert "](" not in summary(scope) and "\\[Re\\-run here\\]" in summary(scope)
    picked = Scope("selected", "x", ("tests/test_[a](b).py",), (), ())
    assert "](" not in summary(picked)
    linked = summary(Scope("full", "see www.example.com and https://example.com"))
    assert "www." not in linked and "://" not in linked


def test_the_local_preview_is_refused_in_ci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for path, text in BASE.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    (tmp_path / "src/p/b.py").write_text("y = 2\n", encoding="utf-8")
    argv = ["changes", "--root", str(tmp_path), "--local", "--base", "main"]
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    picked = tmp_path / "picked.txt"
    assert main([*argv, "--selection", str(picked)]) == 0
    assert picked.read_text(encoding="utf-8") == "tests/test_b.py\n"
    out = capsys.readouterr().out
    assert "Run: python -m pytest tests/test_b.py" in out and "\\" not in out  # plain text
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert main(argv) == 2
    assert "--local is a preview" in capsys.readouterr().err


def test_rules_that_cannot_be_read_write_scope_full(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"src/p/a.py": "x = 2\n"}, base=dict(BASE, **{"devloop.toml": "[pr\n"}))
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    argv = ["changes", "--root", str(repo), "--event", "pull_request", "--config-from", "HEAD^1"]
    assert main(argv) == 2
    assert "scope=full\n" in out.read_text(encoding="utf-8")


def test_with_merge_the_selection_reads_the_merge_not_the_working_tree(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--merge REV``: the change, the files and their imports are REV's git objects."""
    repo = merge_repo({"src/p/a.py": "x = 2\n"}, base=BASE)
    monkeypatch.setenv("GITHUB_EVENT_PATH", pr_event(repo))
    _unrelated_head(repo)
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    argv = ["changes", "--root", str(repo), "--event", "pull_request_target"]
    argv += ["--merge", "refs/x/pr", "--config-from", "refs/x/pr^1"]
    assert main([*argv, "--selection", str(tmp_path / "selected.txt")]) == 0
    found = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    assert (found["scope"], found["selected_count"], found["total_count"]) == ("selected", "1", "3")
    assert (tmp_path / "selected.txt").read_text(encoding="utf-8") == "tests/test_a.py\n"
