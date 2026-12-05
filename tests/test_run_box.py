"""Boxes: their ledger events, the moves the loop makes them through, and the Plain backend."""

from __future__ import annotations

import contextlib
import errno
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from box_fakes import FakeBox, owner, run

from devloop.run import box as box_module
from devloop.run.box import BoxError, Boxes, BoxFailed, Plain, Ran, box_id
from devloop.run.imports import Caps, accept
from devloop.run.ledger import Ledger, LedgerError

LINE = ["recorded", "prepared", "running", "ended", "exported", "reaped", "destroyed"]


def _states(ledger: Ledger, box: str) -> list[str]:
    """Return every state the ledger records for ``box``, oldest first."""
    return [str(e["state"]) for e in ledger.events() if e["event"] == "box" and e["box"] == box]


def _reaped_first(fake: FakeBox, *boxes: str) -> None:
    """Assert each of ``boxes`` was reaped, then destroyed, by the fake backend."""
    for box in boxes:
        verbs = [verb for verb, name in fake.calls if name == box]
        assert "reap" in verbs and verbs.index("reap") < verbs.index("destroy"), (box, verbs)


def _setup(tmp: Path) -> tuple[Ledger, FakeBox, Boxes, str]:
    """Return a ledger, a fake box over a real clone, the loop's boxes and the given head."""
    _, repo, given = owner(tmp)
    ledger, fake = Ledger(tmp / "ledger.jsonl"), FakeBox(repo)
    return ledger, fake, Boxes(ledger, fake, "clone", print), given


def test_a_box_id_is_one_per_clone_task_number_and_kind() -> None:
    keys = [
        (c, t, n, k) for c in "xy" for t in ("a", None) for n in (1, 2) for k in ("build", "env")
    ]
    ids = {box_id(*key) for key in keys}
    assert len(ids) == len(keys)
    assert all(len(i) <= 80 and i.replace("-", "").isalnum() and i.islower() for i in ids)
    assert box_id("x", "a", 1, "build") == box_id("x", "a", 1, "build")


def test_box_events_are_checked_when_written_and_read(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    assert ledger.boxes() == {}  # a ledger from before boxes still reads
    good: dict[str, object] = {"box": "build-" + "a" * 40, "kind": "build", "state": "recorded"}
    for bad in ({"box": "../x"}, {"kind": "agent"}, {"state": "absent"}, {"n": "1"}, {}):
        with pytest.raises(LedgerError):
            ledger.append("box", "t", **{**good, **bad})  # {}: no session number
    ledger.append("box", "t", n=1, **good)
    ledger.append("box", "t", n=1, **{**good, "kind": "judge"})
    with pytest.raises(LedgerError, match="kind"):
        Ledger(ledger.path).boxes()


def test_a_box_goes_through_every_state_in_order(tmp_path: Path) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    assert _states(Ledger(ledger.path), box) == ["recorded"]  # on disk before prepare
    assert fake.calls == []
    boxes.prepare(box, b"", given, {})
    assert boxes.run(box, ["agent"], 1.0).how == "exited"
    assert boxes.finish(box, 2**20).bundle
    assert _states(ledger, box)[-1] == "reaped"  # B3: the export comes back reaped
    boxes.destroy(box)
    assert _states(ledger, box) == LINE
    assert [verb for verb, _ in fake.calls] == ["prepare", "run", "export", "reap", "destroy"]
    assert boxes.open("t", 1, "build") == box  # the same slot, used again


def test_a_move_out_of_order_is_refused(tmp_path: Path) -> None:
    ledger, fake, boxes, _ = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    with pytest.raises(BoxFailed, match="recorded to running"):
        boxes.run(box, ["agent"], 1.0)
    with pytest.raises(BoxFailed):
        boxes.open("t", 1, "build")
    assert fake.calls == []


@pytest.mark.parametrize("fault", ["error", "oversize", "run", "wide-status"])
def test_a_backend_error_or_an_export_over_its_cap_fails_the_box(
    fault: str, tmp_path: Path
) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, b"", given, {})
    fake.broken = {"run"} if fault == "run" else set()
    with pytest.raises(BoxFailed):
        boxes.run(box, ["agent"], 1.0)
        fake.broken, fake.kind = ({"export"}, "honest") if fault == "error" else (set(), fault)
        boxes.finish(box, 2**20)
    assert _states(ledger, box)[-2:] == ["failed", "destroyed"]  # B4
    assert fake.present() == []
    _reaped_first(fake, box)  # nothing a failed box started outlives it


