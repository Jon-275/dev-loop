"""``devloop lessons``: accepted findings ranked into bug classes, the page and the rules."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from fsize_helpers import fail_folder_flush, run_limited

from devloop import lessons as ls
from devloop.cli import main
from devloop.config import Lessons

SEED: dict[str, Any] = {
    "source": "council",
    "classes": [
        {
            "id": "swallowed",
            "title": "Swallowed errors",
            "rule": "Re-raise.",
            "bad": "x",
            "good": "y",
            "keywords": ["swallowed", "broad except"],
            "prs": [3],
        },
        {
            "id": "races",
            "title": "Races",
            "rule": "Lock it.",
            "bad": "x",
            "good": "y",
            "keywords": ["race"],
            "prs": [],
        },
    ],
}


def _record(title: str, outcome: str = "accepted", pr: int = 9) -> dict[str, Any]:
    """Return a feedback store record."""
    return {"reviewer": "Gemini", "title": title, "outcome": outcome, "pr": pr}


def test_keywords_match_whole_words_only() -> None:
    [_, races] = ls.seed_classes(SEED)
    assert races.matches("A race on promote") and not races.matches("stack trace dropped")


def test_accepted_findings_count_rejected_never_and_unmatched_are_kept() -> None:
    classes = ls.seed_classes(SEED)
    records = [_record("Error swallowed in sync"), _record("A race", "rejected"), _record("Typo")]
    unmatched = ls.tally(classes, records)
    swallowed, races = classes
    assert (swallowed.seen, swallowed.prs, races.seen) == (2, {3, 9}, 0)
    assert [r["title"] for r in unmatched] == ["Typo"]
    assert [c.id for c in ls.ranked(classes)] == ["swallowed", "races"]


def test_council_notes_count_too(tmp_path: Path) -> None:
    (tmp_path / "review-pr12.md").write_text("### P1-1 A race between the writers\n")
    classes = ls.seed_classes(SEED)
    ls.tally(classes, [], ls.note_findings(tmp_path))
    assert (classes[1].seen, classes[1].prs) == (1, {12})
    assert ls.note_findings(tmp_path / "missing") == []


def test_the_outputs_are_deterministic_and_the_rules_block_is_replaced() -> None:
    agents = "# Agents\n\n## Repository Structure\n"
    settings = Lessons(repo="o/r")
    first = ls.render(SEED, {"records": [_record("swallowed")]}, agents, settings=settings)
    assert first == ls.render(SEED, {"records": [_record("swallowed")]}, agents, settings=settings)
    assert first.agents.index(ls.START) < first.agents.index("## Repository Structure")
    assert "1. **Swallowed errors.** Re-raise. (seen 2 times)" in first.agents
    again = ls.render(SEED, {}, first.agents, settings=settings)
    assert again.agents.count(ls.START) == 1 and "(seen 1 time)" in again.agents
    assert "[#3](https://github.com/o/r/pull/3)" in first.doc
    assert "PRs: #3." in ls.render(SEED, {}, agents).doc
    assert json.loads(first.patterns)["classes"][0] == {
        "id": "swallowed",
        "title": "Swallowed errors",
        "rule": "Re-raise.",
        "seen": 2,
    }


def test_an_input_that_exists_but_cannot_be_read_fails_instead_of_reading_empty(
    tmp_path: Path,
) -> None:
    assert ls.load_json(tmp_path / "none.json") == {}
    (tmp_path / "bad.json").write_text("[1]")
    with pytest.raises(ls.LessonsError, match="not a JSON object"):
        ls.load_json(tmp_path / "bad.json")


def test_the_command_writes_the_three_outputs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "devloop.toml").write_text(
        '[framework]\nversion = "0.3"\n[review]\n'
        'feedback = "data/fb.json"\nlessons = "data/lessons.json"\n'
    )
    (tmp_path / "devloop").mkdir()
    (tmp_path / "devloop" / "lessons_seed.json").write_text(json.dumps(SEED))
    (tmp_path / "AGENTS.md").write_text("# Agents\n")
    assert main(["lessons", "--root", str(tmp_path)]) == 0
    assert (tmp_path / "docs" / "lessons-learned.md").read_text().startswith("# Lessons learned")
    assert ls.START in (tmp_path / "AGENTS.md").read_text()
    assert json.loads((tmp_path / "data" / "lessons.json").read_text())["version"] == 1
    (tmp_path / "data" / "fb.json").write_text("{broken")
    before = (tmp_path / "AGENTS.md").read_text()
    assert main(["lessons", "--root", str(tmp_path)]) == 2
    assert "nothing written" in capsys.readouterr().err
    assert (tmp_path / "AGENTS.md").read_text() == before


HAND_WRITTEN = "# Agents\n\n" + "Hand-written rule.\n" * 1500
OUTPUTS = ("docs/lessons-learned.md", "data/lessons.json", "AGENTS.md")


def _lessons_project(root: Path) -> None:
    """Write a project whose three lessons outputs hold old text."""
    (root / "devloop.toml").write_text(
        '[framework]\nversion = "0.3"\n[review]\nlessons = "data/lessons.json"\n'
    )
    (root / "devloop").mkdir()
    (root / "devloop" / "lessons_seed.json").write_text(json.dumps(SEED))
    for rel in OUTPUTS:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(HAND_WRITTEN if rel == "AGENTS.md" else f"old {rel}\n")


def _contents(root: Path) -> list[str]:
    """Return the three outputs' text, in the order they are written."""
    return [(root / rel).read_text() for rel in OUTPUTS]


