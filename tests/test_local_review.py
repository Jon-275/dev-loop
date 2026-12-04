"""Tests for the record that a local model review ran on a commit."""

import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

from devloop import local_review
from devloop.pr_open import Push, review_note

SHA = "a" * 40
OLDER = "b" * 40


def test_a_record_holds_only_the_reviewer_base_time_and_count(tmp_path: Path) -> None:
    written = local_review.write(tmp_path, SHA, "gemini", "origin/main", 3)
    assert written == tmp_path / "devloop" / "local-reviews" / SHA / "gemini"
    body = json.loads(written.read_text(encoding="utf-8"))
    assert set(body) == {"reviewer", "base", "findings", "time"}
    assert (body["reviewer"], body["base"], body["findings"]) == ("gemini", "origin/main", 3)
    assert local_review.reviewed(tmp_path, SHA)


def test_a_commit_with_no_record_is_not_reviewed(tmp_path: Path) -> None:
    assert not local_review.reviewed(tmp_path, SHA)


def test_a_folder_with_only_a_temporary_file_is_not_a_review(tmp_path: Path) -> None:
    folder = local_review.record_dir(tmp_path, SHA)
    folder.mkdir(parents=True)
    (folder / ".tmp-123").write_text("{", encoding="utf-8")
    assert not local_review.reviewed(tmp_path, SHA)


@pytest.mark.parametrize("blocked", ["devloop", f"devloop/local-reviews/{SHA}"])
def test_a_records_path_that_is_a_file_is_not_checked_not_empty(
    tmp_path: Path, blocked: str
) -> None:
    """Only a missing folder means no record; a file in the way is an error, said so."""
    path = tmp_path / blocked
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not a folder", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        local_review.reviewed(tmp_path, SHA)


def test_the_last_reviewed_commit_is_counted_back_from_the_pushed_one(tmp_path: Path) -> None:
    local_review.write(tmp_path, OLDER, "gemini", "main", 0)
    assert local_review.last_reviewed(tmp_path, [SHA, OLDER]) == 1
    assert local_review.last_reviewed(tmp_path, [OLDER]) == 0
    assert local_review.last_reviewed(tmp_path, [SHA]) is None


@pytest.mark.parametrize("sha", ["../x", "a" * 39, "A" * 40, SHA + "/.."])
def test_only_a_full_commit_id_names_a_record(tmp_path: Path, sha: str) -> None:
    with pytest.raises(ValueError, match="not a full commit id"):
        local_review.record_dir(tmp_path, sha)


@pytest.mark.parametrize("name", ["../gemini", "", ".hidden", "a/b"])
def test_only_a_plain_reviewer_name_is_written(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="not a reviewer name"):
        local_review.write(tmp_path, SHA, name, "main", 0)


def test_two_reviewers_recording_one_commit_at_once_both_keep_their_record(
    tmp_path: Path,
) -> None:
    names = [f"r{n}" for n in range(8)]
    threads = [
        threading.Thread(target=local_review.write, args=(tmp_path, SHA, n, "main", 1))
        for n in names
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    folder = local_review.record_dir(tmp_path, SHA)
    assert sorted(p.name for p in folder.iterdir()) == names


def _git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` with a fixed identity; return its output."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    done = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def test_a_review_of_a_merged_branch_never_counts_for_a_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reviewed feat/old merged into main; feat/new, never reviewed, is warned."""
    remote, repo = tmp_path / "remote.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(remote))
    _commit(repo, "base")
    _git(repo, "checkout", "-q", "-b", "feat/old")
    old = _commit(repo, "old")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge old", "feat/old")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "feat/new")
    new = _commit(repo, "new")
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    local_review.write(common, old, "gemini", "main", 0)
    monkeypatch.chdir(repo)
    note = review_note(Push("feat/new", new), subprocess.run)
    assert note.startswith("warning: no local review is recorded for 'feat/new'")
    local_review.write(common, new, "gemini", "main", 0)
    assert review_note(Push("feat/new", new), subprocess.run) == ""


def test_an_earlier_review_on_the_branchs_own_remote_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch pushed before its PR keeps its reviewed commits: they are its own."""
    remote, repo = tmp_path / "remote.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(remote))
    _commit(repo, "base")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "feat/x")
    reviewed = _commit(repo, "one")
    _git(repo, "push", "-q", "origin", "feat/x")
    fix = _commit(repo, "fix")
    common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    local_review.write(common, reviewed, "gemini", "main", 0)
    monkeypatch.chdir(repo)
    note = review_note(Push("feat/x", fix), subprocess.run)
    assert note.startswith("note: the last local review of 'feat/x' was 1 commit(s) before")


def test_a_new_branch_at_main_is_neither_warned_nor_told_git_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every commit is already on origin/main: nothing of its own to review."""
    remote, repo = tmp_path / "remote.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(remote))
    head = _commit(repo, "base")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "checkout", "-q", "-b", "feat/empty")
    monkeypatch.chdir(repo)
    assert review_note(Push("feat/empty", head), subprocess.run) == ""
