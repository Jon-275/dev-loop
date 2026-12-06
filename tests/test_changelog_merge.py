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


#: Each doubt about the merge: what the payload says (or None: no file), and the ref.
DOUBTS = {
    "another head": ('{"pull_request": {"head": {"sha": "%s"}}}', "refs/x/pr"),
    "no payload": (None, "refs/x/pr"),
    "unreadable payload": ("{not json", "refs/x/pr"),
    "no head": ('{"pull_request": {"number": 7}}', "refs/x/pr"),
    "no merge ref": ('{"pull_request": {"head": {"sha": "%s"}}}', "refs/x/gone"),
}


@pytest.mark.parametrize("doubt", DOUBTS)
def test_every_doubt_about_the_merge_is_not_judged_by_changes_and_changelog(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doubt: str
) -> None:
    """One check for all three commands: each doubt exits 3, as ``devloop size`` does."""
    repo = merge_repo({"README.md": "better\n"}, base=BASE)
    payload, rev = DOUBTS[doubt]
    event = tmp_path / "event.json"
    if payload is not None:
        main_sha = git(repo, "rev-parse", "HEAD^1").strip()
        event.write_text(payload.replace("%s", main_sha), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    _unrelated_head(repo)
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    merge = ["--merge", rev, "--config-from", "refs/x/pr^1"]
    argv = ["changes", "--root", str(repo), "--event", "pull_request_target", *merge]
    assert main(argv) == 3
    assert out.read_text(encoding="utf-8").startswith("code=true\ndoc_tests=\nscope=full\n")
    assert main(["changelog", "--root", str(repo), "check", "--pr", *merge]) == 3


@pytest.mark.parametrize("rev", ["-x", "--output=/tmp/p", ""])
def test_a_merge_that_looks_like_an_option_is_refused(
    merge_repo: MergeRepo, rev: str, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = merge_repo({"changes/good.added.md": "- x\n"}, base=BASE)
    with pytest.raises(SystemExit) as stopped:
        main(["changelog", "--root", str(repo), "check", f"--merge={rev}"])
    assert stopped.value.code == 2
    assert "is not a revision" in capsys.readouterr().err
