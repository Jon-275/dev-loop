"""``devloop changelog check --merge REV``: the fragments are read from REV's git objects.

dev-loop runs the check on ``pull_request_target`` from the default branch's checkout,
with the pull request fetched as objects (decision 0032). So the working tree is the
default branch's, never the pull request's: only REV's fragments are judged, and a merge
that is not the event's pull request's is not judged (exit 2).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import MergeRepo, git, pr_event
from test_size_doubts import _unrelated_head

from devloop import changelog
from devloop.cli import main
from devloop.config import Changelog

BASE = {"devloop.toml": '[framework]\nversion = "0.1"\n', "changes/README.md": "# about\n"}
CHECK = ["check", "--merge", "refs/x/pr", "--config-from", "refs/x/pr^1"]


def _check(repo: Path, *extra: str) -> int:
    """Run ``devloop changelog check --merge refs/x/pr`` in ``repo``; return its exit code."""
    return main(["changelog", "--root", str(repo), *CHECK, *extra])


def test_only_the_merge_s_fragments_are_judged_not_the_working_tree_s(
    merge_repo: MergeRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = merge_repo({"changes/Bad.added.md": "- x\n"}, base=BASE)
    monkeypatch.setenv("GITHUB_EVENT_PATH", pr_event(repo))
    _unrelated_head(repo)
    (repo / "changes").mkdir()
    (repo / "changes" / "tree-only.md").write_text("- y\n", encoding="utf-8")
    assert _check(repo) == 1
    err = capsys.readouterr().err
    assert "Bad.added.md: name must be" in err
    assert "tree-only.md" not in err


def test_a_symlink_fragment_in_the_merge_is_an_error(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"a.txt": "x\n"}, base=BASE)
    git(repo, "checkout", "-q", "-b", "link", "HEAD^2")
    os.symlink("../README.md", repo / "changes" / "a.added.md")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "link")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge link", "link")
    git(repo, "update-ref", "refs/x/pr", "HEAD")
    listed = changelog.listed(repo, Changelog(), "refs/x/pr")
    assert [(item.name, item.link) for item in listed] == [("a.added.md", True)]
    assert changelog.check(repo, Changelog(), "refs/x/pr") == [
        "a.added.md: is a symlink; a fragment must be a file"
    ]


def test_a_merge_that_is_not_the_event_s_pull_request_s_is_not_judged(
    merge_repo: MergeRepo, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = merge_repo({"changes/good.added.md": "- x\n"}, base=BASE)
    monkeypatch.setenv("GITHUB_EVENT_PATH", pr_event(repo, head="HEAD^1"))
    _unrelated_head(repo)
    assert _check(repo, "--pr") == 2
    assert "refs/x/pr is a merge, but not this pull request's" in capsys.readouterr().err


@pytest.mark.parametrize("rev", ["-x", "--output=/tmp/p", ""])
def test_a_merge_that_looks_like_an_option_is_refused(
    merge_repo: MergeRepo, rev: str, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = merge_repo({"changes/good.added.md": "- x\n"}, base=BASE)
    with pytest.raises(SystemExit) as stopped:
        main(["changelog", "--root", str(repo), "check", f"--merge={rev}"])
    assert stopped.value.code == 2
    assert "is not a revision" in capsys.readouterr().err
