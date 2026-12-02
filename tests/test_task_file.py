"""Tests for the task file's definitions and ``devloop tasks check``."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from devloop import task_file as tf
from devloop.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "tasks" / "tasks-v1.json"


def definition(task_id: str = "one", **changes: object) -> dict[str, object]:
    """Return a valid task definition, with ``changes`` applied (``None`` removes a key)."""
    data: dict[str, object] = {
        "id": task_id,
        "title": "A task",
        "tier": 2,
        "files": ["src/a.py"],
        "acceptance": "true",
    }
    data.update(changes)
    return {key: value for key, value in data.items() if value is not None}


def text(*tasks: dict[str, object], **top: object) -> str:
    """Return a task file's text holding ``tasks``."""
    return json.dumps({"version": 1, "tasks": list(tasks), **top})


def problems(source: str) -> tuple[str, ...]:
    """Return the problems ``parse_tasks`` names in ``source`` (none: it parsed)."""
    try:
        tf.parse_tasks(source)
    except tf.TaskFileError as error:
        return error.problems
    return ()


def test_a_file_written_by_version_1_loads() -> None:
    tasks = tf.parse_tasks(FIXTURE.read_text(encoding="utf-8"))
    assert [t.id for t in tasks] == ["parse-header", "render-page"]
    assert tasks[0].depends_on == () and tasks[0].timeout == tf.DEFAULT_TIMEOUT
    assert tasks[1].depends_on == ("parse-header",) and tasks[1].timeout == 900


@pytest.mark.parametrize(
    ("source", "named"),
    [
        ("{", "not JSON"),
        ("[]", "must be an object"),
        (json.dumps({"tasks": [definition()]}), "version"),
        (text(definition(), version=True), "version"),
        (text(definition(), version=2), "version 2; this devloop reads up to 1"),
        (text(), "at least one task"),
        (text(definition(), extra=1), "unknown key 'extra'"),
        (text(definition(depend_on=["x"])), "unknown key 'depend_on'"),
        (text(definition(acceptance=None)), "one: 'acceptance' is missing"),
        (text(definition("Bad_Id")), "id 'Bad_Id'"),
        (text(definition("ok\n")), "id 'ok\\n'"),
        (text(definition(title=" ")), "one: 'title'"),
        (text(definition(tier=4)), "one: 'tier'"),
        (text(definition(tier=True)), "one: 'tier'"),
        (text(definition(files=[])), "one: 'files'"),
        (text(definition(files="src")), "one: 'files'"),
        (text(definition(acceptance="  ")), "one: 'acceptance'"),
        (
            text(definition(acceptance="true\0rm -rf x")),
            "one: 'acceptance' must be a shell command, with no NUL",
        ),
        (text(definition("a" * 65)), "id '" + "a" * 65 + "'"),
        (text(definition(files=["src/a.py", "src/a.py"])), "one: 'files'"),
        (text(definition(depends_on=["two", "two"]), definition("two")), "one: 'depends_on'"),
        (text(definition(timeout=0)), "one: 'timeout'"),
        (text(definition(timeout=1.0)), "one: 'timeout'"),
        (text(definition(timeout=3601)), "one: 'timeout'"),
        (text(definition(depends_on="one")), "one: 'depends_on'"),
        (text(definition(), definition()), "id 'one' is used by 2 tasks"),
        (text(definition(depends_on=["two"])), "one: depends on unknown task 'two'"),
        (text(definition(depends_on=["one"])), "cycle: one -> one"),
        (
            text(
                definition("a", depends_on=["c"]),
                definition("b", depends_on=["a"]),
                definition("c", depends_on=["b"]),
            ),
            "cycle: a -> c -> b -> a",
        ),
        ('{"version": 1, "version": 1, "tasks": []}', "'version' is written twice"),
    ],
)
def test_check_names_each_problem(source: str, named: str) -> None:
    found = problems(source)
    assert any(named in problem for problem in found), found


def test_an_id_may_be_64_characters_and_no_more() -> None:
    assert tf.parse_tasks(text(definition("a" * 64)))[0].id == "a" * 64
    assert problems(text(definition("a" * 65)))


def test_every_problem_is_named_at_once() -> None:
    found = problems(text(definition(tier=9, depends_on=["gone"]), definition("two", files=[])))
    assert len(found) == 3


def test_a_bad_id_does_not_hide_the_tasks_other_problems() -> None:
    found = problems(text(definition("Bad_Id", tier=9, acceptance=None)))
    assert len(found) == 3, found
    assert all(problem.startswith("task 1: ") for problem in found), found
    assert any("'tier'" in p for p in found) and any("'acceptance' is missing" in p for p in found)


def test_a_long_dependency_chain_is_checked_without_recursion() -> None:
    chain = [definition(f"t{i}", depends_on=[f"t{i + 1}"]) for i in range(4999)]
    assert len(tf.parse_tasks(text(*chain, definition("t4999")))) == 5000
    looped = [*chain, definition("t4999", depends_on=["t0"])]
    assert any("cycle: t0 -> t1 -> t2" in p for p in problems(text(*looped)))


def test_check_exits_2_when_the_file_cannot_be_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".devloop" / "tasks.json").mkdir(parents=True)
    assert main(["tasks", "check", "--root", str(tmp_path)]) == 2
    assert "cannot read .devloop/tasks.json" in capsys.readouterr().err


def test_tasks_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ["tasks", "check", "--root", str(tmp_path)]
    assert main(arguments) == 2
    assert "no .devloop/tasks.json" in capsys.readouterr().err
    target = tmp_path / ".devloop" / "tasks.json"
    target.parent.mkdir()
    target.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    assert main(arguments) == 0
    assert "2 task(s) valid" in capsys.readouterr().out
    target.write_text(text(definition(tier=9), definition("two", depends_on=["x"])))
    assert main(arguments) == 1
    err = capsys.readouterr().err
    assert "one: 'tier'" in err and "unknown task 'x'" in err and "2 problem(s)" in err
    target.write_bytes(b"\xff")
    assert main(arguments) == 1
    assert "not UTF-8" in capsys.readouterr().err


def test_readme_names_exactly_the_tasks_actions(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["tasks", "--help"])
    usage = re.search(r"\{([a-z,-]+)\}", capsys.readouterr().out)
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    named = re.search(r"`devloop tasks ([a-z|]+)`", readme)
    assert usage and named and set(named.group(1).split("|")) == set(usage.group(1).split(","))
