"""``replace_file`` leaves each file whole: its old bytes or its new ones, never a prefix."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

import pytest
from fsize_helpers import run_limited

from devloop import atomic


def _temps(folder: Path) -> list[Path]:
    """Return the helper's temporary files left in ``folder``."""
    return list(folder.glob(".*.tmp"))


def _mode(path: Path) -> int:
    """Return the permission bits of ``path``."""
    return stat.S_IMODE(path.stat().st_mode)


def test_a_write_that_fails_part_way_leaves_the_old_bytes(tmp_path: Path) -> None:
    target = tmp_path / "store.json"
    target.write_text("old\n", encoding="utf-8")
    done = run_limited(
        "from pathlib import Path\nfrom devloop.atomic import replace_file\n"
        "limit(100)\nreplace_file(Path('store.json'), 'x' * 1000)\n",
        tmp_path,
    )
    assert done.returncode != 0 and "File too large" in done.stderr
    assert target.read_text(encoding="utf-8") == "old\n"
    assert not _temps(tmp_path)


def test_an_interrupt_before_the_rename_keeps_the_old_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "store.json"
    target.write_text("old\n", encoding="utf-8")

    def interrupt(*args: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        atomic.replace_file(target, "new\n")
    monkeypatch.undo()
    assert target.read_text(encoding="utf-8") == "old\n"
    assert not _temps(tmp_path)


def test_the_new_bytes_are_written_exactly(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    atomic.replace_file(target, "a\r\nbé\n")
    assert target.read_bytes() == "a\r\nbé\n".encode()
    atomic.replace_file(target, b"\x00\xff")
    assert target.read_bytes() == b"\x00\xff"


@pytest.mark.parametrize("mode", [0o640, 0o755])
def test_an_existing_file_keeps_its_mode(tmp_path: Path, mode: int) -> None:
    target = tmp_path / "f.txt"
    target.write_text("old", encoding="utf-8")
    target.chmod(mode)
    atomic.replace_file(target, "new")
    assert _mode(target) == mode and target.read_text(encoding="utf-8") == "new"


def test_a_new_file_gets_the_mode_write_text_gives(tmp_path: Path) -> None:
    (tmp_path / "plain").write_text("x", encoding="utf-8")
    atomic.replace_file(tmp_path / "new", "x")
    assert _mode(tmp_path / "new") == _mode(tmp_path / "plain")


def test_the_file_and_then_its_folder_are_flushed_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flushed: list[str] = []
    real = os.fsync

    def spy(handle: int) -> None:
        flushed.append("folder" if stat.S_ISDIR(os.fstat(handle).st_mode) else "file")
        real(handle)

    monkeypatch.setattr(os, "fsync", spy)
    atomic.replace_file(tmp_path / "f.txt", "x")
    assert flushed == ["file", "folder"]


def test_a_given_mode_is_set_before_the_file_has_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "hook"
    seen: list[tuple[int, Path, bytes]] = []
    real = os.replace

    def spy(src: str, dst: str) -> None:
        seen.append((_mode(Path(src)), Path(src).parent, Path(src).read_bytes()))
        real(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    atomic.replace_file(target, "#!/bin/sh\n", mode=0o755)
    assert seen == [(0o755, tmp_path, b"#!/bin/sh\n")]
    assert _mode(target) == 0o755


def test_a_link_is_written_through_and_stays_a_link(tmp_path: Path) -> None:
    real, link = tmp_path / "real.txt", tmp_path / "link.txt"
    real.write_text("old", encoding="utf-8")
    link.symlink_to(real)
    atomic.replace_file(link, "new")
    assert link.is_symlink() and real.read_text(encoding="utf-8") == "new"
    dangling, named = tmp_path / "dangling", tmp_path / "named.txt"
    dangling.symlink_to(named)
    atomic.replace_file(dangling, "made")
    assert dangling.is_symlink() and named.read_text(encoding="utf-8") == "made"


def test_a_link_loop_raises_and_is_left_alone(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.symlink_to(b)
    b.symlink_to(a)
    with pytest.raises(OSError):
        atomic.replace_file(a, "x")
    assert a.is_symlink() and b.is_symlink() and os.readlink(a) == str(b)
    assert not _temps(tmp_path)


def test_a_link_planted_at_the_temp_name_is_never_written_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, victim = tmp_path / "store.json", tmp_path / "victim"
    target.write_text("old", encoding="utf-8")
    victim.write_text("victim", encoding="utf-8")
    monkeypatch.setattr(secrets, "token_hex", lambda n: "0" * (2 * n))
    (tmp_path / f".store.json.{'0' * 16}.tmp").symlink_to(victim)
    with pytest.raises(FileExistsError):
        atomic.replace_file(target, "new")
    assert victim.read_text(encoding="utf-8") == "victim"
    assert target.read_text(encoding="utf-8") == "old"


@pytest.mark.parametrize("name", ["n" * 255, "\U0001f600" * 63])
def test_a_longest_name_is_replaced(tmp_path: Path, name: str) -> None:
    target = tmp_path / name
    target.write_text("old", encoding="utf-8")
    atomic.replace_file(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert not _temps(tmp_path)
    assert len(os.fsencode(atomic._temp_name(name))) <= 255  # macOS counts characters