def test_a_box_that_cannot_be_destroyed_stays_failed_until_a_sweep_can(tmp_path: Path) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, b"", given, {})
    fake.broken = {"run", "destroy"}
    with pytest.raises(BoxFailed):
        boxes.run(box, ["agent"], 1.0)
    assert _states(ledger, box)[-1] == "failed"
    with pytest.raises(BoxFailed, match=box):
        Boxes(Ledger(ledger.path), fake, "clone", print).start()
    fake.broken = set()
    Boxes(Ledger(ledger.path), fake, "clone", print).start()
    assert Ledger(ledger.path).boxes()[box].state == "destroyed"
    assert fake.present() == []


def test_a_start_sweeps_every_box_left_behind_and_names_strays(tmp_path: Path) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    left = boxes.open("t", 1, "build")
    boxes.prepare(box := left, b"", given, {})
    stray = "env-" + "0" * 40
    fake.held[stray] = ""
    warned: list[str] = []
    Boxes(Ledger(ledger.path), fake, "clone", warned.append).start()
    assert _states(Ledger(ledger.path), box)[-2:] == ["failed", "destroyed"]
    assert fake.present() == []
    assert [line for line in warned if stray in line and "not named" in line]
    _reaped_first(fake, box, stray)


def test_a_start_names_a_box_the_ledger_destroyed_but_the_backend_still_holds(
    tmp_path: Path,
) -> None:
    ledger, fake, boxes, given = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, b"", given, {})
    fake.broken = {"run", "destroy"}
    with pytest.raises(BoxFailed):
        boxes.run(box, ["agent"], 1.0)
    ledger.append("box", "t", n=1, box=box, kind="build", state="destroyed")
    fake.broken, warned = set(), list[str]()
    Boxes(Ledger(ledger.path), fake, "clone", warned.append).start()
    assert [line for line in warned if box in line and "destroyed again" in line]
    assert fake.present() == []


def test_a_backend_that_cannot_list_its_boxes_stops_the_start(tmp_path: Path) -> None:
    ledger, fake, _, _ = _setup(tmp_path)
    fake.broken = {"present"}
    with pytest.raises(BoxFailed, match="cannot be listed"):
        Boxes(ledger, fake, "clone", print).start()


@pytest.mark.parametrize("isolated", [True, False])
def test_every_start_says_when_boxes_are_not_isolated(isolated: bool, tmp_path: Path) -> None:
    fake, warned = FakeBox(tmp_path), list[str]()
    fake.isolated = isolated
    Boxes(Ledger(tmp_path / "ledger.jsonl"), fake, "clone", warned.append).start()
    assert any("not isolated" in line for line in warned) is not isolated


@pytest.mark.parametrize("state", ["recorded", "running", "exported"])
def test_a_start_destroys_a_named_box_the_backend_no_longer_holds(
    state: str, tmp_path: Path
) -> None:
    ledger, fake, boxes, _ = _setup(tmp_path)
    box = boxes.open("t", 1, "build")
    for step in ("prepared", "running", "ended", "exported")[: LINE.index(state)]:
        ledger.append("box", "t", n=1, box=box, kind="build", state=step)
    Boxes(Ledger(ledger.path), fake, "clone", print).start()
    assert _states(Ledger(ledger.path), box)[-2:] == ["failed", "destroyed"]
    _reaped_first(fake, box)


