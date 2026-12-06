"""Reading the pull request through Git only: file lists, contents and diff parsing."""

import subprocess
import time
from pathlib import Path

import pytest
from review_helpers import DIFF, PROVIDER, commit, run, section

from devloop import git as gitmod
from devloop.config import REVIEWED_FILES
from devloop.git import GitTimeout
from devloop.review import gitread
from devloop.review import run as review_run
from devloop.review.model import ReviewError


def test_deleted_files_are_reviewed_from_the_diff(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    (repo / "gone.py").unlink()
    head = commit(repo, "delete")
    changed = gitread.changed_files(base, head, REVIEWED_FILES)
    assert changed == ["gone.py"]
    assert gitread.reviewable_blobs(head, changed) == []


def test_symlinks_are_never_read(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    (repo / "aaa_env.py").symlink_to("/proc/self/environ")
    (repo / "keep.py").write_text("x = 3\n")
    head = commit(repo, "symlink")
    changed = gitread.changed_files(base, head, REVIEWED_FILES)
    assert sorted(changed) == ["aaa_env.py", "keep.py"]
    assert gitread.reviewable_blobs(head, changed) == ["keep.py"]


def test_contents_come_from_the_head_commit_not_the_working_tree(repo: Path) -> None:
    (repo / "keep.py").write_text("x = 42\n")
    head = commit(repo, "edit")
    (repo / "keep.py").write_text("SECRET = 'working tree'\n")
    assert gitread.file_contents(head, "keep.py") == "x = 42\n"


def test_only_the_configured_file_types_are_reviewed(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    (repo / "README.md").write_text("changed\n")
    (repo / ".github").mkdir()
    (repo / ".github" / "ci.yml").write_text("on: push\n")
    (repo / "Dockerfile").write_text("FROM python\n")
    head = commit(repo, "config")
    assert sorted(gitread.changed_files(base, head, REVIEWED_FILES)) == [
        ".github/ci.yml",
        "Dockerfile",
    ]
    assert gitread.changed_files(base, head, ("*.md",)) == ["README.md"]


def test_changed_files_outside_the_diff_are_listed_as_unshown(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    (repo / "pyproject.toml").write_text("[project]\n")
    (repo / "uv.lock").write_text("version = 1\n")
    (repo / "README.md").write_text("changed\n")
    head = commit(repo, "add a dependency")
    changed = gitread.changed_files(base, head, REVIEWED_FILES)
    assert changed == ["pyproject.toml"]
    assert sorted(gitread.unshown_files(base, head, changed)) == ["README.md", "uv.lock"]


def test_an_attributes_file_cannot_run_a_diff_program(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    (repo / ".gitattributes").write_text("*.py diff=evil\n")
    (repo / "keep.py").write_text("x = 2\n")
    head = commit(repo, "attributes")
    run(repo, "config", "diff.evil.command", f"touch {repo / 'pwned'}")
    run(repo, "config", "diff.evil.textconv", f"touch {repo / 'pwned'}; cat")
    assert "+x = 2" in gitread.run_git_diff([f"{base}...{head}", "--", "*.py"])
    assert not (repo / "pwned").exists()


def test_run_git_ignores_an_inherited_git_dir(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decoy = tmp_path / "decoy"
    subprocess.run(["git", "init", "-q", str(decoy)], check=True, capture_output=True)
    monkeypatch.setenv("GIT_DIR", str(decoy / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(decoy / ".git" / "index"))
    assert sorted(gitread.run_git(["ls-files"]).split()) == ["README.md", "gone.py", "keep.py"]


def test_diff_lines_reads_hunks_by_their_counts() -> None:
    lines = gitread.diff_lines(DIFF)
    assert set(lines) == {"app.py", "gone.py"}
    assert lines["app.py"].right == {10, 11, 12, 13}
    assert lines["app.py"].left == {11}
    assert lines["gone.py"].right == set() and lines["gone.py"].left == {1, 2}


def test_quoted_paths_in_diff_headers_are_decoded() -> None:
    diff = (
        'diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n'
        '--- "a/caf\\303\\251.py"\n'
        '+++ "b/caf\\303\\251.py"\n'
        "@@ -1 +1 @@\n"
        "-x = 1\n"
        "+x = 2\n"
    )
    assert set(gitread.diff_lines(diff)) == {"café.py"}
    assert gitread.unquote_git_path('"b/tab\\there \\"q\\".py"') == 'b/tab\there "q".py'
    assert gitread.unquote_git_path("b/plain.py") == "b/plain.py"


def test_quoted_and_spaced_paths_from_git_itself_are_decoded(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    (repo / "café.py").write_text("x = 1\n")
    (repo / "my module.py").write_text("x = 1\n")
    head = commit(repo, "names")
    diff = run(repo, "diff", f"{base}...{head}", "--", "*.py")
    assert '"b/caf' in diff and "+++ b/my module.py\t" in diff
    assert set(gitread.diff_lines(diff + "\n")) == {"café.py", "my module.py"}


def test_split_diff_keys_each_section_by_its_reviewed_path() -> None:
    diff = (
        section("new.py")
        + "diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
        + "diff --git a/old.py b/moved.py\nrename from old.py\nrename to moved.py\n"
        "--- a/old.py\n+++ b/moved.py\n"
        "@@ -1 +1 @@\n-a\n+b\n"
        + "diff --git a/img.py b/img.py\nBinary files a/img.py and b/img.py differ\n"
    )
    parts = gitread.split_diff(diff)
    assert list(parts) == ["new.py", "gone.py", "moved.py", "img.py"]
    assert "".join(parts.values()) == diff
    assert gitread.renames(diff) == {"old.py": "moved.py"}
    assert gitread.hunk_count(diff) == 3


def test_a_quoted_mode_only_path_is_its_real_file() -> None:
    diff = (
        'diff --git "a/caf\\303\\251.py" "b/caf\\303\\251.py"\n'
        "old mode 100644\nnew mode 100755\n" + section("b.py")
    )
    assert list(gitread.split_diff(diff)) == ["café.py", "b.py"]


def test_changed_between_shows_both_sides_of_a_rename(repo: Path) -> None:
    base = run(repo, "rev-parse", "HEAD")
    run(repo, "mv", "keep.py", "kept.py")
    head = commit(repo, "rename")
    assert sorted(gitread.changed_between(base, head, REVIEWED_FILES)) == ["keep.py", "kept.py"]


@pytest.fixture()
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a git read half a second."""
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 0.5)


@pytest.mark.usefixtures("hanging_git", "short")
def test_a_git_that_hangs_fails_the_read_not_an_empty_file() -> None:
    start = time.monotonic()
    with pytest.raises(gitread.GitUnanswered, match="^git cat-file did not answer within 0.5s$"):
        gitread.file_contents("a" * 40, "x")
    assert time.monotonic() - start < 5


def test_a_timeout_says_only_its_message_on_every_python() -> None:
    """Never the raw arguments: they hold the pull request's paths and revisions."""
    error = gitread.GitUnanswered(["cat-file", "blob", "sha:secret/path"], 0.5)
    message = "git cat-file did not answer within 0.5s"
    assert (str(error), error.args) == (message, (message,))


def test_a_timeout_is_both_a_review_error_and_an_os_error() -> None:
    error = gitread.GitUnanswered(["diff"], 1)
    assert isinstance(error, ReviewError) and isinstance(error, OSError)
    assert isinstance(error, GitTimeout) and not isinstance(error, subprocess.CalledProcessError)


@pytest.fixture()
def in_a_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Work in an empty repository, so the object format read does not depend on pytest's cwd."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run(repo, "init", "-q")
    monkeypatch.chdir(repo)


@pytest.mark.usefixtures("in_a_repository", "hanging_git")
def test_a_hosted_review_whose_git_hangs_fails_with_an_annotation(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HANG_ON", "diff")
    # 2 s, not 0.5 s: the object format read before the diff is a real git call, and a
    # loaded test run can take longer than half a second to start it.
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 2.0)
    start = time.monotonic()
    code = review_run.outcome(
        PROVIDER, lambda: " ".join(gitread.changed_files("a" * 40, "b" * 40, REVIEWED_FILES))
    )
    assert time.monotonic() - start < 8
    out, err = capsys.readouterr()
    assert code == 1
    (line,) = out.splitlines()
    assert line.startswith("::error") and "git diff did not answer within 2s" in line
    assert "Traceback" not in out + err


def test_the_hardening_flags_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recording_git: Path
) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert gitread.run_git_diff(["--name-only", "x...y"], cwd=tmp_path) == ""
    argv = (recording_git / "argv").read_text().splitlines()
    env = (recording_git / "env").read_text().splitlines()
    assert argv == [
        "--attr-source=4b825dc642cb6eb9a060e54bf8d69288fbee4904",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--text",
        "--name-only",
        "x...y",
    ]
    assert [line for line in env if line.startswith("GIT_")] == []


@pytest.mark.usefixtures("in_a_repository", "hanging_git", "short")
def test_a_hung_object_format_read_fails_with_an_annotation(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HANG_ON", "rev-parse")
    start = time.monotonic()
    code = review_run.outcome(PROVIDER, lambda: gitread.run_git_diff(["--name-only"]))
    assert time.monotonic() - start < 5
    out, err = capsys.readouterr()
    assert code == 1
    (line,) = out.splitlines()
    assert line.startswith("::error") and "git rev-parse did not answer within 0.5s" in line
    assert "Traceback" not in out + err


def test_a_sha256_repository_diffs_without_its_attributes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    run(repo, "init", "-q", "--object-format=sha256")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    commit(repo, "base")
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / ".gitattributes").write_text("* -diff\n", encoding="utf-8")
    commit(repo, "hide")
    diff = gitread.run_git_diff(["HEAD~1", "HEAD"], cwd=repo)
    assert "+x = 2" in diff and "Binary files" not in diff


@pytest.mark.usefixtures("unknown_format_git")
def test_an_unknown_object_format_stops_the_review(tmp_path: Path) -> None:
    run(tmp_path, "init", "-q")
    with pytest.raises(ReviewError, match="unknown object format 'sha512'") as raised:
        gitread.run_git_diff(["--name-only"], cwd=tmp_path)
    assert not isinstance(raised.value, subprocess.CalledProcessError)
