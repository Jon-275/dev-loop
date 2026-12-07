"""The upgrading notes: every section placed by version, and the file always found."""

from __future__ import annotations

from pathlib import Path

from devloop.upgrade_notes import notes_text, sections


def test_sections_are_chosen_by_both_ends() -> None:
    text = "# U\n\n## From 0.1 to 0.2\n\na\n\n## From 0.2 to 0.3\n\nb\n\n## From 0.3 to 0.4\n\nc\n"
    assert sections(text, "0.2", "0.3") == (["## From 0.2 to 0.3\n\nb\n"], [])
    assert len(sections(text, "0.1", "0.4")[0]) == 3
    assert sections(text, "0.3", "0.3") == ([], [])


def test_the_next_version_heading_is_the_step_to_the_next_minor() -> None:
    text = "## From 0.14 to the next version\n\nx\n\n## From one to two\n\ny\n"
    found, unplaced = sections(text, "0.14", "0.15")
    assert found == ["## From 0.14 to the next version\n\nx\n"]
    assert unplaced == ["## From one to two"]
    released = "## From 0.13 to 0.14\n\nr\n\n" + text
    assert sections(released, "0.13", "0.14")[0] == ["## From 0.13 to 0.14\n\nr\n"]


def test_every_heading_of_the_upgrading_notes_is_placed() -> None:
    text = (Path(__file__).resolve().parents[1] / "docs/upgrading.md").read_text("utf-8")
    assert sections(text, "0.0", "99.0")[1] == []
    assert notes_text() == text


def test_the_notes_from_0_11_to_0_15_hold_every_step() -> None:
    text = (Path(__file__).resolve().parents[1] / "docs/upgrading.md").read_text("utf-8")
    expected = [f"## From 0.{n} to 0.{n + 1}" for n in range(11, 15)]
    for old in range(11, 15):
        found, unplaced = sections(text, f"0.{old}", "0.15")
        heads = sorted(part.split("\n", 1)[0] for part in found)
        assert heads == sorted(expected[old - 11 :]), old
        assert unplaced == []