def _plain(tmp: Path) -> tuple[Path, Plain, str, bytes]:
    """Return the owner's clone, a Plain backend in its common dir, its head and a bundle of it."""
    clone, _, given = owner(tmp)
    run(clone, "bundle", "create", "-q", str(tmp / "given.bundle"), "HEAD")
    plain = Plain(clone / ".git" / "devloop" / "run" / "boxes")
    return clone, plain, given, (tmp / "given.bundle").read_bytes()


def test_plain_runs_a_session_whose_work_comes_back_as_a_bundle(tmp_path: Path) -> None:
    clone, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {"prompt.md": b"do it\n"})
    folder = plain.folder(box)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    script = (
        'cp ../data/prompt.md got && printf %s "$HOME" > ../home-was && git add got'
        " && git -c user.name=a -c user.email=a@example.invalid commit -qm x && echo > loose"
    )
    assert plain.run(box, ["sh", "-c", script], 30.0).how == "exited"
    out = plain.export(box, 2**20)
    assert out.bundle and "?? loose" in out.status
    assert (folder / "home-was").read_text() == str(folder / "home")
    head = accept(clone / ".git", "t", 1, out.bundle, given, None, Caps(2**20, 2**20))
    assert run(clone, "show", f"{head}:got") == "do it"
    assert plain.present() == [box]
    plain.reap(box)
    plain.destroy(box)
    assert plain.present() == []


