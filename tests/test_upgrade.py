"""``devloop upgrade``: every pin moves to the installed release together, or nothing moves."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from upgrade_helpers import (
    CALLERS,
    MAJOR,
    MINOR,
    NEW,
    NUMBER,
    OLD,
    OLDER,
    _hand,
    _mine,
    _old,
    _tree,
)

import devloop.init as init_module
import devloop.upgrade as upgrade_module
from devloop import __version__, sync
from devloop.cli import main
from devloop.config import load_config
from devloop.doctor import diagnose
from devloop.init import Request, caller_path, init_callers, render
from devloop.pins import problems
from devloop.repin import Refused
from devloop.upgrade import Plan, plan
from devloop.upgrade import upgrade as run_upgrade


def upgrade(root: Path, ref: str | None, dry_run: bool) -> Plan:
    """Run the upgrade, keeping what it would print."""
    return run_upgrade(root, ref, dry_run, lambda done, synced: None)


def _upgraded(root: Path) -> dict[str, bytes | str]:
    upgrade(root, NEW, dry_run=False)
    return _tree(root)


def test_an_upgrade_moves_every_pin_and_keeps_every_other_byte(tmp_path: Path) -> None:
    root = _old(tmp_path)
    before = (root / "devloop.toml").read_text("utf-8")
    done = upgrade(root, NEW, dry_run=False)
    assert (done.old, done.new, done.ref) == (OLDER, MINOR, NEW)
    after = (root / "devloop.toml").read_text("utf-8")
    assert after == before.replace(f'"{OLDER}"  # pin', f'"{MINOR}"  # pin')
    assert load_config(root / "devloop.toml").framework.version == MINOR
    assert problems(root, MINOR) == []
    for name in CALLERS:
        text = (root / caller_path(name)).read_text("utf-8")
        assert OLD not in text and NEW in text
    assert diagnose(root) == []
    assert upgrade(root, NEW, dry_run=False).files == {}  # a second run has nothing to do


def test_a_dry_run_writes_nothing(tmp_path: Path) -> None:
    root = _old(tmp_path)
    before = _tree(root)
    done = upgrade(root, NEW, dry_run=True)
    assert _tree(root) == before
    assert set(done.files) == {caller_path(n) for n in CALLERS} and done.config is not None


def test_a_run_stopped_at_any_write_is_finished_by_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run stopped before any one write is finished by running it again.

    Stopped before a caller, one of sync's files or the config, then run again, the tree
    is byte for byte what one uninterrupted run leaves, and the second run still prints
    the steps and exits 3: the steps are never lost with the stop.
    """
    real: Callable[[Path, str, bytes], None] = sync._write
    writes: list[str] = []
    fail_at = [-1]

    def stopping(where: Path, rel: str, data: bytes) -> None:
        if len(writes) == fail_at[0]:
            raise KeyboardInterrupt
        writes.append(rel)
        real(where, rel, data)

    monkeypatch.setattr(upgrade_module, "_write", stopping)
    monkeypatch.setattr(sync, "_write", stopping)
    clean = _hand(_old(tmp_path / "clean"))
    writes.clear()
    expected = _upgraded(clean)
    total = len(writes)
    assert total > len(CALLERS)  # the callers and the config, then sync's files if any
    for number in range(total):
        root = _hand(_old(tmp_path / f"stopped-{number}"))
        writes.clear()
        fail_at[0] = number
        with pytest.raises(KeyboardInterrupt):
            upgrade(root, NEW, dry_run=False)
        fail_at[0] = -1
        capsys.readouterr()
        assert main(["upgrade", "--root", str(root), "--ref", NEW]) == 3, number
        assert f"## From {OLDER} to {MINOR}" in capsys.readouterr().out, number
        assert _tree(root) == expected, number
        assert diagnose(root) == []


def test_a_downgrade_refuses(tmp_path: Path) -> None:
    root = _old(tmp_path, version=f"{MAJOR}.{NUMBER + 1}")
    with pytest.raises(Refused, match="newer"):
        upgrade(root, NEW, dry_run=True)


def test_without_a_ref_it_cannot_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _old(tmp_path)
    before = _tree(root)
    assert main(["upgrade", "--root", str(root)]) == 2
    assert "--ref" in capsys.readouterr().err and _tree(root) == before


