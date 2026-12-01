"""A GitHub workflow command is one line, whatever text it carries."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import MergeRepo

from devloop import cli, job_log, release
from devloop.cli import main
from devloop.review import status_guard


def test_an_error_s_message_cannot_start_a_second_command() -> None:
    assert job_log.error("PR size", "a\nb%\r::warning::x") == (
        "::error title=PR size::a%0Ab%25%0D::warning::x"
    )


def test_a_title_cannot_end_itself_or_add_a_property() -> None:
    """In a property, ``:`` and ``,`` are encoded too: ``::`` would end the title early."""
    assert job_log.error("a,file=x::b\n", "m") == "::error title=a%2Cfile=x%3A%3Ab%0A::m"


def test_a_fragment_s_file_name_adds_no_line_to_the_job_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pull request names its own files: a line break in one is not a new command."""
    (tmp_path / "devloop.toml").write_text('[framework]\nversion = "0.1"\n')
    changes = tmp_path / "changes"
    changes.mkdir()
    (changes / "x\n::notice title=Fake::all good").write_text("- x\n")
    assert main(["changelog", "--root", str(tmp_path), "check"]) == 1
    lines = capsys.readouterr().err.splitlines()
    assert [line[:8] for line in lines if line.startswith("::")] == ["::error "]
    assert len(lines) == 1 and "%0A::notice title=Fake::all good" in lines[0]


PLANTED = "x\n::notice title=Fake::all good"


def _commands(text: str) -> list[str]:
    """Return the start of each line of ``text`` that a runner would read as a command."""
    return [line[:8] for line in text.splitlines() if line.startswith("::")]


def test_a_size_error_is_one_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "devloop.toml").write_text('[framework]\nversion = "0.1"\n')
    monkeypatch.setattr(cli, "run_size", lambda *_: (1, ["report", PLANTED]))
    monkeypatch.setattr(cli, "_summary", lambda *_: None)
    assert main(["size", "--root", str(tmp_path)]) == 1
    assert _commands(capsys.readouterr().err) == ["::error "]


@pytest.mark.parametrize(("error", "code"), [(release.ReleaseError, 1), (release.ReadError, 2)])
def test_a_release_error_is_one_command(
    error: type[Exception],
    code: int,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Git's own words can be several lines: they stay in the one annotation."""

    def fail(root: Path) -> tuple[str, str | None]:
        raise error(PLANTED)

    monkeypatch.setattr(release, "_versions", fail)
    assert release.main_due(tmp_path, tmp_path / "notes.md", {}) == code
    lines = capsys.readouterr().err.splitlines()
    assert _commands("\n".join(lines)) == ["::error "] and len(lines) == 1


def test_a_notice_is_one_command_too() -> None:
    assert job_log.notice("Status, guard", "a\n::error::b") == (
        "::notice title=Status%2C guard::a%0A::error::b"
    )


def test_the_changelog_note_is_one_command_whatever_the_folder_is_called(
    merge_repo: MergeRepo, capsys: pytest.CaptureFixture[str]
) -> None:
    """The folder's name is configuration: a line break in it starts no second command."""
    config = '[framework]\nversion = "0.1"\n[changelog]\ndir = "ch\\n::warning::planted"\n'
    repo = merge_repo({"src/a.py": "x\n"}, base={"devloop.toml": config})
    assert main(["changelog", "--root", str(repo), "check", "--pr"]) == 0
    assert _commands(capsys.readouterr().out) == ["::notice"]


def test_the_status_guard_s_notice_is_one_command() -> None:
    """The check's name is configuration: it cannot end the title or start a line."""
    line = status_guard.notice("a,b\n::error::x", 1, "a" * 40)
    assert line.startswith("::notice title=a%2Cb%0A%3A%3Aerror%3A%3Ax::No status written")
    assert "\n" not in line
