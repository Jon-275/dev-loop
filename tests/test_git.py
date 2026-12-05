"""A git that does not answer is stopped, and its timeout is never read as an answer."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from devloop import cli
from devloop import git as gitmod
from devloop.git import GitTimeout, file_at, git


@pytest.fixture()
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give a local git call half a second."""
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 0.5)


@pytest.mark.usefixtures("hanging_git", "short")
def test_a_git_that_hangs_is_a_timeout_naming_the_verb(tmp_path: Path) -> None:
    start = time.monotonic()
    with pytest.raises(GitTimeout) as raised:
        git(tmp_path, "status")
    assert time.monotonic() - start < 5
    assert str(raised.value) == "git status did not answer within 0.5s"
    assert isinstance(raised.value, OSError)
    assert not isinstance(raised.value, subprocess.CalledProcessError)


@pytest.mark.usefixtures("hanging_git", "short")
def test_file_at_raises_on_a_timeout_never_says_absent(tmp_path: Path) -> None:
    start = time.monotonic()
    with pytest.raises(GitTimeout, match="git show did not answer"):
        file_at(tmp_path, "HEAD", "x")
    assert time.monotonic() - start < 5


@pytest.mark.usefixtures("hanging_git", "short")
def test_the_base_rules_are_not_replaced_by_the_pull_requests_when_git_hangs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "devloop.toml").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    start = time.monotonic()
    code = cli.entry(["changelog", "check", "--config-from", "main"], environ={})
    assert time.monotonic() - start < 5
    out, err = capsys.readouterr()
    assert code == 2
    assert "git rev-parse did not answer within 0.5s" in err
    assert "pull request's own rules" not in out + err


def test_the_message_never_carries_arguments() -> None:
    args = ["--literal-pathspecs", "ls-tree", "-z", "sha", "--", "secret/path"]
    assert str(GitTimeout(args, 1)) == "git ls-tree did not answer within 1s"
    assert str(GitTimeout(["--version"], 2.5)) == "git git did not answer within 2.5s"


def test_a_timeout_is_given_to_every_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound is read when git is called, and a caller's own bound wins."""
    assert (gitmod.LOCAL_TIMEOUT, gitmod.NETWORK_TIMEOUT) == (60.0, 120.0)
    seen: list[object] = []

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 7.0)
    git(tmp_path, "status")
    git(tmp_path, "ls-remote", timeout=gitmod.NETWORK_TIMEOUT)
    assert seen == [7.0, 120.0]
