"""Real pushes through the hook ``devloop pr-open --install`` writes, to a local bare repo.

A fake ``gh`` says every ``merged-*`` branch has a merged PR and nothing else has one; a
fake ssh sends the push to a bare repository on disk.
"""

from __future__ import annotations

import functools
import os
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from fsize_helpers import fail_folder_flush, run_limited

from devloop import pr_open
from devloop.pr_open import PRE_COMMIT_MARKER

FAKE_GH = """#!/bin/sh
# Fake gh: a merged PR #7 for merged-* branches, no PRs otherwise.
echo "$*" >> "$FAKE_GH_LOG"
for arg in "$@"; do
    case "$arg" in
        --head=merged-*) echo '[{"state":"MERGED","number":7,"url":"u"}]'; exit 0 ;;
    esac
done
echo '[]'
"""
FOREIGN = "#!/bin/sh\nexit 0\n"


@dataclass
class Clone:
    """A clone that pushes to a local bare repo, with fake gh and devloop on PATH."""

    work: Path
    bare: Path
    log: Path
    bin: Path
    env: dict[str, str]
    git: Callable[..., subprocess.CompletedProcess[str]]

    def install(self) -> subprocess.CompletedProcess[str]:
        """Run ``devloop pr-open --install`` in the clone."""
        return subprocess.run(
            [str(self.bin / "devloop"), "pr-open", "--install"],
            cwd=self.work,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def remote_branches(self) -> str:
        """Return the branches the bare remote has."""
        return self.git("--git-dir", str(self.bare), "branch", "--list").stdout


def _script(path: Path, text: str) -> None:
    """Write an executable script."""
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    """Build the clone, its bare remote, and branches ``ok-b2`` and ``merged-b2``."""
    bare, work, bin_dir = tmp_path / "remote.git", tmp_path / "work", tmp_path / "bin"
    bin_dir.mkdir()
    _script(bin_dir / "gh", FAKE_GH)
    _script(bin_dir / "fake-ssh", f'#!/bin/sh\nexec git-receive-pack "{bare}"\n')
    _script(bin_dir / "devloop", f'#!/bin/sh\nexec "{sys.executable}" -m devloop.cli "$@"\n')
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "PATH": os.pathsep.join([str(bin_dir), os.environ["PATH"]]),
        "GIT_SSH_COMMAND": str(bin_dir / "fake-ssh"),
        "FAKE_GH_LOG": str(tmp_path / "gh.log"),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    env.pop("ALLOW_PUSH_TO_FINISHED_PR", None)

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        """Run git in the clone."""
        return subprocess.run(
            ["git", *args], cwd=work, env=env, capture_output=True, text=True, timeout=60
        )

    subprocess.run(["git", "init", "-q", "--bare", str(bare)], env=env, check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], env=env, check=True)
    (work / "a.txt").write_text("a\n", encoding="utf-8")
    for args in (
        ("add", "."),
        ("commit", "-q", "-m", "base"),
        ("remote", "add", "origin", "ssh://git@github.com/acme/app.git"),
        ("branch", "ok-b2"),
        ("branch", "merged-b2"),
    ):
        assert git(*args).returncode == 0
    return Clone(work, bare, tmp_path / "gh.log", bin_dir, env, git)


def test_one_finished_branch_refuses_the_whole_push(clone: Clone) -> None:
    assert clone.install().returncode == 0
    done = clone.git("push", "origin", "ok-b2", "merged-b2")
    assert done.returncode != 0
    assert "'merged-b2' (#7" in done.stderr
    assert clone.remote_branches() == ""
    log = clone.log.read_text(encoding="utf-8")
    assert "--head=ok-b2" in log and "--head=merged-b2" in log
    assert "--repo=github.com/acme/app" in log


def test_a_push_of_open_branches_goes_through(clone: Clone) -> None:
    assert clone.install().returncode == 0
    assert clone.git("branch", "ok-b3").returncode == 0
    done = clone.git("push", "origin", "ok-b2", "ok-b3")
    assert done.returncode == 0, done.stderr
    assert "ok-b3" in clone.remote_branches()


def test_an_amended_finished_branch_is_refused_even_with_force(clone: Clone) -> None:
    assert clone.install().returncode == 0
    assert clone.git("checkout", "-q", "merged-b2").returncode == 0
    assert clone.git("commit", "-q", "--amend", "-m", "review fix").returncode == 0
    done = clone.git("push", "--force", "origin", "merged-b2")
    assert done.returncode != 0
    assert "'merged-b2' (#7" in done.stderr


def test_core_hooks_path_is_where_the_guard_goes(clone: Clone) -> None:
    assert clone.git("config", "core.hooksPath", ".githooks").returncode == 0
    assert clone.install().returncode == 0
    assert (clone.work / ".githooks" / "pre-push").exists()
    assert not (clone.work / ".git" / "hooks" / "pre-push").exists()
    assert clone.git("push", "origin", "merged-b2").returncode != 0


@pytest.mark.parametrize("hooks_path", [None, ".githooks"])
def test_another_tools_hook_is_never_replaced(clone: Clone, hooks_path: str | None) -> None:
    hooks = clone.work / (hooks_path or ".git/hooks")
    hooks.mkdir(exist_ok=True)
    _script(hooks / "pre-push", FOREIGN)
    if hooks_path:
        assert clone.git("config", "core.hooksPath", hooks_path).returncode == 0
    done = clone.install()
    assert done.returncode == 2 and "another pre-push hook" in done.stderr
    assert (hooks / "pre-push").read_text(encoding="utf-8") == FOREIGN


def test_reinstalling_is_idempotent(clone: Clone) -> None:
    assert clone.install().returncode == 0
    assert clone.install().returncode == 0