def test_the_sections_between_the_versions_are_printed_and_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _old(tmp_path)
    assert main(["upgrade", "--root", str(root), "--ref", NEW]) == 3
    out = capsys.readouterr().out
    assert f"## From {OLDER} to {MINOR}" in out and "not judged" in out


def test_the_dry_run_prints_the_plan_and_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _old(tmp_path)
    assert main(["upgrade", "--root", str(root), "--ref", NEW, "--dry-run"]) == 0
    assert "would write devloop.toml" in capsys.readouterr().out


def test_a_sync_refusal_is_found_before_anything_is_written(tmp_path: Path) -> None:
    root = _old(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    skills = root / ".claude" / "skills"
    if skills.is_dir():
        import shutil

        shutil.rmtree(skills)
    skills.symlink_to(outside)
    before = _tree(root)
    with pytest.raises(sync.SyncError):
        plan(root, NEW)
    assert _tree(root) == before


def test_a_version_bumped_by_hand_still_moves_the_callers_and_judges_no_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Callers at a commit, version already new: which steps apply is not known."""
    root = _old(tmp_path, version=MINOR)
    assert main(["upgrade", "--root", str(root), "--ref", NEW]) == 3
    out = capsys.readouterr().out
    assert "not judged: the callers move from a commit" in out
    assert all(NEW in (root / caller_path(n)).read_text("utf-8") for n in CALLERS)


def test_a_version_bumped_by_hand_takes_the_old_release_from_a_tag(tmp_path: Path) -> None:
    root = _old(tmp_path, version=MINOR)
    for name in CALLERS:
        (root / caller_path(name)).unlink()
    (root / ".github/workflows/mine.yml").write_text(_mine(f"v{OLDER}.0"), "utf-8")
    done = upgrade(root, NEW, dry_run=True)
    assert done.old == OLDER and done.sections


def test_a_ref_that_is_not_a_pin_refuses_before_any_write(tmp_path: Path) -> None:
    root = _hand(_old(tmp_path))
    for name in CALLERS:
        (root / caller_path(name)).unlink()
    before = _tree(root)
    with pytest.raises(Refused, match="not a 40-character commit"):
        upgrade(root, "main", dry_run=False)
    assert _tree(root) == before


def test_a_problem_left_in_the_moved_tree_refuses_before_any_write(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / ".github/workflows/mine.yml").write_text(_mine(NEW, install="."), "utf-8")
    before = _tree(root)
    with pytest.raises(Refused, match="would still differ"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_a_tag_newer_than_the_installed_release_is_a_downgrade(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / ".github/workflows/mine.yml").write_text(_mine(f"v{MINOR}.999"), "utf-8")
    before = _tree(root)
    with pytest.raises(Refused, match="downgrade"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_a_heading_not_placed_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _old(tmp_path)
    monkeypatch.setattr(upgrade_module, "notes_text", lambda: "## From some day to now\n")
    assert main(["upgrade", "--root", str(root), "--ref", NEW]) == 3
    assert "not judged: the heading '## From some day to now'" in capsys.readouterr().out


def test_a_caller_init_rewrites_while_upgrade_waits_for_the_lock_keeps_its_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan is made again under the lock, so a reviewer added meanwhile is kept."""
    root = _old(tmp_path)
    real = sync._locked
    calls = [0]

    @contextmanager
    def other_first(where: Path) -> Iterator[None]:
        calls[0] += 1
        if calls[0] == 1:  # another command, between the first plan and the lock
            keys = (("gemini", "GEMINI_API_KEY"), ("claude", "CLAUDE_KEY"))
            init_callers(where, Request(("reviews",), OLD, None, keys))
        with real(where):
            yield

    monkeypatch.setattr(upgrade_module, "_locked", other_first)
    upgrade(root, NEW, dry_run=False)
    seal = (root / caller_path("reviews")).read_text("utf-8").splitlines()[0]
    assert "claude:CLAUDE_KEY" in seal and NEW in seal


def test_an_install_from_a_commit_is_noted_as_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(init_module, "installed_commit", lambda: NEW)
    done = upgrade(_old(tmp_path), None, dry_run=True)
    assert done.ref == NEW and any("is not checked" in note for note in done.notes)


def test_a_wheel_pin_already_at_the_new_release_is_left_alone(tmp_path: Path) -> None:
    root = _old(tmp_path)
    pin = f"dev-loop=={__version__} --hash=sha256:{'c' * 64}"
    mine = root / ".github/workflows/mine.yml"
    mine.write_text(_mine(NEW, "review.yml", pin), "utf-8")
    text = mine.read_bytes()
    upgrade(root, NEW, dry_run=False)
    assert mine.read_bytes() == text


def test_a_run_stopped_before_it_printed_the_steps_prints_them_next_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The version is written after the steps are printed, never before."""
    root = _old(tmp_path)

    def stopped(done: Plan, synced: list[str]) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_upgrade(root, NEW, False, stopped)
    assert load_config(root / "devloop.toml").framework.version == OLDER
    assert main(["upgrade", "--root", str(root), "--ref", NEW]) == 3
    assert f"## From {OLDER} to {MINOR}" in capsys.readouterr().out


def test_a_tag_newer_than_a_tag_target_is_a_downgrade_even_below_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Installed x.y.5, target vx.y.0, a workflow at vx.y.3: moving it back is refused."""
    monkeypatch.setattr(upgrade_module, "__version__", f"{MINOR}.5")
    root = _old(tmp_path)
    for name in CALLERS:
        (root / caller_path(name)).unlink()
    (root / ".github/workflows/mine.yml").write_text(_mine(f"v{MINOR}.3"), "utf-8")
    before = _tree(root)
    with pytest.raises(Refused, match="downgrade"):
        upgrade(root, f"v{MINOR}.0", dry_run=False)
    assert _tree(root) == before


def _steps_survive_every_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    make: Callable[[Path], Path],
) -> list[str]:
    """Stop a run before each write and in its report; return the writes of a full run.

    Each time the next run prints the steps (exit 3) and leaves an uninterrupted run's tree.
    """
    real: Callable[[Path, str, bytes], None] = sync._write
    writes: list[str] = []
    fail_at = [-1]

    def stopping(where: Path, rel: str, data: bytes) -> None:
        if len(writes) == fail_at[0]:
            raise KeyboardInterrupt
        writes.append(rel)
        real(where, rel, data)

    def stopped(done: Plan, synced: list[str]) -> None:  # after every write but the last
        raise KeyboardInterrupt

    monkeypatch.setattr(upgrade_module, "_write", stopping)
    monkeypatch.setattr(sync, "_write", stopping)
    clean = make(tmp_path / "clean")
    writes.clear()
    expected = _upgraded(clean)
    done = list(writes)
    for number in [*range(len(done)), -1]:
        root = make(tmp_path / f"stopped-{number}")
        writes.clear()
        fail_at[0] = number
        with pytest.raises(KeyboardInterrupt):
            run_upgrade(root, NEW, False, stopped if number == -1 else lambda d, s: None)
        fail_at[0] = -1
        capsys.readouterr()
        assert main(["upgrade", "--root", str(root), "--ref", NEW]) == 3, number
        assert f"## From {OLDER} to {MINOR}" in capsys.readouterr().out, number
        assert _tree(root) == expected and not (root / ".devloop/upgrade.json").exists()
    return done