def test_plain_exports_nothing_when_the_session_made_no_commit(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    assert plain.run(box, ["sh", "-c", "exit 3"], 30.0) == Ran("exited", 3)
    assert plain.export(box, 2**20).bundle is None


def test_plain_stops_a_session_at_its_time_limit_and_reaps_its_group(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    began = time.monotonic()
    ran = plain.run(box, ["sh", "-c", "sleep 60 & echo $! > ../child; wait"], 1.0)
    assert ran.how == "timed_out"
    assert time.monotonic() - began < 30  # stopped at its limit, not when it chose to end
    plain.reap(box)
    child = int((plain.folder(box) / "child").read_text())
    _wait_gone(child)


def test_plain_destroys_a_box_whatever_the_session_left(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    folder, outside = plain.folder(box), tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    (folder / "link").symlink_to(outside)
    locked = folder / "work" / "locked"
    locked.write_text("x")
    if sys.platform == "darwin":  # chflags and ACLs are macOS's; Linux has neither here
        subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(locked)], check=True)
        subprocess.run(["/bin/chmod", "+a", "everyone deny delete_child", str(folder)], check=True)
        os.chflags(locked, stat.UF_IMMUTABLE)
    os.chmod(folder / "work", 0o500)
    os.chmod(folder, 0)  # the session locked its own box folder
    plain.destroy(box)
    assert not folder.exists()
    assert (outside / "keep").read_text() == "keep"


def _zombie(stat_line: str) -> bool:
    """Return whether a ``/proc/<pid>/stat`` line names a process that has exited.

    The state follows the last ``)``: the name in parentheses may hold one itself.
    """
    return stat_line.rpartition(")")[2].split()[:1] == ["Z"]


def _gone(pid: int) -> bool:
    """Return whether ``pid`` has stopped running: no such process, or a zombie.

    A killed process whose parent has not collected it (Linux, where pid 1 in a
    container may not) still answers ``kill(pid, 0)``.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.exists():
        try:
            return _zombie(stat_file.read_text(errors="replace"))
        except (FileNotFoundError, ProcessLookupError):
            return True  # collected between the two calls
    shown = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return shown.stdout.strip().startswith("Z")


def _wait_gone(pid: int) -> None:
    """Fail unless process ``pid`` stops running within five seconds."""
    for _ in range(500):
        if _gone(pid):
            return
        time.sleep(0.01)
    pytest.fail(f"process {pid} outlived its box")


def test_a_process_that_exited_but_was_not_collected_counts_as_gone() -> None:
    assert _zombie("4242 (sh) Z 1 4242 4242 0 -1")
    assert _zombie("4242 (odd) name) Z 1")
    assert not _zombie("4242 (sh) S 1 4242 4242 0 -1")
    child = subprocess.Popen(["true"])  # never waited on until the end: a zombie
    try:
        _wait_gone(child.pid)
        os.kill(child.pid, 0)  # it still answers, as an uncollected child does
    finally:
        child.wait()


def test_plain_gives_the_command_only_the_box_environment_and_no_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    monkeypatch.setenv("LOOP_SECRET", "x")
    script = "env > ../env-was; cat > ../stdin-was; [ -t 0 ] || echo no > ../tty-was"
    read, write = os.pipe()  # the loop's own input holds something the box must not read
    os.write(write, b"typed by the owner\n")
    os.close(write)
    saved = os.dup(0)
    os.dup2(read, 0)
    try:
        assert plain.run(box, ["sh", "-c", script], 30.0).how == "exited"
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read)
    folder = plain.folder(box)
    seen = dict(line.split("=", 1) for line in (folder / "env-was").read_text().splitlines())
    assert set(seen) - {"PWD", "SHLVL", "_", "OLDPWD"} == {"PATH", "LANG", "HOME", "TMPDIR"}
    assert seen["TMPDIR"] == str(folder / "tmp")
    assert (folder / "stdin-was").read_text() == ""
    assert (folder / "tty-was").read_text() == "no\n"


def test_plain_export_runs_no_command_the_box_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    marker = tmp_path / "ran"
    script = (
        f"git config filter.evil.clean 'touch {marker}; cat'"
        f" && git config filter.ev.il.process 'touch {marker}'"
        " && git config filter.ev.il.required true"
        f" && git config core.fsmonitor 'touch {marker}'"
        " && printf 'f filter=evil\\ng filter=ev.il\\n' > .git/info/attributes"
        " && echo 3 > f && echo new > g && touch -t 200001010000 f"  # same size: git must read it
    )
    assert plain.run(box, ["sh", "-c", script], 30.0).how == "exited"
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))  # the loop's, not the box's
    out = plain.export(box, 2**20)
    assert " M f" in out.status
    assert not marker.exists()


def test_plain_refuses_a_clone_whose_git_folder_points_elsewhere(tmp_path: Path) -> None:
    clone, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    work = plain.folder(box) / "work"
    shutil.rmtree(work / ".git")
    (work / ".git").write_text(f"gitdir: {clone / '.git'}\n")
    with pytest.raises(BoxError, match="not a folder of its own"):
        plain.export(box, 2**20)


def test_plain_refuses_a_work_folder_that_is_a_link_to_another_clone(tmp_path: Path) -> None:
    clone, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    work = plain.folder(box) / "work"
    work.rename(work.with_name("work.real"))
    work.symlink_to(clone)
    index = (clone / ".git" / "index").stat().st_mtime_ns
    with pytest.raises(BoxError, match="not a folder of its own"):
        plain.export(box, 2**20)
    assert (clone / ".git" / "index").stat().st_mtime_ns == index


def test_plain_export_runs_no_filter_a_submodule_set(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    marker = tmp_path / "ran"
    script = (
        "git init -q ../home/src && echo 2 > ../home/src/g && git -C ../home/src add g"
        " && git -C ../home/src -c user.name=a -c user.email=a@example.invalid commit -qm s"
        " && git -c protocol.file.allow=always submodule add -q ../home/src sub"
        " && git config submodule.sub.ignore none"  # beats diff.ignoreSubmodules, not the option
        " && git config -f .gitmodules submodule.sub.ignore none"
        f" && git -C sub config filter.s.clean 'touch {marker}; cat'"
        " && printf '* filter=s\\n' > .git/modules/sub/info/attributes"
        " && echo 3 > sub/g && touch -t 200001010000 sub/g"  # same size: git must read it
    )
    assert plain.run(box, ["sh", "-c", script], 30.0) == Ran("exited", 0)
    plain.export(box, 2**20)
    assert not marker.exists()


def test_plain_export_turns_off_a_filter_whose_name_holds_an_equals_sign(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    marker = tmp_path / "ran"
    script = (
        f"git config 'filter.a=b.clean' 'touch {marker}; cat'"
        " && printf '* filter=a=b\\n' > .git/info/attributes"
        " && echo 3 > f && touch -t 200001010000 f"  # same size: git must read it
    )
    assert plain.run(box, ["sh", "-c", script], 30.0) == Ran("exited", 0)
    plain.export(box, 2**20)
    assert not marker.exists()


def test_plain_forgets_a_timed_out_group_and_says_when_git_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    assert plain.run(box, ["sleep", "60"], 0.5).how == "timed_out"
    assert box not in plain._groups  # its pid is free: nothing may kill by it later
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    with pytest.raises(BoxError, match="git cannot run"):
        plain.prepare(box_id("clone", "t", 2, "build"), data, given, {})


def test_plain_export_reads_the_box_work_folder_whatever_core_worktree_says(
    tmp_path: Path,
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("x")
    assert plain.run(box, ["git", "config", "core.worktree", str(elsewhere)], 30.0).code == 0
    status = plain.export(box, 2**20).status
    assert "secret" not in status and "f" not in status  # the box's own tree is clean


@pytest.mark.skipif(sys.platform != "darwin", reason="flags and ACLs are macOS's")
def test_plain_destroys_an_immutable_file_with_acls_under_a_folder_that_denies_listing(
    tmp_path: Path,
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    script = (
        "mkdir -p d/e && touch d/e/x && chmod +a 'everyone deny delete' d/e/x"
        " && chflags uchg d/e/x && chmod +a 'everyone deny delete' d/e"
        " && chmod +a 'everyone deny list,search,delete_child' d"
    )
    chain = "/".join(f"c{n}" for n in range(6))  # six folders, locked from the bottom up
    script += f" && mkdir -p {chain} && touch {chain}/x && chflags uchg {chain}/x"
    for depth in range(6, 0, -1):
        part = "/".join(f"c{n}" for n in range(depth))
        script += f" && chmod +a 'everyone deny list,search,delete_child,delete' {part}"
        script += f" && chflags uchg {part}"
    assert plain.run(box, ["sh", "-c", script], 30.0) == Ran("exited", 0)
    plain.destroy(box)
    assert not plain.folder(box).exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="flags and ACLs are macOS's")
@pytest.mark.parametrize("taper", [(8, 6, 4, 2, 0), (4, 3, 2, 1, 0)])
def test_plain_destroys_a_locked_chain_whose_passes_reach_as_much_as_they_remove(
    taper: tuple[int, ...], tmp_path: Path
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    levels = ["/".join(f"d{n}" for n in range(depth + 1)) for depth in range(5)]
    steps = [f"mkdir -p {levels[-1]}"]
    for level, files in zip(levels, taper, strict=True):  # fewer at each level down
        for n in range(files):
            path = f"{level}/f{n}"
            steps.append(f"touch {path} && chmod +a 'everyone deny delete' {path}")
            steps.append(f"chflags uchg {path}")
    for level in reversed(levels):
        steps.append(f"chmod +a 'everyone deny list,search,delete_child,delete' {level}")
        steps.append(f"chflags uchg {level}")
    assert plain.run(box, ["sh", "-c", " && ".join(steps)], 60.0) == Ran("exited", 0)
    plain.destroy(box)  # a pass may reach as many new paths as the last one removed
    assert not plain.folder(box).exists()


def test_plain_destroys_a_box_whose_paths_go_while_it_walks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    gone = plain.folder(box) / "work" / "gone"
    gone.write_text("x")
    chmod = Path.chmod

    def vanish(path: Path, mode: int) -> None:
        """Lose ``gone`` the moment destroy reaches it, as a process in the box might."""
        if path == gone and path.exists():
            path.unlink()
            raise FileNotFoundError(2, "No such file or directory", str(path))
        chmod(path, mode)

    monkeypatch.setattr(Path, "chmod", vanish)
    plain.destroy(box)
    assert not plain.folder(box).exists()


def test_plain_gives_up_destroying_at_the_cap_on_a_tree_that_never_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    passes: list[int] = []

    def churn(folder: Path) -> frozenset[Path]:
        """Reach a different set on every pass, as a tree something keeps changing."""
        passes.append(1)
        assert len(passes) <= 1000, "destroy went past its cap"
        return frozenset({folder / str(len(passes) % 2)})

    def stuck(path: Path) -> None:
        """Remove nothing."""
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(box_module, "_unlock", churn)
    monkeypatch.setattr(shutil, "rmtree", stuck)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: None)  # each pass is quick
    with pytest.raises(BoxError, match="cannot be removed"):
        plain.destroy(box)
    assert len(passes) == 1000  # the cap, and no further
    monkeypatch.undo()
    plain.destroy(box)


def test_plain_stops_destroying_a_box_no_pass_can_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    passes: list[int] = []

    def stuck(path: Path) -> None:
        """Remove nothing, as a tree that never becomes removable."""
        passes.append(1)
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(shutil, "rmtree", stuck)
    with pytest.raises(BoxError, match="cannot be removed"):
        plain.destroy(box)
    assert len(passes) == 2  # the second pass reached what the first did, and stopped
    monkeypatch.undo()
    plain.destroy(box)


def test_plain_export_first_stops_what_the_box_left_running(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    assert plain.run(box, ["sh", "-c", "sleep 300 & echo $! > ../child"], 30.0).how == "exited"
    child = int((plain.folder(box) / "child").read_text())
    plain.export(box, 2**20)  # a process left in the group could change the settings
    _wait_gone(child)


def test_plain_destroys_a_file_or_a_link_left_in_a_box_place(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    plain.root.mkdir(parents=True)
    file, link = (
        plain.folder(box_id("c", "t", 1, "build")),
        plain.folder(box_id("c", "t", 2, "build")),
    )
    file.write_text("x")
    link.symlink_to(tmp_path)
    for box in (file.name, link.name):
        plain.destroy(box)
    assert plain.present() == []
    assert tmp_path.is_dir()
    link.symlink_to(tmp_path)
    plain.root.chmod(0o500)
    try:
        with pytest.raises(BoxError, match="cannot be removed"):
            plain.destroy(link.name)
    finally:
        plain.root.chmod(0o700)


@pytest.mark.skipif(sys.platform != "darwin", reason="ACLs are stripped on macOS only")
def test_plain_turns_a_slow_acl_strip_into_a_box_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})

    def slow(*args: object, **kwargs: object) -> None:
        """Run out of time."""
        raise subprocess.TimeoutExpired("chmod", 600)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(BoxError, match="cannot be removed"):
        plain.destroy(box)


def test_a_failed_plain_box_leaves_nothing_running_in_its_group(tmp_path: Path) -> None:
    clone, plain, given, data = _plain(tmp_path)
    boxes = Boxes(Ledger(tmp_path / "ledger.jsonl"), plain, "clone", print)
    box = boxes.open("t", 1, "build")
    boxes.prepare(box, data, given, {})
    script = (
        "sleep 300 & echo $! > ../../child; echo x > g && git add g"
        " && git -c user.name=a -c user.email=a@example.invalid commit -qm x"
    )
    assert boxes.run(box, ["sh", "-c", script], 30.0).how == "exited"
    child = int((plain.root / "child").read_text())
    with pytest.raises(BoxFailed):
        boxes.finish(box, 10)  # over the cap: the box fails
    _wait_gone(child)


@pytest.mark.parametrize("name", ["../x", "Build-1", "x" * 81])
def test_plain_refuses_a_name_that_is_not_a_box_id(name: str, tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    with pytest.raises(BoxError):
        plain.prepare(name, data, given, {})
    plain.root.mkdir(parents=True, exist_ok=True)
    (plain.root / name.replace("/", "_")).mkdir()
    with pytest.raises(BoxError, match="not a box"):
        plain.present()


def test_plain_turns_a_lost_box_or_a_slow_git_into_a_box_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    (plain.folder(box) / "given").unlink()
    with pytest.raises(BoxError, match="cannot be read"):
        plain.export(box, 2**20)
    (plain.folder(box) / "given").write_text(given)

    def slow(*args: object, **kwargs: object) -> None:
        """Run out of time."""
        raise subprocess.TimeoutExpired("git", 600)

    monkeypatch.setattr(subprocess, "run", slow)  # not used: git is read as it runs
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "git").write_text("#!/bin/sh\nexec sleep 30\n")
    (fake / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    monkeypatch.setattr(box_module, "_GIT_SECONDS", 0.5)
    began = time.monotonic()
    with pytest.raises(BoxError, match="took more than 0.5 s"):
        plain.export(box, 2**20)
    assert time.monotonic() - began < 10


def _fake_git(tmp: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    """Put a git that runs ``script`` first on the path."""
    folder = tmp / "fake-bin"
    folder.mkdir()
    (folder / "git").write_text(f"#!/bin/sh\n{script}\n")
    (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


def test_plain_bounds_a_git_that_leaves_a_process_holding_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    _fake_git(tmp_path, monkeypatch, "sleep 20 &\nexit 0")
    monkeypatch.setattr(box_module, "_GIT_SECONDS", 1.0)
    began = time.monotonic()
    with pytest.raises(BoxError, match="took more than"):
        plain.export(box, 2**20)
    assert time.monotonic() - began < 8  # the group is killed at the limit, not at 20 s


def test_plain_bounds_a_git_whose_descendant_leaves_its_group_holding_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    held = tmp_path / "held.pid"
    hold = f"import os,time; os.setsid(); open({str(held)!r}, 'w').write(str(os.getpid()))"
    hold += "; time.sleep(60)"  # out of git's group, holding its output
    script = f"{shlex.quote(sys.executable)} -I -c {shlex.quote(hold)} &\n"
    _fake_git(tmp_path, monkeypatch, f"{script}while [ ! -s {shlex.quote(str(held))} ]; do :; done")
    monkeypatch.setattr(box_module, "_GIT_SECONDS", 2.0)
    began = time.monotonic()
    try:
        with pytest.raises(BoxError, match="took more than"):
            plain.export(box, 2**20)
        assert time.monotonic() - began < 10  # the read stops at the limit, not at 60 s
    finally:
        with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError):
            os.kill(int(held.read_text()), signal.SIGKILL)


def test_plain_kills_git_in_the_calling_thread_before_it_reaps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, bool]] = []
    stop, wait = box_module._stop, subprocess.Popen.wait

    def stopped(child: subprocess.Popen[bytes]) -> None:
        """Record which thread kills git's group."""
        calls.append(("stop", threading.current_thread() is threading.main_thread()))
        stop(child)

    def waited(child: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        """Record which thread reaps git."""
        calls.append(("wait", threading.current_thread() is threading.main_thread()))
        return wait(child, timeout)

    _fake_git(tmp_path, monkeypatch, "exec sleep 30")
    monkeypatch.setattr(box_module, "_GIT_SECONDS", 0.5)
    monkeypatch.setattr(box_module, "_stop", stopped)
    monkeypatch.setattr(subprocess.Popen, "wait", waited)
    threads = threading.active_count()
    with pytest.raises(BoxError, match="took more than 0.5 s"):
        box_module._git(tmp_path, tmp_path, "status")
    assert calls[-2:] == [("stop", True), ("wait", True)]  # no pid is killed once reaped
    assert all(main for _, main in calls), calls  # no other thread can kill it late
    assert threading.active_count() == threads


def test_plain_does_not_call_a_git_killed_by_a_signal_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    _fake_git(tmp_path, monkeypatch, "kill -TERM $$")
    with pytest.raises(BoxError, match="failed in the box"):
        plain.export(box, 2**20)


def test_a_disk_error_inside_git_fails_the_box_and_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    ledger = Ledger(tmp_path / "ledger.jsonl")
    boxes = Boxes(ledger, plain, "clone", print)
    box = boxes.open("t", 1, "build")

    def full(*args: object, **kwargs: object) -> None:
        """Have no space left."""
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tempfile, "TemporaryFile", full)
    with pytest.raises(BoxFailed, match="No space left"):
        boxes.prepare(box, data, given, {})
    monkeypatch.undo()
    assert _states(Ledger(ledger.path), box)[-2:] == ["failed", "destroyed"]


def test_plain_reports_a_timeout_when_the_command_exits_as_the_wait_gives_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    wait = subprocess.Popen.wait

    def late(self: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        """Give up waiting only once the command has exited: its group is a zombie."""
        if timeout is None:
            return wait(self)
        time.sleep(0.5)
        raise subprocess.TimeoutExpired(self.args, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", late)
    assert plain.run(box, ["sh", "-c", "exit 0"], 30.0) == Ran("timed_out", None)
    assert box not in plain._groups  # waited on, so its pid may not be killed later


def test_plain_stops_reading_git_once_it_passes_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    loud = tmp_path / "bin"
    loud.mkdir()
    alarm = "exec perl -e 'alarm 20; exec @ARGV'"  # a kill that never comes ends it at 20 s
    script = f"#!/bin/sh\n{alarm} head -c {20 * box_module.MAX_STATUS} /dev/zero\n"
    (loud / "git").write_text(script)  # twenty times the cap, unless stopped
    (loud / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{loud}:{os.environ['PATH']}")
    began = time.monotonic()
    with pytest.raises(BoxError, match=f"more than {box_module.MAX_STATUS} bytes"):
        plain.export(box, 2**20)
    assert time.monotonic() - began < 10  # git was killed at the cap, not left to block


def test_plain_lets_git_exit_after_it_closes_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_git(tmp_path, monkeypatch, "printf ok\nexec 1>&-\nsleep 0.3\nexit 0")
    assert box_module._git(tmp_path, tmp_path, "status") == b"ok"


def test_plain_times_out_a_git_that_closes_its_output_but_does_not_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_git(tmp_path, monkeypatch, "exec 1>&-\nexec sleep 30")
    monkeypatch.setattr(box_module, "_GIT_SECONDS", 0.5)
    began = time.monotonic()
    with pytest.raises(BoxError, match="took more than 0.5 s"):
        box_module._git(tmp_path, tmp_path, "status")
    assert time.monotonic() - began < 10


def test_plain_makes_a_relative_root_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone, _, given, data = _plain(tmp_path)
    monkeypatch.chdir(clone)
    plain = Plain(Path(".git/devloop/run/boxes"))
    assert plain.root.is_absolute()
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    script = (
        'printf %s "$HOME" > ../home-was && echo x > g && git add g'
        " && git -c user.name=a -c user.email=a@example.invalid commit -qm x"
    )
    assert plain.run(box, ["sh", "-c", script], 30.0) == Ran("exited", 0)
    out = plain.export(box, 2**20)
    assert out.bundle
    assert (plain.folder(box) / "home-was").read_text() == str(plain.folder(box) / "home")


def test_plain_keeps_data_files_to_plain_names_and_gives_no_remote(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    with pytest.raises(BoxError, match="plain file name"):
        plain.prepare(box_id("clone", "t", 1, "build"), data, given, {"../x": b""})
    box = box_id("clone", "t", 2, "build")
    plain.prepare(box, data, given, {"prompt.md": b""})
    assert run(plain.folder(box) / "work", "remote") == ""


def test_plain_reap_kills_what_an_exited_command_left_in_its_group(tmp_path: Path) -> None:
    _, plain, given, data = _plain(tmp_path)
    box = box_id("clone", "t", 1, "build")
    plain.prepare(box, data, given, {})
    assert plain.run(box, ["sh", "-c", "sleep 60 & echo $! > ../child"], 30.0).how == "exited"
    child = int((plain.folder(box) / "child").read_text())
    os.kill(child, 0)  # still there after its command exited
    plain.reap(box)
    _wait_gone(child)
