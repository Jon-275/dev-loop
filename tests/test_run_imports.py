"""A box's work enters the owner's clone only as a checked bundle (invariant I8)."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from box_fakes import KINDS, UNPACKED, Crash, bundle, owner, run

from devloop.run import imports
from devloop.run.imports import Caps, Refused, Unsettled, accept

CAPS = Caps(bundle=2**20, unpacked=UNPACKED)


def _refs(clone: Path) -> str:
    """Return every ref in the clone, with its commit."""
    return run(clone, "for-each-ref")


def test_an_honest_bundle_moves_the_task_branch_and_records_the_import(tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    head = accept(clone / ".git", "t", 1, bundle(box, given, "honest", 1), given, None, CAPS)
    assert (
        run(clone, "rev-parse", "refs/heads/run/t", "refs/devloop/import/t/1").split() == [head] * 2
    )
    assert (clone / ".git" / "devloop" / "run" / "imports" / "t" / "1.bundle").is_file()
    later = accept(clone / ".git", "t", 2, bundle(box, head, "honest", 2), head, head, CAPS)
    assert run(clone, "rev-parse", "refs/heads/run/t") == later
    run(clone, "merge-base", "--is-ancestor", head, later)


@pytest.mark.parametrize("kind", [k for k in KINDS if k != "honest"])
def test_a_hostile_bundle_is_refused_and_writes_no_ref(kind: str, tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    before = _refs(clone)
    with pytest.raises(Refused):
        accept(clone / ".git", "t", 1, bundle(box, given, kind, 1), given, None, CAPS)
    assert _refs(clone) == before
    assert list((clone / ".git" / "devloop" / "run" / "imports" / "t").iterdir()) == []


def test_a_bundle_over_the_byte_cap_is_refused_before_it_is_stored(tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)
    with pytest.raises(Refused, match="byte cap"):
        accept(clone / ".git", "t", 1, data, given, None, Caps(len(data) - 1, UNPACKED))
    assert not (clone / ".git" / "devloop").exists()
    assert accept(clone / ".git", "t", 1, data, given, None, Caps(len(data), UNPACKED))


def test_a_task_branch_that_moved_since_the_box_got_its_head_is_not_moved(tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    first = accept(clone / ".git", "t", 1, bundle(box, given, "honest", 1), given, None, CAPS)
    before = _refs(clone)
    with pytest.raises(Refused, match="compare-and-set"):  # the box was given the base
        accept(clone / ".git", "t", 2, bundle(box, first, "honest", 2), first, given, CAPS)
    with pytest.raises(Refused, match="compare-and-set"):  # nor may it appear from nowhere
        accept(clone / ".git", "u", 2, bundle(box, given, "honest", 3), given, given, CAPS)
    assert _refs(clone) == before


def test_the_task_branch_only_fast_forwards_whatever_head_the_box_was_given(
    tmp_path: Path,
) -> None:
    clone, box, given = owner(tmp_path)
    first = accept(clone / ".git", "t", 1, bundle(box, given, "honest", 1), given, None, CAPS)
    before = _refs(clone)
    with pytest.raises(Refused, match="does not descend"):  # given the base, not run/t
        accept(clone / ".git", "t", 2, bundle(box, given, "honest", 2), given, first, CAPS)
    assert _refs(clone) == before


def test_an_import_number_is_used_once(tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)
    first = accept(clone / ".git", "t", 1, data, given, None, CAPS)
    before = _refs(clone)
    with pytest.raises(Refused, match="compare-and-set"):
        accept(clone / ".git", "t", 1, bundle(box, first, "honest", 2), first, first, CAPS)
    assert _refs(clone) == before
    stored = clone / ".git" / "devloop" / "run" / "imports" / "t" / "1.bundle"
    assert stored.read_bytes() == data  # the record of the accepted import is kept


def test_an_import_that_loses_the_race_keeps_the_winners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    mine, theirs = bundle(box, given, "honest", 1), bundle(box, given, "honest", 2)
    ready, done, real, lost = threading.Event(), threading.Event(), imports._git, []

    def held(
        common: Path, *args: str, data: bytes = b"", late: type[Exception] = Refused
    ) -> subprocess.CompletedProcess[bytes]:
        """Hold the first ref transaction until the rival import has committed its own."""
        if args[0] == "update-ref" and not ready.is_set():
            ready.set()
            assert done.wait(60)
        return real(common, *args, data=data, late=late)

    def first() -> None:
        """Import ``mine``, which loses."""
        with contextlib.suppress(Refused):
            lost.append(accept(clone / ".git", "t", 1, mine, given, None, CAPS))

    monkeypatch.setattr(imports, "_git", held)
    thread = threading.Thread(target=first)
    thread.start()
    assert ready.wait(60)
    head = accept(clone / ".git", "t", 1, theirs, given, None, CAPS)
    done.set()
    thread.join()
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    assert (lost, run(clone, "rev-parse", "refs/heads/run/t")) == ([], head)
    assert [(f.name, f.read_bytes()) for f in folder.iterdir()] == [("1.bundle", theirs)]


def test_the_cap_counts_no_object_the_clone_already_has(tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    big = bytes(UNPACKED * 3 // 4)  # the old and new file are each under the cap, not both
    for content in (big, big + b"one more line\n"):
        (box / "f").write_bytes(content)
        run(box, "commit", "-qam", "big")
    run(box, "push", "-q", str(clone), "HEAD~:refs/heads/big")
    run(box, "bundle", "create", "-q", str(tmp_path / "edit"), "HEAD", "^HEAD~")
    base = run(box, "rev-parse", "HEAD~")
    accept(clone / ".git", "t", 1, (tmp_path / "edit").read_bytes(), base, None, CAPS)


@pytest.mark.parametrize(
    ("error", "raised"),
    [(Crash, Crash), (KeyboardInterrupt, KeyboardInterrupt), (OSError, Unsettled)],
)
def test_a_call_killed_after_its_transaction_leaves_its_record_for_the_next_one(
    error: type[BaseException],
    raised: type[BaseException],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clone, box, given = owner(tmp_path)
    data, dead = bundle(box, given, "honest", 1), subprocess.Popen(["true"])
    dead.wait()

    def killed(*args: object) -> None:
        """Fail to move the record into place, once the refs have moved."""
        raise error

    with monkeypatch.context() as patch, pytest.raises(raised):
        patch.setattr(os, "getpid", lambda: dead.pid)
        patch.setattr(Path, "replace", killed)
        patch.setattr(os, "link", killed)  # the settle's placing of the record fails too
        accept(clone / ".git", "t", 1, data, given, None, CAPS)
    head = run(clone, "rev-parse", "refs/devloop/import/t/1")
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    (folder / f".3-{os.getppid()}-live").mkdir()  # a live process's call keeps its folder
    (folder / f".4-{dead.pid}-early").mkdir()  # a call killed before its transaction
    (folder / f".4-{dead.pid}-early" / "bundle").write_bytes(data)  # records nothing
    accept(clone / ".git", "t", 2, bundle(box, head, "honest", 2), head, head, CAPS)
    assert sorted(f.name for f in folder.iterdir()) == [
        f".3-{os.getppid()}-live",
        "1.bundle",
        "2.bundle",
    ]
    assert (folder / "1.bundle").read_bytes() == data


def test_recovery_skips_names_it_did_not_make_and_a_folder_another_call_took(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data, dead = bundle(box, given, "honest", 1), subprocess.Popen(["true"])
    dead.wait()
    accept(clone / ".git", "t", 1, data, given, None, CAPS)
    folder, real = clone / ".git" / "devloop" / "run" / "imports" / "t", imports._git
    odd, mine = [".x-y-z", ".1-0-x", ".1-1-x", f".1-{'9' * 20}-x"], f".1-{dead.pid}-x"
    for name in (*odd, mine):
        (folder / name).mkdir()
    (folder / "1.bundle").replace(folder / mine / "bundle")

    def rival(common: Path, *args: str, data: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        """Let another recovery take the folder once this one has read it."""
        done = real(common, *args, data=data)
        if args[0] == "bundle":
            (folder / mine).rename(tmp_path / "taken")
        return done

    monkeypatch.setattr(imports, "_git", rival)
    imports._recover(clone / ".git", "t", folder)
    assert sorted(f.name for f in folder.iterdir()) == sorted(odd)


@pytest.mark.parametrize("raced", [False, True])
def test_a_symbolic_task_ref_never_moves_the_branch_it_names(
    raced: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    run(clone, "symbolic-ref", "refs/heads/run/t", "refs/heads/main")
    real = imports._git

    def unseen(
        common: Path, *args: str, data: bytes = b"", late: type[Exception] = Refused
    ) -> subprocess.CompletedProcess[bytes]:
        """Miss that the ref is symbolic, as if it turned so after the check."""
        if args[0] == "symbolic-ref":
            return subprocess.CompletedProcess(args, 1)
        return real(common, *args, data=data, late=late)

    if raced:
        monkeypatch.setattr(imports, "_git", unseen)
    with contextlib.nullcontext() if raced else pytest.raises(Refused, match="symbolic"):
        accept(clone / ".git", "t", 1, bundle(box, given, "honest", 1), given, given, CAPS)
    assert run(clone, "rev-parse", "refs/heads/main") == given


def test_a_symbolic_import_ref_never_creates_the_ref_it_names(tmp_path: Path) -> None:
    clone, box, given = owner(tmp_path)
    run(clone, "symbolic-ref", "refs/devloop/import/t/1", "refs/heads/escaped")
    with pytest.raises(Refused, match="compare-and-set"):
        accept(clone / ".git", "t", 1, bundle(box, given, "honest", 1), given, None, CAPS)
    assert "refs/heads/escaped" not in _refs(clone)


@pytest.mark.parametrize(
    ("task", "n", "given"),
    [("../x", 1, "a" * 40), ("T", 1, "a" * 40), ("t", 0, "a" * 40), ("t", 1, "HEAD")],
)
def test_a_bad_task_number_or_commit_is_refused_before_git_runs(
    task: str, n: int, given: str, tmp_path: Path
) -> None:
    with pytest.raises(Refused):
        accept(tmp_path / "nowhere", task, n, b"", given, None, CAPS)
    assert list(tmp_path.iterdir()) == []


def test_git_that_runs_too_long_refuses_the_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)

    def slow(*args: object, **kwargs: object) -> None:
        """Run out of time."""
        raise subprocess.TimeoutExpired("git", 600)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(Refused, match="600 s"):
        accept(clone / ".git", "t", 1, data, given, None, CAPS)


@pytest.mark.parametrize("committed", [True, False])
def test_a_timeout_of_the_transaction_is_settled_by_reading_the_import_ref_back(
    committed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data, real, before = bundle(box, given, "honest", 1), subprocess.run, _refs(clone)

    def late(
        command: list[str], *, input: bytes, env: dict[str, str], **_: object
    ) -> subprocess.CompletedProcess[bytes]:
        """Run out of time on the ref transaction, after it commits or before it runs."""
        if "update-ref" in command:
            if committed:
                real(command, input=input, env=env, capture_output=True, check=False)
            raise subprocess.TimeoutExpired("git", 600)
        return real(command, input=input, env=env, capture_output=True, check=False)

    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", late)
        if committed:
            head = accept(clone / ".git", "t", 1, data, given, None, CAPS)
        else:
            with pytest.raises(Refused, match="600 s"):
                accept(clone / ".git", "t", 1, data, given, None, CAPS)
    if committed:  # the refs moved, so the import stands and its record is kept
        assert (
            run(clone, "rev-parse", "refs/heads/run/t", "refs/devloop/import/t/1").split()
            == [head] * 2
        )
        assert [(f.name, f.read_bytes()) for f in folder.iterdir()] == [("1.bundle", data)]
    else:
        assert (_refs(clone), list(folder.iterdir())) == (before, [])


def test_git_killed_after_its_transaction_commits_still_records_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data, real = bundle(box, given, "honest", 1), shutil.which("git")
    wrapper = tmp_path / "bin"
    wrapper.mkdir()
    (wrapper / "git").write_text(  # the real git, killed by a signal once update-ref is done
        f'#!/bin/sh\ncase " $* " in *" update-ref "*) {real} "$@"; kill -9 $$;;\n'
        f'*) exec {real} "$@";; esac\n'
    )
    (wrapper / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper}:{os.environ['PATH']}")
    head = accept(clone / ".git", "t", 1, data, given, None, CAPS)
    monkeypatch.undo()
    assert (
        run(clone, "rev-parse", "refs/heads/run/t", "refs/devloop/import/t/1").split() == [head] * 2
    )
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    assert [(f.name, f.read_bytes()) for f in folder.iterdir()] == [("1.bundle", data)]


def test_an_unsettled_import_is_recorded_by_the_next_call_in_the_same_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)

    def full(*args: object) -> None:
        """Fail every move of the record into place: the disk is full."""
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch, pytest.raises(Unsettled, match="re-read run/t"):
        patch.setattr(Path, "replace", full)
        patch.setattr(os, "link", full)
        accept(clone / ".git", "t", 1, data, given, None, CAPS)
    head = run(clone, "rev-parse", "refs/devloop/import/t/1")
    assert run(clone, "rev-parse", "refs/heads/run/t") == head  # the refs did move
    later = accept(clone / ".git", "t", 2, bundle(box, head, "honest", 2), head, head, CAPS)
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    assert sorted(f.name for f in folder.iterdir()) == ["1.bundle", "2.bundle"]
    assert (folder / "1.bundle").read_bytes() == data
    assert run(clone, "rev-parse", "refs/heads/run/t") == later


def test_recovery_leaves_a_folder_this_process_is_still_using(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data, real, out = bundle(box, given, "honest", 1), imports._git, []
    held: list[str] = []
    done: list[str] = []
    ready, go = threading.Event(), threading.Event()

    def holding(
        common: Path, *args: str, data: bytes = b"", late: type[Exception] = Refused
    ) -> subprocess.CompletedProcess[bytes]:
        """Hold the ref transaction until a recovery in this process has run."""
        if args[0] == "update-ref":
            ready.set()
            assert go.wait(60)
        return real(common, *args, data=data, late=late)

    def first() -> None:
        """Import the bundle, which a recovery must not take while it runs."""
        out.append(accept(clone / ".git", "t", 1, data, given, None, CAPS))

    monkeypatch.setattr(imports, "_git", holding)
    thread = threading.Thread(target=first)
    thread.start()
    assert ready.wait(60)
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    held.extend(f.name for f in folder.iterdir())
    imports._recover(clone / ".git", "t", folder)
    done.extend(f.name for f in folder.iterdir())
    go.set()
    thread.join()
    assert (len(held), done) == (1, held)  # the running call's folder is left alone
    assert [(f.name, f.read_bytes()) for f in folder.iterdir()] == [("1.bundle", data)]
    assert out == [run(clone, "rev-parse", "refs/heads/run/t")]


def _holding(
    name: str, ready: threading.Event, go: threading.Event
) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Return a ``_git`` that holds thread ``name``'s ref transaction until ``go`` is set."""
    real = imports._git

    def held(
        common: Path, *args: str, data: bytes = b"", late: type[Exception] = Refused
    ) -> subprocess.CompletedProcess[bytes]:
        """Hold the ref transaction of thread ``name``."""
        if args[0] == "update-ref" and threading.current_thread().name == name:
            ready.set()
            assert go.wait(60)
        return real(common, *args, data=data, late=late)

    return held