def test_a_bumped_version_keeps_its_steps_across_a_stop_at_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only the moving tag knew the old release: a record of it outlives a stop."""

    def bumped(where: Path) -> Path:
        root = _old(where, version=MINOR)
        for name in CALLERS:
            (root / caller_path(name)).unlink()
        (root / ".github/workflows/mine.yml").write_text(_mine(f"v{OLDER}.0"), "utf-8")
        return root

    assert len(_steps_survive_every_stop(tmp_path, monkeypatch, capsys, bumped)) >= 2


def test_a_workflows_folder_reached_through_a_link_is_refused(tmp_path: Path) -> None:
    root = _old(tmp_path / "project")
    outside = tmp_path / "outside"
    (root / ".github").rename(outside)
    (root / ".github").symlink_to(outside)
    before = _tree(outside)
    with pytest.raises(Refused, match="upgrade writes no workflow through it"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(outside) == before


def test_a_record_that_names_no_release_leaves_the_steps_not_judged(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / ".devloop/upgrade.json").write_text('{"old": "latest"}', "utf-8")
    done = upgrade(root, NEW, dry_run=True)
    assert done.old is None and done.not_judged


def test_a_record_wins_over_commits_that_hide_the_old_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tag and a commit caller, the version already new, a stop between the two."""

    def mixed(where: Path) -> Path:
        root = _old(where, version=MINOR)
        for name in CALLERS:
            (root / caller_path(name)).unlink()
        (root / caller_path("base")).write_bytes(render("base", f"v{OLDER}.0"))
        (root / caller_path("size")).write_bytes(render("size", OLD))
        return root

    done = _steps_survive_every_stop(tmp_path, monkeypatch, capsys, mixed)
    assert done[:3] == [".devloop/upgrade.json", caller_path("base"), caller_path("size")]