@pytest.mark.parametrize("failing", [0, 1, 2])
def test_a_write_failing_at_any_step_leaves_each_file_whole_and_names_them(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failing: int,
) -> None:
    root, clean = tmp_path / "root", tmp_path / "clean"
    root.mkdir()
    _lessons_project(root)
    shutil.copytree(root, clean)
    old = _contents(root)
    assert main(["lessons", "--root", str(clean)]) == 0
    new = _contents(clean)
    capsys.readouterr()
    calls: list[str] = []
    real = os.replace

    def replace(src: str, dst: str) -> None:
        calls.append(dst)
        if len(calls) == failing + 1:
            raise OSError(28, "No space left on device")
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    assert main(["lessons", "--root", str(root)]) == 2
    monkeypatch.undo()
    assert _contents(root) == new[:failing] + old[failing:]
    err = capsys.readouterr().err
    written = ", ".join(OUTPUTS[:failing]) or "none"
    assert f"could not write {OUTPUTS[failing]}: " in err
    assert f"written: {written}; not written: {', '.join(OUTPUTS[failing:])}." in err
    assert main(["lessons", "--root", str(root)]) == 0
    assert _contents(root) == new


def test_an_agents_md_write_cut_short_keeps_the_hand_written_text(tmp_path: Path) -> None:
    _lessons_project(tmp_path)
    done = run_limited(
        "from devloop.cli import main\nlimit(10000)\nraise SystemExit(main(['lessons']))\n",
        tmp_path,
    )
    assert (tmp_path / "AGENTS.md").read_text() == HAND_WRITTEN
    assert done.returncode == 2
    assert "written: docs/lessons-learned.md, data/lessons.json; not written: AGENTS.md" in (
        done.stderr
    )


def test_outputs_written_but_not_flushed_count_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, clean = tmp_path / "root", tmp_path / "clean"
    root.mkdir()
    _lessons_project(root)
    shutil.copytree(root, clean)
    assert main(["lessons", "--root", str(clean)]) == 0
    capsys.readouterr()
    fail_folder_flush(monkeypatch)
    assert main(["lessons", "--root", str(root)]) == 0
    monkeypatch.undo()
    assert _contents(root) == _contents(clean)
    out = capsys.readouterr()
    assert out.err.count("was written, but its folder could not be flushed to disk") == 3
    assert "not written" not in out.err and "Wrote the lessons" in out.out


