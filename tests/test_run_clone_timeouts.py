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

import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import git
from test_local_git_timeouts import Stall, stall
from test_run_local import TASK, _commit, _moved_base, clone
from test_run_stops import _pushed_outside, _run, _world

from devloop import git as gitmod
from devloop.git import GitTimeout
from devloop.run.api import Stop, Unfinished, UnknownCommit, WorldError
from devloop.run.ledger import Ledger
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
    with pytest.raises(GitTimeout, match=r"^git merge did not answer within 120s$"):
        clone.catch_up(TASK, moved)


def test_a_worktree_add_gets_the_network_bound_and_is_named(clone: Clone, stall: Stall) -> None:
    """A smudge filter (git-lfs) can download during ``worktree add``: 120 s, and "add" named."""
    trusted = clone.trusted()
    stall.on("add")
    with pytest.raises(GitTimeout, match=r"^git worktree add did not answer within 120s$"):
        clone.prepare(TASK, trusted)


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


def test_asking_after_a_failed_merge_never_reads_a_stall_as_no(
    clone: Clone, stall: Stall, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the read after the merge stalls: never "no merge in progress", never a conflict."""
    base = _conflict(clone, tmp_path)
    stall.on("MERGE_HEAD", armed=False)
    real = Clone._run

    def arming(self: Clone, cwd: Path, *args: str) -> str:
        """Run git; once the merge itself has run, stall the reads of MERGE_HEAD."""
        try:
            return real(self, cwd, *args)
        finally:
            if args[0] == "merge":
                stall.marker.touch()

    monkeypatch.setattr(Clone, "_run", arming)
    with pytest.raises(GitTimeout, match="git rev-parse did not answer"):
        clone.catch_up(TASK, base)
    stall.marker.unlink()  # the merge is still there: neither aborted nor read as none
    assert git(clone.worktree("a"), "rev-parse", "-q", "--verify", "MERGE_HEAD").strip() == base


def test_a_merge_left_in_progress_is_never_read_as_this_merge_s_conflict(
    clone: Clone, tmp_path: Path
) -> None:
    """A merge a stopped git left (MERGE_HEAD, conflict files) stops the run; nothing aborted."""
    base = _conflict(clone, tmp_path)
    path = clone.worktree("a")
    with pytest.raises(subprocess.CalledProcessError):  # the conflict, left in progress
        git(path, "merge", "-q", base)
    with pytest.raises(Unfinished, match=r"a merge is in progress in run/a's worktree") as raised:
        clone.catch_up(TASK, base)
    assert git(path, "rev-parse", "-q", "--verify", "MERGE_HEAD").strip() == base
    _remedy(str(raised.value), "git merge --abort", path)
    assert clone.catch_up(TASK, base) is None  # the conflict, now this merge's own


def _remedy(message: str, starts: str, cwd: Path) -> None:
    """Run the command the message names that starts with ``starts``, with real git."""
    named = [c for c in re.findall(r"`([^`]+)`", message) if c.startswith(starts)]
    assert named, message
    subprocess.run(shlex.split(named[0]), cwd=cwd, check=True, capture_output=True)


def test_a_worktree_a_stopped_git_left_locked_is_never_used(clone: Clone) -> None:
    """``git worktree add`` locks the folder ("initializing") until it is done."""
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    git(clone.root, "worktree", "lock", "--reason", "initializing", str(path))
    with pytest.raises(Unfinished, match=r"the worktree of run/a is locked") as raised:
        clone.prepare(TASK, trusted)
    _remedy(str(raised.value), "git worktree remove -f -f", clone.root)
    assert clone.prepare(TASK, trusted) == trusted


def test_a_worktree_the_owner_locked_can_be_unlocked(clone: Clone) -> None:
    trusted = clone.trusted()
    head = clone.prepare(TASK, trusted)
    git(clone.root, "worktree", "lock", "--reason", "mine", str(clone.worktree("a")))
    with pytest.raises(Unfinished, match=r"locked \(mine\)") as raised:
        clone.prepare(TASK, trusted)
    _remedy(str(raised.value), "git worktree unlock", clone.root)
    assert clone.prepare(TASK, trusted) == head


def test_a_folder_git_does_not_list_as_a_worktree_is_never_used(clone: Clone) -> None:
    trusted = clone.trusted()
    path = clone.worktree("a")
    path.mkdir(parents=True)
    with pytest.raises(Unfinished, match=r"git does not list .* as a worktree") as raised:
        clone.prepare(TASK, trusted)
    assert f"delete {path}" in str(raised.value)
    shutil.rmtree(path)
    _remedy(str(raised.value), "git worktree prune", clone.root)
    assert clone.prepare(TASK, trusted) == trusted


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
    stall.on("refs/replace/")
    with pytest.raises(GitTimeout, match="git for-each-ref did not answer"):
        clone.fingerprint()
    stall.on("--show-origin")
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


def test_a_history_git_cannot_read_is_never_not_in_history(clone: Clone) -> None:
    """Only git's "no" (exit 1) is "not in history"; an unknown commit (128) is a WorldError."""
    trusted = clone.trusted()
    assert not clone.contains(trusted, _commit(clone.root, "local.txt"))
    with pytest.raises(UnknownCommit, match=r"git cannot tell if cccccccccccc is in .*: fatal"):
        clone.contains(trusted, "c" * 40)
    with pytest.raises(UnknownCommit, match=r"\(ffffffffffff not in this clone\)$") as raised:
        clone.contains("f" * 40, trusted)
    assert raised.value.missing == ("f" * 40,)


def _object(root: Path, sha: str) -> Path:
    """Return the loose object file of ``sha`` in ``root``'s clone."""
    return root / ".git" / "objects" / sha[:2] / sha[2:]


def test_the_unknown_commit_named_is_the_one_missing(clone: Clone) -> None:
    """A session's commit gone from the clone is named, not GitHub's head beside it."""
    trusted = clone.trusted()
    tree = git(clone.root, "rev-parse", "HEAD^{tree}").strip()
    gone = git(clone.root, "commit-tree", tree, "-m", "the session's commit").strip()
    _object(clone.root, gone).chmod(0o644)
    _object(clone.root, gone).unlink()
    with pytest.raises(UnknownCommit, match=rf"\({gone[:12]} not in this clone\)") as raised:
        clone.contains(trusted, gone)
    assert raised.value.missing == (gone,)


@pytest.fixture
def unreadable(clone: Clone) -> Iterator[str]:
    """Return a commit of the clone, on no branch, whose object file cannot be opened."""
    tree = git(clone.root, "rev-parse", "HEAD^{tree}").strip()
    head = git(clone.root, "commit-tree", tree, "-p", "HEAD", "-m", "unreadable").strip()
    found = _object(clone.root, head)
    found.chmod(0o000)
    yield head
    found.chmod(0o644)


def test_an_unreadable_commit_is_a_failed_read_never_unknown(clone: Clone, unreadable: str) -> None:
    """Git says "no" for it as for a missing one, but says why: the run stops."""
    with pytest.raises(WorldError, match="unable to open loose object") as raised:
        clone.contains(unreadable, clone.trusted())
    assert not isinstance(raised.value, UnknownCommit)


def test_an_unreadable_head_on_github_stops_the_run(
    clone: Clone, unreadable: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub's head is a commit the clone has but cannot read: never "pushed outside"."""
    trusted = clone.trusted()
    world = _pushed_outside(
        tmp_path, monkeypatch, lambda commit: clone.contains(unreadable, trusted)
    )
    stop = _run(world, tmp_path)
    assert stop.kind == "not_judged" and "unable to open loose object" in stop.reason
    assert "a" not in Ledger(tmp_path / "ledger.jsonl").waiting()


def test_a_history_git_cannot_walk_is_not_an_unknown_commit(clone: Clone) -> None:
    """Both commits are here, a parent of one is gone: a plain WorldError, never UnknownCommit."""
    trusted = clone.trusted()
    tree = git(clone.root, "rev-parse", "HEAD^{tree}").strip()
    lost = git(clone.root, "commit-tree", tree, "-m", "lost parent").strip()
    child = git(clone.root, "commit-tree", tree, "-p", lost, "-m", "parent gone").strip()
    found = clone.root / ".git" / "objects" / lost[:2] / lost[2:]
    found.chmod(0o644)
    found.unlink()
    with pytest.raises(WorldError, match="git cannot tell if") as raised:
        clone.contains(child, trusted)
    assert not isinstance(raised.value, UnknownCommit)


def test_a_failed_history_read_stops_the_run_and_merges_nothing(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scripted world's commits are unknown to the real clone: git exits 128.

    Read as "not in history", the loop caught up (merged the base into the branch); now
    the run stops not judged, with nothing caught up, pushed, opened or merged.
    """
    world = _world()
    monkeypatch.setattr(world, "contains", clone.contains)
    stop = _run(world, tmp_path)
    assert stop.kind == "not_judged" and "git cannot tell if c0" in stop.reason
    assert not [e for e in world.log if e[0] in ("caught up", "pushed", "merged")]
    assert not world.prs


@pytest.mark.parametrize("where", ["prepare", "catch_up"])
def test_an_unfinished_worktree_or_merge_sets_only_its_task_aside(
    tmp_path: Path, where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A durable wait for that task, not a stop of the whole run; the owner releases it."""
    world = _world()
    if where == "catch_up":
        world.move_base_after = "checks"

    def unfinished(*args: object) -> str:
        """Refuse as a stopped git's leftovers are refused."""
        raise Unfinished("a merge is in progress in run/a's worktree")

    monkeypatch.setattr(world, where, unfinished)
    stop = _run(world, tmp_path)
    assert stop.kind == "owner"
    assert "a waits for you: a merge is in progress in run/a's worktree" in stop.reason
    assert Ledger(tmp_path / "ledger.jsonl").waiting() == {
        "a": "a merge is in progress in run/a's worktree"
    }


def _slow_checkout(clone: Clone, monkeypatch: pytest.MonkeyPatch) -> str:
    """Make every checkout of the base download slowly (a smudge filter); return the base.

    Only the checkout gets the short bound: 1 s stands for 120 s against a slow
    download, and the filter sleeps 3 s, so ``git worktree add`` is stopped part way.
    """
    (clone.root / ".gitattributes").write_text("src/big filter=slow\n", encoding="utf-8")
    _commit(clone.root, "src/big", "data")
    git(clone.root, "push", "-q", "origin", "main")
    git(clone.root, "config", "filter.slow.smudge", "sleep 3; cat")
    trusted = clone.trusted()
    monkeypatch.setattr(gitmod, "NETWORK_TIMEOUT", 1.0)
    return trusted


def test_a_base_checkout_a_stopped_git_left_locked_is_made_again(
    clone: Clone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The base checkout is the loop's own: what a stopped add left never strands later runs."""
    trusted = _slow_checkout(clone, monkeypatch)
    with pytest.raises(GitTimeout, match="git worktree add did not answer within 1s"):
        clone.verify_merged(trusted, [])
    listing = git(clone.root, "worktree", "list", "--porcelain")
    assert "locked initializing" in listing  # what git leaves behind
    git(clone.root, "config", "--unset", "filter.slow.smudge")
    monkeypatch.setattr(gitmod, "NETWORK_TIMEOUT", 120.0)
    for _ in range(2):
        clone.verify_merged(trusted, [])
        base = clone.home / "base"
        assert (base / "src" / "big").read_text(encoding="utf-8") == "data"
    assert "locked" not in git(clone.root, "worktree", "list", "--porcelain")


def test_a_worktree_add_that_stopped_is_not_a_change_to_the_settings(
    clone: Clone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The half-made folder is the run's own: noting says nothing changed during the run."""
    trusted = _slow_checkout(clone, monkeypatch)
    clone.snapshot()
    with pytest.raises(GitTimeout, match="git worktree add did not answer"):
        clone.prepare(TASK, trusted)
    assert clone.worktree("a").exists()
    monkeypatch.setattr(gitmod, "NETWORK_TIMEOUT", 120.0)
    assert clone.at_start == clone.fingerprint()
    clone.note(None, Stop("not_judged", "not judged: git worktree add did not answer"))


def test_a_settings_change_before_a_stopped_add_is_still_reported(
    clone: Clone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the run's own folder is taken in: a change made before the add still refuses noting."""
    trusted = _slow_checkout(clone, monkeypatch)
    clone.snapshot()
    git(clone.root, "config", "devloop.probe", "changed")  # as a session could
    with pytest.raises(GitTimeout, match="git worktree add did not answer"):
        clone.prepare(TASK, trusted)
    monkeypatch.setattr(gitmod, "NETWORK_TIMEOUT", 120.0)
    with pytest.raises(WorldError, match="the git settings or hooks changed during the run"):
        clone.note(None, Stop("not_judged", "x"))


def test_a_stopped_add_raises_its_own_error_when_the_read_after_it_stalls(
    clone: Clone, stall: Stall, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fingerprint read after the add stalls too: the add's timeout is the one raised."""
    trusted = _slow_checkout(clone, monkeypatch)
    clone.snapshot()
    stall.on("--show-origin", armed=False)
    real = Clone._checkout

    def arming(self: Clone, path: Path, *args: str) -> None:
        """Add the worktree; once the add has failed, stall the fingerprint's reads."""
        try:
            real(self, path, *args)
        except GitTimeout:
            stall.marker.touch()
            raise

    monkeypatch.setattr(Clone, "_checkout", arming)
    with pytest.raises(GitTimeout, match=r"^git worktree add did not answer within 1s$"):
        clone.prepare(TASK, trusted)


def test_a_merge_left_in_progress_is_never_handed_to_a_session(
    clone: Clone, tmp_path: Path
) -> None:
    """``prepare`` refuses it too, so no session starts on a half-done merge (I4)."""
    base = _conflict(clone, tmp_path)
    with pytest.raises(subprocess.CalledProcessError):  # left in progress, as a stopped merge
        git(clone.worktree("a"), "merge", "-q", base)
    with pytest.raises(Unfinished, match=r"a merge is in progress in run/a's worktree"):
        clone.prepare(TASK, base)


@pytest.mark.parametrize("real", [False, True], ids=["scripted", "real-git"])
def test_no_session_starts_on_a_merge_left_in_progress(
    clone: Clone, tmp_path: Path, real: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task with an open pull request goes to review without ``prepare``: it waits (I4).

    Run 1 opens the pull request, then stops. Run 2 finds a merge left in the worktree
    and a judge that fails: no review session starts, and only that task waits.
    """
    world = _world()
    world.raises["checks"] = WorldError("GitHub did not answer")
    _run(world, tmp_path)
    assert world.prs, "run 1 opened the pull request"
    sessions = sum(1 for e in world.log if e[0] == "session")
    if real:
        base = _conflict(clone, tmp_path)
        with pytest.raises(subprocess.CalledProcessError):  # left in progress
            git(clone.worktree("a"), "merge", "-q", base)
        monkeypatch.setattr(world, "ready", clone.ready)
    else:

        def unfinished(task: object) -> None:
            """Refuse as a merge left in progress is refused."""
            raise Unfinished("a merge is in progress in run/a's worktree")

        monkeypatch.setattr(world, "ready", unfinished)
    monkeypatch.setattr(world, "judge", lambda task, trusted, head: False)  # the gate fails
    stop = _run(world, tmp_path)
    assert sum(1 for e in world.log if e[0] == "session") == sessions
    assert stop.kind == "owner"
    assert "a waits for you: a merge is in progress in run/a's worktree" in stop.reason


def test_no_session_starts_in_a_worktree_the_owner_locked(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task with an open pull request reaches review without ``prepare``: the lock holds."""
    world = _world()
    world.raises["checks"] = WorldError("GitHub did not answer")
    _run(world, tmp_path)
    sessions = sum(1 for e in world.log if e[0] == "session")
    clone.prepare(TASK, clone.trusted())
    git(clone.root, "worktree", "lock", "--reason", "mine", str(clone.worktree("a")))
    monkeypatch.setattr(world, "ready", clone.ready)
    monkeypatch.setattr(world, "judge", lambda task, trusted, head: False)  # the gate fails
    stop = _run(world, tmp_path)
    assert sum(1 for e in world.log if e[0] == "session") == sessions
    assert stop.kind == "owner"
    assert "a waits for you: the worktree of run/a is locked (mine)" in stop.reason


def _shell(command: str, cwd: Path) -> bool:
    """Run git commands joined by ``;`` and ``&&`` as a shell does; return if the last ran clean.

    Each runs through the test's ``git`` helper, in ``cwd``.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    ok, joined, part = True, ";", list[str]()
    for token in [*lexer, ";"]:
        if token not in (";", "&&"):
            part.append(token)
            continue
        if joined == ";" or ok:
            assert part[0] == "git", command
            try:
                git(cwd, *part[1:])
                ok = True
            except subprocess.CalledProcessError:
                ok = False
        joined, part = token, []
    return ok


@pytest.mark.parametrize("locked", [True, False], ids=["locked", "unlocked"])
def test_no_session_starts_when_the_worktree_folder_is_gone(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, locked: bool
) -> None:
    """A folder deleted while git still lists it makes that task wait; the run goes on."""
    world = _world()
    world.raises["checks"] = WorldError("GitHub did not answer")
    _run(world, tmp_path)
    sessions = sum(1 for e in world.log if e[0] == "session")
    clone.prepare(TASK, clone.trusted())
    if locked:
        git(clone.root, "worktree", "lock", str(clone.worktree("a")))  # prune keeps a locked one
    shutil.rmtree(clone.worktree("a"))  # git still lists it
    monkeypatch.setattr(world, "ready", clone.ready)
    monkeypatch.setattr(world, "head", clone.head)  # the review turn reads no head first
    stop = _run(world, tmp_path)
    assert sum(1 for e in world.log if e[0] == "session") == sessions
    assert "a waits for you: the worktree of run/a is missing" in stop.reason
    assert _shell(stop.reason.split("`")[1], clone.root)  # the command it names
    clone.ready(TASK)  # whole again: listed, unlocked, there


def test_the_missing_worktree_command_keeps_git_s_refusal_of_a_branch_in_use(
    clone: Clone,
) -> None:
    """With ``run/<id>`` checked out in the main checkout, the named command is refused."""
    clone.prepare(TASK, clone.trusted())
    path = clone.worktree("a")
    git(clone.root, "worktree", "lock", str(path))
    shutil.rmtree(path)
    git(clone.root, "checkout", "-q", "--ignore-other-worktrees", "run/a")
    with pytest.raises(Unfinished, match="the worktree of run/a is missing") as raised:
        clone.ready(TASK)
    assert not _shell(str(raised.value).split("`")[1], clone.root)
    assert not path.exists()
    assert clone._listed(path) is None  # the entry pruned, nothing added in its place