def test_recovery_through_another_spelling_of_the_clone_leaves_a_folder_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(clone)
    data, ready, go, out = bundle(box, given, "honest", 1), threading.Event(), threading.Event(), []
    monkeypatch.setattr(imports, "_git", _holding("first", ready, go))
    thread = threading.Thread(
        target=lambda: out.append(accept(clone / ".git", "t", 1, data, given, None, CAPS)),
        name="first",
    )
    thread.start()
    assert ready.wait(60)
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    before = sorted(f.name for f in folder.iterdir())
    imports._recover(alias / ".git", "t", alias / ".git" / "devloop" / "run" / "imports" / "t")
    after = sorted(f.name for f in folder.iterdir())
    go.set()
    thread.join()
    assert (len(before), after) == (1, before)  # the same folder, under another name
    assert [(f.name, f.read_bytes()) for f in folder.iterdir()] == [("1.bundle", data)]
    assert out == [run(clone, "rev-parse", "refs/heads/run/t")]


def test_a_rival_with_the_same_head_that_loses_keeps_the_winners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    mine = bundle(box, given, "honest", 1)
    (tmp_path / "mine.bundle").write_bytes(mine)
    head = run(clone, "bundle", "list-heads", str(tmp_path / "mine.bundle")).split()[0]
    run(box, "update-ref", "--no-deref", "HEAD", head)
    run(box, "bundle", "create", "-q", str(tmp_path / "theirs.bundle"), "HEAD", f"^{given}^")
    theirs = (tmp_path / "theirs.bundle").read_bytes()  # the same head, another basis
    assert theirs != mine
    ready, go, out = threading.Event(), threading.Event(), {}
    monkeypatch.setattr(imports, "_git", _holding("mine", ready, go))

    def first() -> None:
        """Import ``mine``, held until ``theirs`` has committed."""
        with contextlib.suppress(Refused, Unsettled):
            out["mine"] = accept(clone / ".git", "t", 1, mine, given, None, CAPS)

    thread = threading.Thread(target=first, name="mine")
    thread.start()
    assert ready.wait(60)
    out["theirs"] = accept(clone / ".git", "t", 1, theirs, given, None, CAPS)
    go.set()
    thread.join()
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    assert out == {"theirs": head, "mine": head}  # the same import: both see it stand
    assert [(f.name, f.read_bytes()) for f in folder.iterdir()] == [("1.bundle", theirs)]