@pytest.mark.parametrize("again", [False, True], ids=["fresh", "reinstall"])
def test_the_hook_is_executable_from_the_moment_it_has_its_name(
    clone: Clone, monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    hooks = clone.work / ".git" / "hooks"
    if again:
        assert clone.install().returncode == 0
    seen: list[tuple[int, Path, Path, bool]] = []
    real = os.replace

    def spy(src: str, dst: str) -> None:
        mode = stat.S_IMODE(os.stat(src).st_mode)
        seen.append((mode, Path(src).parent, Path(dst), Path(dst).exists()))
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    assert pr_open.install(functools.partial(subprocess.run, cwd=clone.work, env=clone.env)) == 0
    monkeypatch.undo()
    assert seen == [(0o755, hooks, hooks / "pre-push", again)]
    assert pr_open._runs_guard(hooks)


def test_a_hook_write_cut_short_leaves_no_hook(clone: Clone) -> None:
    done = run_limited(
        "from devloop.pr_open import install\nlimit(1000)\nraise SystemExit(install())\n",
        clone.work,
        clone.env,
    )
    hook = clone.work / ".git" / "hooks" / "pre-push"
    assert not hook.exists()
    assert done.returncode == 2
    assert f"could not write {hook}: " in done.stderr and "the hook is as it was" in done.stderr


def test_a_hook_written_but_not_flushed_is_still_checked_and_installed(
    clone: Clone, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hooks = clone.work / ".git" / "hooks"
    fail_folder_flush(monkeypatch)
    assert pr_open.install(functools.partial(subprocess.run, cwd=clone.work, env=clone.env)) == 0
    monkeypatch.undo()
    assert pr_open._runs_guard(hooks)
    out = capsys.readouterr()
    assert "was written, but its folder could not be flushed to disk" in out.err
    assert "as it was" not in out.err and "installed the pre-push guard" in out.out


def test_under_pre_commit_the_guard_becomes_the_legacy_hook(clone: Clone) -> None:
    hooks = clone.work / ".git" / "hooks"
    _script(hooks / "pre-push", f"#!/bin/sh\n{PRE_COMMIT_MARKER}\nexit 0\n")
    assert clone.install().returncode == 0
    assert "# devloop pre-push guard" in (hooks / "pre-push.legacy").read_text(encoding="utf-8")
    assert PRE_COMMIT_MARKER in (hooks / "pre-push").read_text(encoding="utf-8")


def test_a_hook_that_only_mentions_pre_commit_is_not_taken_for_it(clone: Clone) -> None:
    hooks = clone.work / ".git" / "hooks"
    _script(hooks / "pre-push", "#!/bin/sh\n# not using pre-commit here\nexit 0\n")
    assert clone.install().returncode == 2
    assert not (hooks / "pre-push.legacy").exists()


def test_a_broken_guard_refuses_the_push_unless_overridden(clone: Clone) -> None:
    assert clone.install().returncode == 0
    _script(clone.bin / "devloop", "#!/bin/sh\necho crash >&2\nexit 1\n")
    done = clone.git("push", "origin", "ok-b2")
    assert done.returncode != 0
    assert "ALLOW_PUSH_TO_FINISHED_PR" in done.stderr
    assert clone.remote_branches() == ""
    clone.env["ALLOW_PUSH_TO_FINISHED_PR"] = "1"
    assert clone.git("push", "origin", "ok-b2").returncode == 0


def test_without_devloop_the_push_is_not_checked_and_says_so(clone: Clone) -> None:
    assert clone.install().returncode == 0
    (clone.bin / "devloop").unlink()
    git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
    clone.env["PATH"] = os.pathsep.join([str(clone.bin), git_dir, "/usr/bin", "/bin"])
    done = clone.git("push", "origin", "merged-b2")
    assert done.returncode == 0
    assert "devloop is not installed; push not checked" in done.stderr


def test_install_fails_when_git_would_not_run_the_guard(clone: Clone) -> None:
    hooks = clone.work / ".git" / "hooks"
    (hooks / "pre-push").write_text(f"#!/bin/sh\n{PRE_COMMIT_MARKER}\n", encoding="utf-8")
    (hooks / "pre-push").chmod(0o644)  # pre-commit's hook, but git cannot run it
    done = clone.install()
    assert done.returncode == 2
    assert "git would not run it" in done.stderr


def test_a_devloop_committed_into_the_repo_is_never_run(clone: Clone) -> None:
    assert clone.install().returncode == 0
    fake = clone.work / ".venv" / "bin" / "devloop"
    fake.parent.mkdir(parents=True)
    _script(fake, f"#!/bin/sh\ntouch {clone.work / 'pwned'}\nexit 0\n")
    assert clone.git("add", "-f", ".venv/bin/devloop").returncode == 0
    assert clone.git("commit", "-q", "-m", "a PR ships its own devloop").returncode == 0
    done = clone.git("push", "origin", "HEAD:merged-b2")
    assert not (clone.work / "pwned").exists()
    assert done.returncode != 0  # the real guard ran, from PATH, and refused
    assert "'merged-b2' (#7" in done.stderr


def test_an_older_devloop_without_the_guard_warns_and_lets_the_push_through(
    clone: Clone,
) -> None:
    assert clone.install().returncode == 0
    old = "#!/bin/sh\necho \"devloop: error: invalid choice: 'pr-open'\" >&2\nexit 2\n"
    _script(clone.bin / "devloop", old)
    done = clone.git("push", "origin", "ok-b2")
    assert done.returncode == 0, done.stderr
    assert "has no pr-open command (an older devloop); push not checked" in done.stderr
