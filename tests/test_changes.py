"""Tests for ``devloop changes``, which spots a pull request that changes only documentation."""

import itertools
from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import MergeRepo, git, pr_event
from test_size_doubts import _unrelated_head

from devloop import changes
from devloop.changes import decide, doc_tests, docs_only, is_document
from devloop.cli import main
from devloop.config import Docs
from devloop.gate import rules as gate

DOCS = Docs()


@pytest.mark.parametrize(
    "paths",
    [["README.md"], ["docs/guide.md", "src/pkg/README.md"], ["docs/img/a.PNG", "x.md"]],
)
def test_documents_alone_are_docs_only(paths: list[str]) -> None:
    assert docs_only(paths, DOCS) is True


@pytest.mark.parametrize(
    "paths",
    [
        [],
        ["README.md", "src/a.py"],
        ["devloop.toml"],
        ["img/a.png"],
        [".github/pull_request_template.md"],
        [".github/workflows/ci.yml"],
    ],
)
def test_anything_else_or_nothing_counts_as_code(paths: list[str]) -> None:
    assert docs_only(paths, DOCS) is False


def test_what_counts_as_documentation_comes_from_the_config() -> None:
    assert docs_only(["guide.rst"], Docs(files=("*.rst",)))
    assert not docs_only(["README.md"], Docs(files=("*.rst",)))


