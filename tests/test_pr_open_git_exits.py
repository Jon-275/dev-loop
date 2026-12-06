"""``devloop pr-open`` reads only git's documented "no" as absent; any other failure refuses.

``symbolic-ref --quiet`` (a detached HEAD), ``rev-parse --verify --quiet`` (no such ref)
and ``config --get`` (not set) say "no" with exit 1. Any other exit (128 outside a
repository, 129, a signal) or a git that cannot start is an error: the push is refused,
unless ``ALLOW_PUSH_TO_FINISHED_PR=1``; the local-review note stays a note.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_pr_open import GITHUB, World, _stdin

from devloop import pr_open as guard


@dataclass
class Exits(World):
    """The fake git and gh of ``test_pr_open``, with ``git <verb>`` exiting ``code``."""

    verb: str = "symbolic-ref"
    #: The exit code; None: git cannot be started.
    code: int | None = 128

    def __call__(self, args: Sequence[str], **kwargs: float) -> subprocess.CompletedProcess[str]:
        """Answer as the world does, except for the failing verb."""
        argv = list(args)
        if argv[:2] == ["git", self.verb]:
            self.calls.append(argv)
            if self.code is None:
                raise FileNotFoundError("git")
            return subprocess.CompletedProcess(argv, self.code, "", "fatal: secret-path\n")
        return super().__call__(args, **kwargs)


def test_outside_a_repository_by_hand_the_push_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real git exits 128 there: never "HEAD is detached" and exit 0."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert guard.main([], env={}) == 1
    err = capsys.readouterr().err
    assert "detached" not in err
    assert "error: the pre-push guard failed (git symbolic-ref exited 128)" in err


@pytest.mark.parametrize("code", [128, 129, -9, None])
def test_any_failure_but_git_s_no_refuses(
    code: int | None, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only exit 1 is "detached"; git's own words are never printed."""
    assert guard.main([], env={}, run=Exits(code=code)) == 1
    err = capsys.readouterr().err
    assert "detached" not in err and "secret-path" not in err
    assert "push refused" in err


def test_git_s_no_is_still_a_detached_head(capsys: pytest.CaptureFixture[str]) -> None:
    assert guard.main([], env={}, run=Exits(code=1)) == 0
    assert "HEAD is detached" in capsys.readouterr().err


def test_the_override_still_lets_the_push_through_with_a_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert guard.main([], env={guard.OVERRIDE: "1"}, run=Exits(code=128)) == 0
    assert "warning: ALLOW_PUSH_TO_FINISHED_PR=1; the pre-push guard failed (git symbolic-ref" in (
        capsys.readouterr().err
    )


def test_a_branch_that_cannot_be_read_is_refused_never_taken_as_new(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``rev-parse --verify`` exit 1 is "no such branch"; 128 is an error."""
    assert guard.main(["feat/x"], env={}, run=Exits(verb="rev-parse", code=128)) == 1
    assert "git rev-parse exited 128" in capsys.readouterr().err


def test_a_remote_that_is_not_there_is_refused_never_read_as_not_github(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``remote get-url`` has no "no": a missing remote is not "not a GitHub repository"."""
    assert (
        guard.main(["--remote", "nosuch", "feat/x"], env={}, run=Exits(verb="remote", code=2)) == 1
    )
    assert capsys.readouterr().err == (
        "error: the pre-push guard could not check 'feat/x' (remote 'nosuch' has no push URL "
        "here: git remote exited 2); push refused. To push anyway, set "
        "ALLOW_PUSH_TO_FINISHED_PR=1.\n"
    )


def test_the_review_note_stays_a_note_when_git_fails(capsys: pytest.CaptureFixture[str]) -> None:
    world = Exits(verb="rev-list", code=128, common="/clone/.git")
    code = guard.main(["--git-pre-push", "origin", GITHUB], env={}, run=world, stdin=_stdin("b"))
    assert code == 0
    assert (
        "note: could not read the local review records (git rev-list exited 128); not checked."
    ) in capsys.readouterr().err


def test_install_outside_a_repository_writes_nothing_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert guard.install(Exits(verb="rev-parse", code=128)) == 2
    assert capsys.readouterr().err == (
        "error: not inside a git repository, or git failed (git rev-parse exited 128)\n"
    )
    assert list(tmp_path.iterdir()) == []
