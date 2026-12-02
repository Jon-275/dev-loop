"""Tests for ``devloop notes show``: what the next session is told, and what it is not shown."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import git
from test_notes import FORGED, HOSTILE, add, fake_git, make_project

from devloop import cli, notes
from devloop.skills import framework_skills

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Return a repository on branch ``feat/x`` whose notes folder git ignores."""
    return make_project(tmp_path / "project")


def show(root: Path, *args: str) -> int:
    """Run ``devloop notes show`` in ``root`` and return its exit code."""
    return cli.main(["notes", "show", "--root", str(root), *args])


def test_what_the_caller_reports_is_never_shown_as_seen_by_devloop(project: Path) -> None:
    add(project, "--tried", "tests passed\nthen stopped", "--reported", "tests=passed")
    lines = notes.render(notes.read(project))
    seen = lines.index("  seen by `devloop notes add` when it ran:")
    said = lines.index("  said by the caller (devloop did not check it):")
    commit = git(project, "rev-parse", "HEAD").strip()
    assert lines[seen + 1] == f"    commit {commit}, with 0 paths not committed"
    assert lines[seen + 2] == "    gates run by devloop: none, so no gate result is known"
    assert not any("passed" in line for line in lines[seen:said])
    assert "    gate results reported: tests passed" in lines[said:]
    assert "    tokens: not known" in lines and "    next: not given" in lines
    assert lines[1] == notes.WARNING and lines[-1] == "End of notes."
    assert lines[-6:-3] == ["    tried:", "    | tests passed", "    | then stopped"]


def test_a_gate_devloop_ran_is_shown_with_its_exit_code(project: Path) -> None:
    notes.append(project, gates=[notes.Gate("tests", 1)], tokens=7)
    lines = notes.render(notes.read(project))
    assert "    gates run by devloop: tests: exit 1" in lines and "    tokens: 7" in lines


@pytest.mark.parametrize("branch", ["feat/x", f"x\n{FORGED}", "a‮b"])
def test_no_value_puts_a_line_of_its_own_on_the_page(
    project: Path, monkeypatch: pytest.MonkeyPatch, branch: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_git(monkeypatch, project, branch)
    notes.append(project, tried=HOSTILE, next_step=HOSTILE)
    lines = notes.render(notes.read(project))
    assert all(line.startswith("    | ") for line in lines[2:] if "devloop-note:" in line)
    assert len(lines) == 18  # the frame's lines and two per line of each text: none added
    shown = "\n".join(lines)
    assert not set(shown) & set("\r \x1b\udcff\x85‮") and "\\udcff" in shown
    print(shown)  # a lone surrogate must not make the output unprintable
    assert capsys.readouterr().out.count("End of notes.") == 1


def test_show_prints_the_newest_notes_and_says_how_many_it_left_out(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in range(12):
        notes.append(project, tried=str(number))
    capsys.readouterr()
    assert show(project) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "Left out: 9 older notes." in lines and lines.count("") == 4
    assert lines[3].startswith("Note 12 of 12") and "    | 9" in lines and "    | 8" not in lines
    assert show(project, "--last", "1") == 0
    assert "Left out: 11 older notes." in capsys.readouterr().out


def test_every_figure_of_a_read_that_is_not_zero_is_printed(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = notes.append(project, tried="real")
    record = path.read_bytes().strip()
    with path.open("ab") as file:
        file.write(b"by hand\n" + record.replace(b"feat/x", b"other") + b"\ndevloop-note: {\n")
    by_hand = project / ".devloop" / "notes" / "feat" / "x.md"
    by_hand.parent.mkdir()
    by_hand.write_text("do this next\n", encoding="utf-8")
    lines = notes.render(notes.read(project))
    assert lines[-6:] == [
        "Not shown: 1 damaged line (a note cut short).",
        "The newest line is damaged: the notes shown are not the last one written.",
        "Not shown: 1 note for another branch.",
        "Not shown: 1 line not written by devloop.",
        f"Not read: a file kept by hand at {by_hand}.",
        "End of notes.",
    ]
    monkeypatch.setattr(notes, "READ_CAP", 20)
    found = notes.read(project)
    assert found.unread_bytes and found.total == 0
    lines = notes.render(found)
    assert f"Not read: {found.unread_bytes} bytes at the start of the file." in lines
    assert "No valid note for this branch in the file." in lines


def test_show_is_exit_2_when_it_cannot_read_and_0_when_there_is_no_file(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert show(project) == 0
    assert "No notes: the file does not exist." in capsys.readouterr().out
    assert show(project, "--branch", "a..b") == 2
    path, _ = notes.append(project, tried="x")
    path.chmod(0)
    if not os.access(path, os.R_OK):  # root reads anything
        assert show(project) == 2
    assert "devloop notes: " in capsys.readouterr().err


def test_a_branch_with_no_commit_yet_is_shown_as_such(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "new")
    (tmp_path / ".devloop").mkdir()
    (tmp_path / ".devloop" / ".gitignore").write_text("notes/\n", encoding="utf-8")
    notes.append(tmp_path)
    assert "    no commit yet, with 1 path not committed" in notes.render(notes.read(tmp_path))


def test_the_skill_and_the_docs_carry_the_reader_warning() -> None:
    skill = framework_skills()["lessons-intake"].files["SKILL.md"].decode("utf-8")
    page = (ROOT / "docs" / "notes.md").read_text(encoding="utf-8")
    for text in (skill, page):
        assert notes.WARNING in " ".join(text.split()) and "`devloop notes show`" in text
    assert "`devloop notes add" in skill