def test_doc_tests_are_the_test_files_that_name_a_markdown_file(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_readme.py").write_text('README = "README.md"\n', encoding="utf-8")
    (tmp_path / "tests" / "test_code.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "pkg" / "tests").mkdir(parents=True)
    (tmp_path / "pkg" / "tests" / "test_doc.py").write_text("p = 'a.md'\n", encoding="utf-8")
    (tmp_path / "tests" / "test_untracked.py").write_text("p = 'a.md'\n", encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "tests/test_readme.py", "tests/test_code.py", "pkg")
    assert doc_tests(tmp_path, DOCS) == ["tests/test_readme.py"]
    wider = Docs(tests=("tests/*test_*.py", "pkg/tests/*test_*.py"))
    assert doc_tests(tmp_path, wider) == ["pkg/tests/test_doc.py", "tests/test_readme.py"]


def test_a_docs_only_pr_is_read_from_the_merge_commit(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"README.md": "better\n", "docs/guide.md": "new\n"})
    assert decide("pull_request", repo, DOCS) == (False, ["README.md", "docs/guide.md"])


def test_a_pr_that_changes_code_runs_everything(merge_repo: MergeRepo) -> None:
    assert decide("pull_request", merge_repo({"README.md": "x\n", "a.py": "y\n"}), DOCS)[0]


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule"])
def test_every_other_event_runs_everything(merge_repo: MergeRepo, event: str) -> None:
    assert decide(event, merge_repo({"README.md": "better\n"}), DOCS) == (True, [])


def test_a_head_that_is_not_a_merge_runs_everything(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "one")
    assert decide("pull_request", tmp_path, DOCS) == (True, [])


def test_a_git_error_runs_everything(tmp_path: Path) -> None:
    assert decide("pull_request", tmp_path / "not-a-repo", DOCS) == (True, [])


def test_the_command_writes_code_and_doc_tests_to_the_output(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo(
        {"README.md": "better\n"},
        base={
            "devloop.toml": '[framework]\nversion = "0.1"\n',
            "tests/test_readme.py": "p = 'README.md'\n",
        },
    )
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert main(["changes", "--root", str(repo), "--event", "pull_request"]) == 0
    assert out.read_text(encoding="utf-8").splitlines() == [
        "code=false",
        "doc_tests=tests/test_readme.py",
        "scope=docs",
        "reason=every changed file is a document",
        "selected_count=0",
        "total_count=0",
    ]


def test_skill_folders_are_code_not_documentation(merge_repo: MergeRepo) -> None:
    skills = ("devloop/skills", ".claude/skills")
    assert not docs_only(["devloop/skills/s/SKILL.md"], DOCS, skills)
    assert not docs_only([".claude/skills/s/SKILL.md", "README.md"], DOCS, skills)
    assert docs_only(["docs/skills.md"], DOCS, skills)
    repo = merge_repo({"devloop/skills/s/SKILL.md": "x\n"})
    assert decide("pull_request", repo, DOCS, skills)[0]


#: A ``docs.files`` that names every path, so only the control-file rule can say "code".
EVERYTHING = Docs(files=("*", "**"))
#: Control files to the merge gate's built-in rules, hidden or not, in any case.
CONTROL = (
    ".coveragerc",
    ".pre-commit-config.yaml",
    ".GitHub/workflows/x.yml",
    ".GITHUB/x.md",
    ".claude/settings.json",
    "a/.b/c.md",
    "docs/.vale/vocab.md",
    "./x.md",
    "devloop/x.md",
    "DevLoop.toml",
    "AGENTS.md",
    "sub/Claude.md",
    "docs/SKILL.md",
    "docs/CODEOWNERS",
    "PyProject.toml",
    "pkg/conftest.py",
    "mkdocs.yml",
    "uv.lock",
)


@pytest.mark.parametrize("path", CONTROL)
def test_a_control_file_is_never_a_document_whatever_docs_files_says(path: str) -> None:
    """Without ``[checks]`` too, a file the merge gate calls a control file runs everything."""
    assert gate.is_control(path), path
    assert not is_document(path, EVERYTHING), path
    assert not docs_only(["README.md", path], EVERYTHING), path


@pytest.mark.parametrize("path", ["README.md", "docs/guide.md", "docs/img/a.png", "docs/v1.2.md"])
def test_a_plain_document_is_still_a_document(path: str) -> None:
    assert is_document(path, EVERYTHING) and is_document(path, Docs(files=("*.md", "docs/*"))), path


def test_a_skills_folder_that_is_neither_hidden_nor_a_control_file_is_still_code() -> None:
    assert is_document("agent_skills/s/notes.md", DOCS)
    assert not is_document("agent_skills/s/notes.md", DOCS, ("agent_skills",))


def test_changes_and_the_gate_agree_on_every_control_file() -> None:
    """Every path the gate's built-in rules call a control file is never a document."""
    parts = ("x", "X.md", "docs", ".x", ".GitHub", ".coveragerc", ".", "..")
    paths = ["/".join(p) for n in (1, 2, 3) for p in itertools.product(parts, repeat=n)]
    paths += [*gate.CONTROL_FILES, *(f"{folder}/x.md" for folder in gate.CONTROL_FOLDERS)]
    paths += [f"docs/{name.replace('*', 'x')}" for name in gate.CONTROL_NAMES]
    disagree = [p for p in paths if gate.is_control(p) and is_document(p, EVERYTHING)]
    hidden = [p for p in paths if any(part.startswith(".") for part in p.split("/"))]
    assert not disagree, disagree
    assert hidden and all(gate.is_control(p) for p in hidden)


def test_a_pr_that_changes_only_a_hidden_settings_file_runs_the_code_checks(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ``[checks]`` and a ``docs.files`` that names it: still ``code=true``."""
    toml = '[framework]\nversion = "0.1"\n[docs]\nfiles = ["*"]\n'
    repo = merge_repo({".coveragerc": "[run]\n"}, base={"devloop.toml": toml})
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    for extra in ((), ("--config-from", "HEAD^1")):
        out.unlink(missing_ok=True)
        assert main(["changes", "--root", str(repo), "--event", "pull_request", *extra]) == 0
        assert out.read_text(encoding="utf-8").startswith("code=true\n"), extra


def test_changes_asks_the_gate_which_files_are_control_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One rule, not two copies: what the gate's ``is_control`` says, ``changes`` follows."""

    def only(path: str, extra: Sequence[str] = ()) -> bool:
        return path == "docs/x.md"

    monkeypatch.setattr(changes, "is_control", only)
    assert not is_document("docs/x.md", EVERYTHING)
    assert is_document(".coveragerc", EVERYTHING)


# --merge REV: the pull request read as git objects (decision 0032) -----------------------


def _merge_with_doc_tests(merge_repo: MergeRepo) -> Path:
    """Return a docs-only merge kept as ``refs/x/pr``, with an unrelated commit checked out."""
    repo = merge_repo(
        {"README.md": "better\n"},
        base={
            "devloop.toml": '[framework]\nversion = "0.1"\n',
            "tests/test_readme.py": "p = 'README.md'\n",
        },
    )
    _unrelated_head(repo)
    return repo


def test_doc_tests_come_from_the_merge_s_blobs(merge_repo: MergeRepo) -> None:
    repo = _merge_with_doc_tests(merge_repo)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_tree.py").write_text("p = 'a.md'\n", encoding="utf-8")
    git(repo, "add", "-A")
    assert doc_tests(repo, DOCS, "refs/x/pr") == ["tests/test_readme.py"]
    assert decide("pull_request_target", repo, DOCS, rev="refs/x/pr") == (False, ["README.md"])


def _changes(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run ``devloop changes --merge refs/x/pr`` on pull_request_target; return its outputs."""
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    argv = ["changes", "--root", str(repo), "--event", "pull_request_target"]
    assert main([*argv, "--merge", "refs/x/pr", "--config-from", "refs/x/pr^1"]) == 0
    return out.read_text(encoding="utf-8").splitlines()


def test_a_docs_only_merge_on_pull_request_target_is_docs_only(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"README.md": "better\n"}, base={"tests/test_readme.py": "p = 'README.md'\n"})
    monkeypatch.setenv("GITHUB_EVENT_PATH", pr_event(repo))
    _unrelated_head(repo)
    assert _changes(repo, tmp_path, monkeypatch)[:3] == [
        "code=false",
        "doc_tests=tests/test_readme.py",
        "scope=docs",
    ]


def test_a_merge_that_is_not_the_event_s_pull_request_s_runs_everything(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"README.md": "better\n"})
    monkeypatch.setenv("GITHUB_EVENT_PATH", pr_event(repo, head="HEAD^1"))
    _unrelated_head(repo)
    assert _changes(repo, tmp_path, monkeypatch)[:3] == ["code=true", "doc_tests=", "scope=full"]
