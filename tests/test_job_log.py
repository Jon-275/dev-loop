"""A GitHub workflow command is one line, whatever text it carries."""

from __future__ import annotations

from pathlib import Path

import pytest

from devloop import job_log
from devloop.cli import main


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