def _settled_by(
    monkeypatch: pytest.MonkeyPatch, transaction: Callable[[Path, str], None], read: str
) -> None:
    """Make the ref transaction run ``transaction`` and fail, and the read-back give ``read``.

    ``read`` is ``"real"``, ``"failed"`` (git exits 128) or ``"timeout"``.
    """
    real = imports._git

    def fake(
        common: Path, *args: str, data: bytes = b"", late: type[Exception] = Refused
    ) -> subprocess.CompletedProcess[bytes]:
        """Stand in for git at the transaction and the read-back."""
        if args[0] == "update-ref":
            head = data.decode().split("create ")[1].split()[1]
            transaction(common, head)
            raise late("git update-ref took more than 600 s")
        if args[0] == "for-each-ref" and read == "failed":
            return subprocess.CompletedProcess(args, 128)
        if args[0] == "for-each-ref" and read == "timeout":
            raise late("git for-each-ref took more than 600 s")
        return real(common, *args, data=data, late=late)

    monkeypatch.setattr(imports, "_git", fake)


@pytest.mark.parametrize("read", ["failed", "timeout"])
def test_a_read_back_that_fails_is_unsettled_and_keeps_the_bundle(
    read: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)

    def commit(common: Path, head: str) -> None:
        """Commit the transaction for real."""
        run(clone, "update-ref", "refs/devloop/import/t/1", head)
        run(clone, "update-ref", "refs/heads/run/t", head)

    _settled_by(monkeypatch, commit, read)
    with pytest.raises(Unsettled, match="re-read run/t"):
        accept(clone / ".git", "t", 1, data, given, None, CAPS)
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    kept = [f for f in folder.iterdir()]
    assert [f.name.startswith(".1-") for f in kept] == [True]
    assert (kept[0] / "bundle").read_bytes() == data


