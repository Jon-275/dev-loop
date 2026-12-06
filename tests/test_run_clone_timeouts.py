"""The loop's own git is bounded, and a git that does not answer is never an answer.

Every git process :class:`~devloop.run.local.Clone` starts has a bound: ``fetch`` and
``push`` get ``devloop.git.NETWORK_TIMEOUT``, every other call ``LOCAL_TIMEOUT``. A stall
is a :class:`~devloop.git.GitTimeout`, never a WorldError, so ``catch_up`` never reads it
as a conflict or as "no merge in progress"; inside the loop it is a not-judged stop. A
worktree or a merge that a stopped git left unfinished is never used.

The ``stall`` fixture puts a git on ``PATH`` that sleeps 10 s on one word and cuts only
that call's bound to 1 s: with no bound the sleep ends in exit 0 (an answer), and the
test fails.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from conftest import git
from test_local_git_timeouts import Stall, stall
from test_run_local import TASK, _commit, _moved_base, clone
from test_run_stops import _run, _world

from devloop import git as gitmod
from devloop.git import GitTimeout
from devloop.run.api import Stop, WorldError
from devloop.run.local import Clone

__all__ = ["clone", "stall"]  # the fixtures, used by name


def _conflict(clone: Clone, tmp_path: Path) -> str:
    """Make origin's main and the task's branch change ``src/mine.py``; return the base."""
    _moved_base(clone, tmp_path)
    other = tmp_path / "other"
    _commit(other, "src/mine.py", "theirs")
    git(other, "push", "-q", "origin", "main")
    return clone.trusted()


def test_a_fetch_that_does_not_answer_names_the_network_bound(clone: Clone, stall: Stall) -> None:
    """``trusted`` raises with fetch's bound, read when git is called; never a commit."""
    stall.on("fetch")
    started = time.monotonic()
    with pytest.raises(GitTimeout, match=r"^git fetch did not answer within 120s$"):
        clone.trusted()
    assert time.monotonic() - started < 8


