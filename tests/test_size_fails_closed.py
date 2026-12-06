"""``devloop size`` fails, not judged, when it cannot read git (decision 0030).

In CI a size that could not be measured because git could not be read exits 3, never 0.
Locally it exits 2 ("could not run", which ``devloop verify`` reads as not judged) and
names git and why; "is it fetched?" is said only when git answered that the base is not
a commit here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import MergeRepo, git, lines, pr_event
from test_local_git_timeouts import Stall, stall
from test_size import CFG, NO_API, _on_pr_branch

from devloop.cli import main
from devloop.git import failure
from devloop.size import run

__all__ = ["stall"]  # the fixture, used by name

NOT_JUDGED = "devloop size: not judged: git could not be read ("
NO_HELP = "the size is unknown, so the check fails. Re-run the job; the `large-pr-approved` "
SLOW = (
    "the size is unknown, so the check fails. A re-run helps only if the runner was slow; "
    "a file git cannot diff in time cannot be measured. The `large-pr-approved` label does "
    "not help."
)


class Break:
    """Which git command fails: a ``git`` on ``PATH`` that exits 128 on it, and its log."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep the log of git calls and how to set the environment."""
        self.log = folder / "calls"
        self.monkeypatch = monkeypatch

    def on(self, word: str, code: int = 128) -> None:
        """Make every git call with ``word`` as an argument fail with exit ``code``."""
        self.monkeypatch.setenv("BREAK_ON", word)
        self.monkeypatch.setenv("BREAK_CODE", str(code))


@pytest.fixture()
def broken(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Break:
    """Put a ``git`` on ``PATH`` that logs each call and fails the one :meth:`Break.on` names."""
    real = shutil.which("git")
    assert real is not None
    folder = tmp_path / "break-bin"
    folder.mkdir()
    found = Break(folder, monkeypatch)
    (folder / "git").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{found.log}"\n'
        'if [ -n "$BREAK_ON" ]; then\n'
        '  case " $* " in *" $BREAK_ON "*)\n'
        "    echo 'fatal: unable to read 1234abcd' >&2; exit \"${BREAK_CODE:-128}\" ;;\n"
        "  esac\n"
        "fi\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("BREAK_ON", raising=False)
    return found


def _ci(repo: Path, head: str = "HEAD^2") -> tuple[int, list[str]]:
    """Run the CI check on ``repo``'s merge ref, with no labels to read."""
    return run("pull_request", pr_event(repo, head=head), repo, CFG, NO_API)


def _local(repo: Path, base: str = "main^1") -> tuple[int, list[str]]:
    """Measure ``repo``'s checked-out branch from ``base``."""
    return run("", None, repo, CFG, NO_API, base=base)


# CI ----------------------------------------------------------------------------------


@pytest.mark.parametrize("word", ["diff", "rev-list"])
def test_ci_fails_not_judged_when_git_does_not_answer(
    merge_repo: MergeRepo, stall: Stall, word: str
) -> None:
    repo = merge_repo({"a.py": lines(10)})
    stall.on(word)
    code, out = _ci(repo)
    assert code == 3
    assert out == [f"{NOT_JUDGED}git {word} did not answer within 60s); {SLOW}"]


def test_ci_fails_not_judged_when_git_fails(merge_repo: MergeRepo, broken: Break) -> None:
    repo = merge_repo({"a.py": lines(10)})
    broken.on("--numstat")
    code, out = _ci(repo)
    assert code == 3
    assert out[-1].startswith(f"{NOT_JUDGED}git diff exited 128: fatal: unable to read 1234abcd)")


def test_ci_fails_not_judged_on_a_repository_with_a_missing_object(
    merge_repo: MergeRepo,
) -> None:
    repo = merge_repo({"a.py": lines(10)})
    blob = git(repo, "rev-parse", "HEAD:a.py").strip()
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    code, out = _ci(repo)
    assert code == 3
    assert out[-1].startswith(f"{NOT_JUDGED}git diff exited 128: ")


def test_ci_fails_not_judged_with_no_git(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = merge_repo({"a.py": lines(10)})
    payload = pr_event(repo)
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    code, out = run("pull_request", payload, repo, CFG, NO_API)
    assert code == 3
    assert out[-1].startswith(f"{NOT_JUDGED}git could not be run: ")


def test_ci_fails_not_judged_on_a_checkout_that_stops_at_head(
    merge_repo: MergeRepo, tmp_path: Path
) -> None:
    """A depth-1 checkout hides the merge's parents: git cannot say what the PR changed."""
    repo = merge_repo({"a.py": lines(500)})
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)],
        check=True,
        capture_output=True,
    )
    code, out = _ci(shallow, head="HEAD")
    assert code == 3
    assert out == [
        f"{NOT_JUDGED}the checkout is shallow and stops at HEAD, so its parents are not "
        f"there; fetch at least 2 commits); {NO_HELP}label does not help."
    ]