@pytest.mark.parametrize(
    "seed",
    [
        {"classes": [{"id": "x"}]},
        {"classes": [{**SEED["classes"][0], "prs": ["seven"]}]},
        {"classes": [{**SEED["classes"][0], "keywords": "race"}]},
        {"classes": "none"},
        {"classes": ""},
        {"classes": [{**SEED["classes"][0], "keywords": ""}]},
    ],
    ids=[
        "missing-field",
        "bad-prs",
        "bad-keywords",
        "not-a-list",
        "empty-string",
        "falsy-keywords",
    ],
)
def test_a_malformed_seed_is_a_lessons_error(seed: dict[str, Any]) -> None:
    with pytest.raises(ls.LessonsError):
        ls.seed_classes(seed)


def test_inputs_that_are_not_utf_8_or_not_files_never_crash(tmp_path: Path) -> None:
    (tmp_path / "latin.json").write_bytes(b'{"x": "caf\xe9"}')
    with pytest.raises(ls.LessonsError, match="cannot be read"):
        ls.load_json(tmp_path / "latin.json")
    (tmp_path / "review-pr1.md").mkdir()
    (tmp_path / "review-pr2.md").write_text("### P1-1 A race \u2014 caf\u00e9\n", encoding="utf-8")
    assert ls.note_findings(tmp_path) == [("A race \u2014 caf\u00e9", 2)]


def _enforced_seed() -> dict[str, Any]:
    """Return the seed with its first class marked as enforced by a lint rule."""
    first = {**SEED["classes"][0], "enforced_by": "ruff BLE001"}
    return {**SEED, "classes": [first, SEED["classes"][1]]}


def test_an_enforced_lesson_leaves_the_prose_rules_but_is_still_named() -> None:
    out = ls.render(_enforced_seed(), {"records": [_record("a race")]}, "# Agents\n")
    block = out.agents[out.agents.index(ls.START) : out.agents.index(ls.END)]
    assert "1. **Races.** Lock it. (seen 1 time)" in block
    assert "Re-raise." not in block
    assert (
        "Enforced by a check, so not repeated here (1): Swallowed errors (`ruff BLE001`)." in block
    )


def test_an_enforced_lesson_does_not_take_a_top_rule_place() -> None:
    enforced = {**SEED["classes"][0], "enforced_by": "ruff BLE001"}
    rest = [{**SEED["classes"][1], "id": f"c{n}", "title": f"Class {n}"} for n in range(11)]
    out = ls.render({"classes": [enforced, *rest]}, {}, "# Agents\n")
    assert sum(f"**Class {n}.**" in out.agents for n in range(11)) == ls.TOP_RULES


def test_the_page_and_the_reviewers_keep_an_enforced_lesson_with_its_check() -> None:
    out = ls.render(_enforced_seed(), {}, "# Agents\n")
    assert "**Rule:** Re-raise.\n\n**Enforced by:** `ruff BLE001`" in out.doc
    assert "Enforced by" not in out.doc.split("## 2. Races")[1]
    classes = json.loads(out.patterns)["classes"]
    assert classes[0]["enforced_by"] == "ruff BLE001" and "enforced_by" not in classes[1]


def test_without_enforced_lessons_the_rules_block_is_unchanged() -> None:
    assert "Enforced by" not in ls.render(SEED, {}, "# Agents\n").agents


@pytest.mark.parametrize("value", ["", 3, ["ruff"]], ids=["empty", "number", "list"])
def test_a_malformed_enforced_by_is_a_lessons_error(value: object) -> None:
    with pytest.raises(ls.LessonsError, match="enforced_by"):
        ls.seed_classes({"classes": [{**SEED["classes"][0], "enforced_by": value}]})