def _record(root: Path, **fields: object) -> None:
    (root / ".devloop/upgrade.json").write_text(json.dumps(fields), "utf-8")


@pytest.mark.parametrize(
    "fields",
    [
        {"old": MINOR, "ref": NEW, "from": ["c" * 40]},  # moved from refs no longer named
        {"old": MINOR, "ref": "d" * 40, "from": [OLD]},  # another run's target
        {"old": MINOR, "ref": NEW},  # names no refs it moved from
    ],
)
def test_a_stale_record_never_turns_not_judged_into_done(
    tmp_path: Path, fields: dict[str, object]
) -> None:
    """Version set by hand, callers at an old commit: only a record of this run counts."""
    root = _old(tmp_path, version=MINOR)
    _record(root, **fields)
    done = upgrade(root, NEW, dry_run=True)
    assert done.old is None and done.not_judged and not done.sections


def test_a_record_of_this_run_gives_the_old_release(tmp_path: Path) -> None:
    root = _old(tmp_path, version=MINOR)
    _record(root, old=OLDER, ref=NEW, **{"from": [OLD]})
    assert upgrade(root, NEW, dry_run=True).old == OLDER


def test_pins_that_prove_an_older_release_than_the_record_win(tmp_path: Path) -> None:
    root = _old(tmp_path, version=MINOR)
    for name in CALLERS:
        (root / caller_path(name)).unlink()
    older = f"{MAJOR}.{NUMBER - 2}" if NUMBER >= 2 else "0.0"
    (root / ".github/workflows/mine.yml").write_text(_mine(f"v{older}.0"), "utf-8")
    _record(root, old=OLDER, ref=NEW, **{"from": [f"v{older}.0"]})
    assert upgrade(root, NEW, dry_run=True).old == older


def test_a_record_left_by_a_stop_is_never_committed(tmp_path: Path) -> None:
    """Sync's .devloop/.gitignore names the record, so git ignores it."""
    root = _old(tmp_path)
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    record = root / upgrade_module.RECORD
    record.write_text("{}", "utf-8")
    ignored = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", upgrade_module.RECORD], check=False
    )
    assert ignored.returncode == 0


def test_a_second_upgrade_cannot_run_inside_the_first(tmp_path: Path) -> None:
    """The lock is held through the last write: an overlapping run is refused, never mixed."""
    root = _old(tmp_path)
    inner: list[BaseException] = []

    def overlap(done: Plan, synced: list[str]) -> None:  # between the callers and the version
        try:
            upgrade(root, "c" * 40, dry_run=False)
        except sync.SyncError as error:
            inner.append(error)

    run_upgrade(root, NEW, False, overlap)
    assert inner and "another devloop sync is running" in str(inner[0])
    assert problems(root, MINOR) == [] and diagnose(root) == []


def test_the_record_is_ignored_before_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project made by an older release, stopped at its first workflow: never committed."""
    root = _old(tmp_path)
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    (root / ".devloop/.gitignore").write_text("notes/\ntmp/\nsync.lock\n", "utf-8")
    real = sync._write

    def stopping(where: Path, rel: str, data: bytes) -> None:
        if rel.startswith(".github/"):
            raise KeyboardInterrupt
        real(where, rel, data)

    monkeypatch.setattr(upgrade_module, "_write", stopping)
    with pytest.raises(KeyboardInterrupt):
        upgrade(root, NEW, dry_run=False)
    assert (root / upgrade_module.RECORD).is_file()
    check = ["git", "-C", str(root), "check-ignore", "-q", upgrade_module.RECORD]
    assert subprocess.run(check, check=False).returncode == 0