def test_ci_a_head_that_is_not_a_merge_is_not_judged(tmp_path: Path) -> None:
    """Not git failing, but a doubt all the same: not judged (decision 0030, scope)."""
    git(tmp_path, "init", "-q")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "one")
    code, out = _ci(tmp_path, head="HEAD")
    assert code == 3
    assert "not a merge ref" in out[0]


def test_the_command_exits_3_and_writes_the_error_line(
    merge_repo: MergeRepo,
    stall: Stall,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = merge_repo({"a.py": lines(5), "devloop.toml": '[framework]\nversion = "0.1"\n'})
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", pr_event(repo))
    stall.on("--numstat")
    assert main(["size", "--root", str(repo)]) == 3
    err = capsys.readouterr().err
    assert err.startswith("::error title=PR size::devloop size: not judged: git could not be read")


def test_a_reason_is_one_line_and_names_no_command_line() -> None:
    long = "fatal: " + "x" * 400 + "\nsecond line\n"
    error = subprocess.CalledProcessError(
        128, ["git", "-C", "/secret/root", "diff", "--numstat", "abc"], "", long
    )
    said = failure(error)
    assert "\n" not in said
    assert "/secret/root" not in said
    assert said.startswith("git diff exited 128: fatal: xxx")
    assert len(said) <= 240
    quiet = subprocess.CalledProcessError(1, ["git", "-C", "/r", "show", "x"], "", "")
    assert failure(quiet) == "git show exited 1"
    assert failure(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")) == (
        "git's output is not UTF-8 text: a file name, or git's own error text"
    )


# Local (--base) ------------------------------------------------------------------------


def test_local_merge_base_failure_names_git_never_asks_if_fetched(
    merge_repo: MergeRepo, broken: Break
) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    broken.on("merge-base")
    code, out = _local(repo)
    assert code == 2
    assert out == [
        f"{NOT_JUDGED}git merge-base exited 128: fatal: unable to read 1234abcd), "
        "so the branch from main^1 was not measured."
    ]


def test_local_rev_parse_failure_names_git_never_asks_if_fetched(
    merge_repo: MergeRepo, broken: Break
) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    broken.on("--verify")
    code, out = _local(repo)
    assert code == 2
    assert "is it fetched" not in out[-1]
    assert out[-1].startswith(f"{NOT_JUDGED}git rev-parse exited 128: ")


def test_local_rev_parse_that_exits_1_with_an_error_names_git_never_asks_if_fetched(
    merge_repo: MergeRepo, broken: Break
) -> None:
    """Exit 1 is git's "no" only when git says nothing: with error text, git failed."""
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    broken.on("--verify", code=1)
    code, out = _local(repo)
    assert code == 2
    assert "is it fetched" not in out[-1]
    assert out[-1].startswith(f"{NOT_JUDGED}git rev-parse exited 1: fatal: unable to read")


def test_local_base_that_does_not_exist_still_asks_if_fetched(merge_repo: MergeRepo) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    assert _local(repo, "no-such-branch") == (
        2,
        ["devloop size: cannot compare with no-such-branch; is it fetched?"],
    )


def test_local_unrelated_histories_are_named_not_taken_for_unfetched(
    merge_repo: MergeRepo,
) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    git(repo, "checkout", "-q", "--orphan", "alone")
    git(repo, "commit", "-q", "-m", "alone")
    code, out = _local(repo, "main")
    assert code == 2
    assert out == [
        "devloop size: cannot compare with main: it has no commit in common with HEAD "
        "(unrelated histories, or a shallow clone that stops before they meet)."
    ]


@pytest.mark.parametrize("base", ["-x", "--output=/tmp/p", ""])
def test_local_base_that_looks_like_an_option_is_refused_before_git(
    merge_repo: MergeRepo, broken: Break, base: str
) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    if broken.log.exists():
        broken.log.unlink()
    assert _local(repo, base) == (2, [f"devloop size: {base!r} is not a revision"])
    assert not broken.log.exists()
