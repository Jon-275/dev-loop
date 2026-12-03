"""Tests for ``devloop status``'s local parts: the branch, the task, the tasks and the note.

The invariants: a part that was not read is named, has no figures, and makes the exit
code 3 (decision 0003); every figure is counted, nothing dropped (decision 0005); the
command writes nothing; text from outside is escaped. GitHub's parts are tested in
``test_status_github.py``; here GitHub is never asked (``--offline``).
"""

from __future__ import annotations

import itertools
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from conftest import git
from test_notes import make_project

from devloop import notes, status
from devloop import task_records as tr
from devloop import task_store as ts
from devloop.github_client import GITHUB_API, GITHUB_GRAPHQL, Budget, Http, Reply

TOKEN = {"GITHUB_TOKEN": "t0ken"}
HOSTILE = "evil\x1b[31m‮\nNote 9 of 9"


def task(task_id: str, **extra: object) -> dict[str, object]:
    """Return one task's definition."""
    return {
        "id": task_id,
        "title": f"Do {task_id}",
        "tier": 2,
        "files": ["src/x.py"],
        "acceptance": f"pytest -k {task_id}",
        **extra,
    }


def write_tasks(root: Path, *tasks: dict[str, object], commit: bool = True) -> None:
    """Write the task file, and commit it unless told not to."""
    path = root / ".devloop" / "tasks.json"
    path.write_text(json.dumps({"version": 1, "tasks": list(tasks)}), encoding="utf-8")
    if commit:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "tasks")


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Return a repository on ``feat/x`` with a GitHub remote and one committed task."""
    root = make_project(tmp_path / "project")
    git(root, "remote", "add", "origin", "https://github.com/own/repo.git")
    write_tasks(root, task("one"))
    return root


class FakeGitHub:
    """GitHub's answers by path; every call recorded, and anything but a read refused."""

    def __init__(self, answers: dict[str, object] | None = None) -> None:
        """Keep the answers: a path prefix to a value, a Reply, or an exception."""
        self.answers = answers or {}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request from the table."""
        self.calls.append((method, url))
        is_query = (
            method == "POST"
            and url == GITHUB_GRAPHQL
            and isinstance(body, dict)
            and str(body.get("query", "")).startswith("query(")
            and "mutation" not in str(body.get("query"))
        )
        assert method == "GET" or is_query, f"status sent a write: {method} {url}"
        assert token == "t0ken"
        key = "graphql" if is_query else url.removeprefix(f"{GITHUB_API}/")
        for prefix, answer in self.answers.items():
            if key.startswith(prefix):
                if callable(answer) and not isinstance(answer, Reply):
                    answer = answer(body)
                if isinstance(answer, BaseException):
                    raise answer
                return answer if isinstance(answer, Reply) else Reply(200, answer)
        raise AssertionError(f"no answer for {key}")


def run(
    root: Path,
    send: Http | None = None,
    env: Mapping[str, str] | None = None,
    *,
    offline: bool = False,
    repo: str | None = None,
) -> status.Status:
    """Collect the status of ``root`` with a fake GitHub (none: any request fails) and no waits."""
    budget = Budget(clock=lambda: 0.0, sleep=lambda seconds: None)
    sender = send or FakeGitHub()
    environment = TOKEN if env is None else env
    src = status.Sources(root, environment, sender, budget, offline, repo, say=lambda line: None)
    return status.collect(src)


def record(found: status.Status) -> dict[str, Any]:
    """Return the JSON record, read back as JSON."""
    loaded: dict[str, Any] = json.loads(json.dumps(status.to_json(found), ensure_ascii=True))
    return loaded


# Not read is never healthy ----------------------------------------------------------


def test_no_figure_is_called_state_or_reason() -> None:
    for name, fields in status.FIELDS.items():
        assert not {"state", "reason"} & set(fields), name


@pytest.mark.parametrize(
    ("bad_tasks", "bad_note"), list(itertools.product([False, True], repeat=2))
)
def test_every_part_not_read_is_named_has_no_figures_and_exits_3(
    project: Path, monkeypatch: pytest.MonkeyPatch, bad_tasks: bool, bad_note: bool
) -> None:
    if bad_tasks:
        (project / ".devloop" / "tasks.json").write_text("{", encoding="utf-8")
    if bad_note:

        def broken(*args: object, **kwargs: object) -> notes.Notes:
            raise OSError("disk gone")

        monkeypatch.setattr(notes, "read", broken)
    found = run(project, offline=True)
    data = record(found)
    expected = {
        *(("task", "tasks") if bad_tasks else ()),
        "pull_request",
        "threads",
        "checks",
        *(("note",) if bad_note else ()),
    }
    assert set(data["not_read"]) == expected
    assert data["exit"] == found.exit_code() == 3
    lines = status.render(found)
    for name, part in data["parts"].items():
        if name in expected:
            assert part["state"] == "not_read" and part["reason"]
            assert all(part[key] is None for key in status.FIELDS[name])
            assert any(line.startswith(f"{status._TITLES[name]}: not read: ") for line in lines)
        else:
            assert part["state"] in ("read", "absent")
    assert lines[-1].startswith(f"Not read ({len(expected)} of 7 parts, so exit 3): ")


# The task -------------------------------------------------------------------------


def test_the_chosen_task_shows_its_acceptance_command_as_not_run(project: Path) -> None:
    found = run(project, offline=True)
    data = found.parts["task"].data
    assert (data["kind"], data["id"], data["chosen_because"]) == ("choice", "one", "next")
    lines = status.render(found)
    assert 'Task: one, "Do one" (next, tier 2)' in lines
    assert "  acceptance command, from the task file (status did not run it):" in lines
    assert "    | pytest -k one" in lines


def test_every_standing_is_counted_and_orphans_are_named(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_tasks(project, task("one"), task("two", depends_on=["one"]), task("three"))
    head = git(project, "rev-parse", "HEAD").strip()
    file = ts.load(project)
    passed = tr.Record(
        "passed", passed_at=tr.PassedAt(head, tr.definition_hash(file.task("three")))
    )
    ts.update_record(project, "three", tr.Record(), passed)
    ts.update_record(project, "gone", tr.Record(), tr.Record("blocked"))
    found = run(project, offline=True)
    data = found.parts["tasks"].data
    assert data["total"] == 3 and data["orphans"] == ["gone"]
    assert data["by_standing"] == {
        "todo": 2,
        "in_progress": 0,
        "passed": 1,
        "merged": 0,
        "blocked": 0,
        "stale": 0,
    }
    lines = status.render(found)
    assert (
        lines[
            lines.index(
                "Tasks: 1 of 3 passed "
                "(todo 2, in_progress 0, passed 1, merged 0, blocked 0, stale 0)"
            )
            + 1
        ]
        == "  records with no task: gone"
    )


def test_a_task_file_with_uncommitted_changes_says_so(project: Path) -> None:
    write_tasks(project, task("one", title="Changed"), commit=False)
    lines = status.render(run(project, offline=True))
    assert "  .devloop/tasks.json has uncommitted changes: this is the work tree's text" in lines


def test_stuck_and_done_are_said(project: Path) -> None:
    write_tasks(project, task("one", depends_on=["two"]), task("two"))
    ts.update_record(project, "two", tr.Record(), tr.Record("blocked"))
    stuck = status.render(run(project, offline=True))
    assert "Task: none can start: one waits for two" in stuck
    for task_id, pr in (("one", 1), ("two", 2)):
        ts.update_record(
            project, task_id, ts.load(project).record(task_id), tr.Record("merged", pr)
        )
    assert "Task: none to do; every task is merged" in status.render(run(project, offline=True))


def test_no_task_file_is_absent_and_a_bad_one_is_not_read(project: Path) -> None:
    (project / ".devloop" / "tasks.json").unlink()
    found = run(project, offline=True)
    assert found.parts["task"].state == found.parts["tasks"].state == "absent"
    assert found.parts["task"].reason == "no .devloop/tasks.json"
    (project / ".devloop" / "tasks.json").write_text(
        '{"version": 1, "tasks": []}', encoding="utf-8"
    )
    found = run(project, offline=True)
    assert found.parts["task"].state == found.parts["tasks"].state == "not_read"


def test_a_missing_git_is_not_read_never_no_task_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_git(*args: object) -> str:
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(ts, "plain_git", no_git)
    found = run(project, offline=True)
    assert found.parts["task"].state == "not_read"
    assert found.parts["branch"].state == "not_read"


def test_unreadable_records_are_not_read(project: Path) -> None:
    records = ts.common_dir(project) / ts.RECORDS
    records.parent.mkdir(parents=True, exist_ok=True)
    records.write_text("not json", encoding="utf-8")
    found = run(project, offline=True)
    assert found.parts["tasks"].state == "not_read"
    assert "cannot read the tasks" in str(found.parts["tasks"].reason)


# The note ---------------------------------------------------------------------------


def test_no_note_is_absent_and_still_shown_as_data(project: Path) -> None:
    found = run(project, offline=True)
    assert found.parts["note"].state == "absent"
    assert all(record(found)["parts"]["note"][key] is None for key in status.FIELDS["note"])
    lines = status.render(found)
    assert f"  {notes.WARNING}" in lines and "  No notes: the file does not exist." in lines


def test_a_note_is_data_from_a_file_and_never_a_part_of_its_own(project: Path) -> None:
    notes.append(project, tried="all green", gates=[notes.Gate("tests", 0)])
    git(project, "commit", "-q", "--allow-empty", "-m", "later")
    found = run(project, offline=True)
    data = record(found)["parts"]["note"]
    assert data["state"] == "read" and data["warning"] == notes.WARNING
    assert data["gates"] == [{"name": "tests", "exit": 0}] and data["current"] is False
    assert set(record(found)["parts"]) == set(status.PARTS)
    lines = status.render(found)
    head = git(project, "rev-parse", "HEAD").strip()
    assert any(
        line.startswith("  The note was written at commit ")
        and line.endswith(f"HEAD is now {head}.")
        for line in lines
    )


def test_a_damaged_newest_note_is_not_read(project: Path) -> None:
    notes.append(project, tried="first")
    path = notes.read(project).path
    with path.open("ab") as handle:
        handle.write(b'devloop-note: {"cut')
    found = run(project, offline=True)
    assert found.parts["note"].state == "not_read" and found.exit_code() == 3


def test_text_from_the_task_file_is_escaped_and_cut(project: Path) -> None:
    write_tasks(project, task("one", title=HOSTILE, acceptance="x" * 300 + "\n rm -rf /"))
    lines = status.render(run(project, offline=True))
    shown = "\n".join(lines)
    assert not set(shown) & set("\x1b\u202e\r")
    assert "evil\\x1b[31m\\u202e\\nNote 9 of 9" in shown
    assert not any(line.startswith("Note 9") for line in lines)
    assert "(111 more characters not shown)" in shown


def every_file(root: Path) -> dict[Path, bytes]:
    """Return every file under ``root`` with its bytes, the git folder and notes included."""
    return {path: path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def runs_writing_nothing(project: Path, send: Http | None = None, offline: bool = True) -> None:
    """Run status in ``project`` and fail if any file changed, ``.git/index`` included."""
    notes.append(project, tried="x")
    tracked = project / ".devloop" / "tasks.json"  # a stale stat makes git status refresh
    os.utime(tracked, (tracked.stat().st_atime, tracked.stat().st_mtime + 10))
    before = every_file(project)
    run(project, send, offline=offline)
    assert every_file(project) == before
    assert not (ts.common_dir(project) / ts.RECORDS).exists()


def test_status_writes_nothing(project: Path) -> None:
    runs_writing_nothing(project)


PROOF_KEY = "\x1b[2J\x1b[31mFAKE-ok‮\nInjected line"


def write_records(root: Path, *ids: str) -> None:
    """Write a records file holding a ``todo`` record for each id, as anyone could."""
    path = ts.common_dir(root) / ts.RECORDS
    path.parent.mkdir(parents=True, exist_ok=True)
    empty = {"state": "todo", "pr": None, "passed_at": None, "regressed": None}
    path.write_text(json.dumps({"version": 1, "records": dict.fromkeys(ids, empty)}))


def test_an_orphan_record_id_is_escaped(project: Path) -> None:
    write_records(project, PROOF_KEY)
    lines = status.render(run(project, offline=True))
    shown = "\n".join(lines)
    assert not set(shown) & set("\x1b‮\r")
    assert "  records with no task: \\x1b[2J\\x1b[31mFAKE-ok\\u202e\\nInjected line" in lines
    assert not any(line.startswith("Injected") for line in lines)


def test_with_no_task_file_the_records_are_still_named(project: Path) -> None:
    (project / ".devloop" / "tasks.json").unlink()
    write_records(project, "gone", PROOF_KEY)
    found = run(project, offline=True)
    assert found.parts["task"].state == found.parts["tasks"].state == "absent"
    reason = str(found.parts["tasks"].reason)
    assert reason.startswith("no .devloop/tasks.json, so no figures; 2 task record(s) have no task")
    assert "gone" in reason and "\x1b" not in reason and "\n" not in reason
    write_records(project)
    reason = str(run(project, offline=True).parts["tasks"].reason)
    assert reason == "no .devloop/tasks.json, and no task records"


def test_with_no_task_file_unreadable_records_are_not_read(project: Path) -> None:
    (project / ".devloop" / "tasks.json").unlink()
    path = ts.common_dir(project) / ts.RECORDS
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    found = run(project, offline=True)
    assert found.parts["task"].state == "absent" and found.parts["tasks"].state == "not_read"


def test_a_root_that_does_not_exist_is_not_read(tmp_path: Path) -> None:
    found = run(tmp_path / "nowhere", offline=True)
    assert found.parts["task"].state == found.parts["tasks"].state == "not_read"
    assert str(found.parts["task"].reason).endswith("is not a folder")
    assert found.exit_code() == 3


def test_a_note_with_no_commit_says_so(project: Path) -> None:
    data = {"lines": ["x"], "commit": None}
    lines = status._note_lines(status.Part(status.READ, data=data), "abc")
    assert lines[-1] == "  The note records no commit." and "None" not in "\n".join(lines)


def test_a_long_note_text_is_cut_on_the_screen_and_counted(project: Path) -> None:
    notes.append(project, tried="\n".join(f"step {n}" for n in range(12)), next_step="x" * 300)
    found = run(project, offline=True)
    lines = status.render(found)
    assert "      | step 4" in lines and "      | step 5" not in lines
    assert "      | (7 more lines not shown; devloop notes show prints them)" in lines
    assert any(line.endswith("(106 more characters not shown)") for line in lines)
    assert "    | step 11" in record(found)["parts"]["note"]["lines"]  # JSON keeps it all


def test_a_notes_file_whose_read_tail_has_no_note_is_not_read(project: Path) -> None:
    notes.append(project, tried="the only note")
    path = notes.read(project).path
    with path.open("ab") as handle:
        handle.write(b"kept by hand\n" * (notes.READ_CAP // 13 + 10))
    found = run(project, offline=True)
    assert found.parts["note"].state == "not_read" and found.exit_code() == 3
    assert "were not read: an older note may be there" in str(found.parts["note"].reason)


def test_every_gate_that_did_not_pass_is_named_however_many_passed(project: Path) -> None:
    gates = [notes.Gate(f"gate-{n}-with-a-long-name-for-width", 0) for n in range(9)]
    said = [notes.Report(f"check-{n}-with-a-long-name-too", "passed") for n in range(9)]
    notes.append(
        project,
        gates=[*gates, notes.Gate("security-review", 1)],
        reported=[*said, notes.Report("lint", "failed")],
    )
    lines = status.render(run(project, offline=True))
    ran = next(line for line in lines if line.startswith("      gates run by devloop: "))
    told = next(line for line in lines if line.startswith("      gate results reported: "))
    assert ran.startswith("      gates run by devloop: security-review: exit 1, gate-0")
    assert ran.endswith(", and 4 more that passed") and "characters not shown" not in ran
    assert told.startswith("      gate results reported: lint: failed, check-0")
    assert told.endswith(", and 4 more that passed")