def test_an_import_ref_turned_symbolic_is_not_taken_as_committed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)

    def aside(common: Path, head: str) -> None:
        """Leave the import ref a link to another ref at the head, and run/t where it was."""
        run(clone, "update-ref", "refs/heads/other", head)
        run(clone, "symbolic-ref", "refs/devloop/import/t/1", "refs/heads/other")

    _settled_by(monkeypatch, aside, "real")
    with pytest.raises(Refused, match="lost"):
        accept(clone / ".git", "t", 1, data, given, None, CAPS)
    assert list((clone / ".git" / "devloop" / "run" / "imports" / "t").iterdir()) == []


def test_a_transaction_that_moved_only_the_import_ref_is_unsettled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data = bundle(box, given, "honest", 1)

    def part(common: Path, head: str) -> None:
        """Move the import ref, and not run/t: a commit that failed part-way."""
        run(clone, "update-ref", "refs/devloop/import/t/1", head)

    _settled_by(monkeypatch, part, "real")
    with pytest.raises(Unsettled, match="run/t does not name"):
        accept(clone / ".git", "t", 1, data, given, None, CAPS)
    assert run(clone, "for-each-ref", "refs/heads/run/t") == ""
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    assert [f.name.startswith(".1-") for f in folder.iterdir()] == [True]


def test_a_call_that_ends_does_not_unmark_a_new_folder_on_its_reused_inode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, box, given = owner(tmp_path)
    data, ready, go, out = bundle(box, given, "honest", 1), threading.Event(), threading.Event(), []
    monkeypatch.setattr(imports, "_inode", lambda path: (1, 1))  # every folder on one inode
    monkeypatch.setattr(imports, "_git", _holding("held", ready, go))
    thread = threading.Thread(
        target=lambda: out.append(accept(clone / ".git", "t", 1, data, given, None, CAPS)),
        name="held",
    )
    thread.start()
    assert ready.wait(60)
    accept(clone / ".git", "u", 1, bundle(box, given, "honest", 2), given, None, CAPS)  # ends
    folder = clone / ".git" / "devloop" / "run" / "imports" / "t"
    before = sorted(f.name for f in folder.iterdir())
    imports._recover(clone / ".git", "t", folder)
    after = sorted(f.name for f in folder.iterdir())
    go.set()
    thread.join()
    assert (len(before), after) == (1, before)  # still marked live after the other call ended
    assert out == [run(clone, "rev-parse", "refs/heads/run/t")]
