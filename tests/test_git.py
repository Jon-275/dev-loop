"""A git that does not answer is stopped, and its timeout is never read as an answer."""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from devloop import cli, council, stops
from devloop import git as gitmod
from devloop.bench import checks
from devloop.git import GitTimeout, file_at, git
from devloop.review import gitread, increment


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


@pytest.mark.parametrize(
    "args",
    [
        ["-c", "core.fsmonitor=x", "status"],
        ["-C", "repo", "status"],
        ["--git-dir", "elsewhere/.git", "--work-tree", "elsewhere", "status"],
        ["--attr-source", "4b825dc", "--namespace", "ns", "--config-env", "a=B", "status"],
        ["--git-dir=elsewhere/.git", "status"],
    ],
)
def test_a_global_options_value_is_never_named_as_the_command(args: list[str]) -> None:
    assert str(GitTimeout(args, 1)) == "git status did not answer within 1s"


def test_a_timeout_is_given_to_every_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound is read when git is called, and a caller's own bound wins."""
    assert (gitmod.LOCAL_TIMEOUT, gitmod.NETWORK_TIMEOUT) == (60.0, 120.0)
    seen: list[object] = []

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess([], 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(stops, "run", fake_run)
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 7.0)
    git(tmp_path, "status")
    git(tmp_path, "ls-remote", timeout=gitmod.NETWORK_TIMEOUT)
    assert seen == [7.0, 120.0]


@pytest.mark.usefixtures("hanging_git", "short")
def test_one_bound_reaches_every_caller(tmp_path: Path) -> None:
    """Raising or lowering ``devloop.git.LOCAL_TIMEOUT`` changes every bounded git read."""
    calls: dict[str, Callable[[], object]] = {
        "git.git": lambda: git(tmp_path, "status"),
        "gitread.run_git": lambda: gitread.run_git(["status"], cwd=tmp_path),
        "increment._git_code": lambda: increment._git_code(["status"]),
        "checks._base_bytes": lambda: checks._base_bytes(tmp_path, "HEAD", "x"),
    }
    for name, call in calls.items():
        start = time.monotonic()
        with pytest.raises(GitTimeout, match="within 0.5s$"):
            call()
        assert time.monotonic() - start < 5, name


@pytest.mark.usefixtures("hanging_git", "short")
def test_the_project_files_are_never_a_walk_when_git_hangs(tmp_path: Path) -> None:
    """A git that does not answer is not a missing git: no walk that lists ignored files."""
    (tmp_path / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
    (tmp_path / "ignored.log").write_text("", encoding="utf-8")
    with pytest.raises(GitTimeout, match="git ls-files did not answer"):
        council.project_files(tmp_path)


def test_the_project_files_are_a_walk_without_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no git to run, the walk is still the fallback."""
    (tmp_path / "kept.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    assert council.project_files(tmp_path) == ["kept.py"]


SRC = Path(__file__).resolve().parents[1] / "src"


@pytest.mark.parametrize("form", ["sha1", "sha256"])
def test_the_empty_tree_is_what_git_hashes(tmp_path: Path, form: str) -> None:
    git(tmp_path, "init", "-q", f"--object-format={form}")
    hashed = git(tmp_path, "hash-object", "-t", "tree", "/dev/null").strip()
    assert gitmod.empty_tree(tmp_path) == hashed


@pytest.mark.usefixtures("unknown_format_git")
def test_an_unknown_object_format_is_refused(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    with pytest.raises(gitmod.UnknownObjectFormat, match="^unknown object format 'sha512'$"):
        gitmod.empty_tree(tmp_path)


def test_outside_a_repository_the_format_read_fails(tmp_path: Path) -> None:
    """Never the SHA-1 tree "because it usually is": git's own failure is raised."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    with pytest.raises(subprocess.CalledProcessError):
        gitmod.empty_tree(outside)


def test_no_module_spells_an_empty_tree() -> None:
    """One table, in ``devloop/git.py``: no other module spells either hash."""
    spelled = sorted(
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if any(tree in path.read_text(encoding="utf-8") for tree in ("4b825dc6", "6ef19b41"))
    )
    assert spelled == ["devloop/git.py"]