def test_the_bound_is_read_when_git_is_called(
    clone: Clone, stall: Stall, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raising devloop.git's bounds reaches the loop's git."""
    monkeypatch.setattr(gitmod, "NETWORK_TIMEOUT", 33.0)
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 44.0)
    stall.on("fetch")
    with pytest.raises(GitTimeout, match="within 33s"):
        clone.trusted()
    stall.on("--verify")
    with pytest.raises(GitTimeout, match=r"^git rev-parse did not answer within 44s$"):
        clone.git(clone.root, "rev-parse", "--verify", "HEAD")


def test_a_push_that_does_not_answer_is_never_taken_as_pushed(clone: Clone, stall: Stall) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    head = _commit(clone.worktree("a"), "src/done")
    stall.on("push")
    with pytest.raises(GitTimeout, match=r"^git push did not answer within 120s$"):
        clone.push(TASK, head)


def test_a_merge_that_does_not_answer_is_never_a_conflict(
    clone: Clone, stall: Stall, tmp_path: Path
) -> None:
    """Not None (a conflict, which makes the task wait) and not a WorldError."""
    moved = _moved_base(clone, tmp_path)
    stall.on("merge")
    with pytest.raises(GitTimeout, match=r"^git merge did not answer within 60s$"):
        clone.catch_up(TASK, moved)


def test_reading_a_conflict_that_does_not_answer_is_never_a_conflict(
    clone: Clone, stall: Stall, tmp_path: Path
) -> None:
    """A real conflict, then the read of its files stalls: raised, never None."""
    base = _conflict(clone, tmp_path)
    stall.on("--diff-filter=U")
    with pytest.raises(GitTimeout, match="git diff did not answer"):
        clone.catch_up(TASK, base)


def test_asking_whether_a_merge_is_in_progress_never_reads_a_stall_as_no(
    clone: Clone, stall: Stall, tmp_path: Path
) -> None:
    base = _conflict(clone, tmp_path)
    stall.on("MERGE_HEAD")
    with pytest.raises(GitTimeout, match="git rev-parse did not answer"):
        clone.catch_up(TASK, base)


def test_a_merge_left_in_progress_is_never_read_as_this_merge_s_conflict(
    clone: Clone, tmp_path: Path
) -> None:
    """A merge a stopped git left (MERGE_HEAD, conflict files) stops the run; nothing aborted."""
    base = _conflict(clone, tmp_path)
    path = clone.worktree("a")
    with pytest.raises(subprocess.CalledProcessError):  # the conflict, left in progress
        git(path, "merge", "-q", base)
    with pytest.raises(WorldError, match=r"a merge is in progress in run/a's worktree"):
        clone.catch_up(TASK, base)
    assert git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD").strip() == base


def test_a_worktree_a_stopped_git_left_locked_is_never_used(clone: Clone) -> None:
    """``git worktree add`` locks the folder ("initializing") until it is done."""
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    git(clone.root, "worktree", "lock", "--reason", "initializing", str(path))
    with pytest.raises(WorldError, match=r"the worktree of run/a is not finished"):
        clone.prepare(TASK, trusted)


def test_a_folder_git_does_not_list_as_a_worktree_is_never_used(clone: Clone) -> None:
    trusted = clone.trusted()
    clone.worktree("a").mkdir(parents=True)
    with pytest.raises(WorldError, match=r"the worktree of run/a is not finished"):
        clone.prepare(TASK, trusted)


def test_the_saved_settings_that_do_not_answer_stop_the_start(clone: Clone, stall: Stall) -> None:
    stall.on("--system")
    with pytest.raises(GitTimeout, match=r"^git config did not answer within 60s$"):
        clone.snapshot()
    assert clone.at_start is None


def test_the_clone_s_own_settings_that_do_not_answer_are_never_none(
    clone: Clone, stall: Stall
) -> None:
    stall.on("--includes")
    with pytest.raises(GitTimeout, match="git config did not answer"):
        clone._local(clone.root)


def test_a_fingerprint_that_does_not_answer_is_never_hashed(clone: Clone, stall: Stall) -> None:
    """Two stalls hashing nothing would read as "unchanged"; noting says it was not noted."""
    clone.snapshot()
    stall.on("--show-origin")
    with pytest.raises(GitTimeout, match="git config did not answer"):
        clone.fingerprint()
    with pytest.raises(WorldError, match=r"^not noted: git config did not answer within 60s$"):
        clone.note(None, Stop("not_judged", "x"))


def test_a_git_timeout_in_the_loop_is_a_not_judged_stop_never_raised(tmp_path: Path) -> None:
    """Written to the ledger and noted, exit 3; not raised as an error the loop did not expect."""
    world = _world()
    world.raises["checks"] = GitTimeout(["merge"], 60.0)
    reason = "not judged: git merge did not answer within 60s"
    assert _run(world, tmp_path) == Stop("not_judged", reason)
    assert [e[3] for e in world.log if e[0] == "note"] == [reason]
    assert '"reason": "not judged: git merge did not answer within 60s"' in (
        tmp_path / "ledger.jsonl"
    ).read_text(encoding="utf-8")


def test_a_failed_read_of_the_merge_in_progress_is_never_no(
    clone: Clone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only git's "no" (exit 1) means no merge is in progress; 128 is a WorldError."""
    clone.prepare(TASK, clone.trusted())
    real = Clone._call

    def broken(self: Clone, cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
        """Fail the MERGE_HEAD read as a broken repository does."""
        if "MERGE_HEAD" in args:
            return subprocess.CompletedProcess(list(args), 128, b"", b"fatal: bad")
        return real(self, cwd, *args)

    monkeypatch.setattr(Clone, "_call", broken)
    with pytest.raises(WorldError, match="git rev-parse failed: fatal: bad"):
        clone.catch_up(TASK, clone.trusted())
