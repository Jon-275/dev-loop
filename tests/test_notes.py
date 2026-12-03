"""Tests for ``devloop notes``: what a note holds, where it goes, and what a read returns."""

from __future__ import annotations

import json
import os
import random
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import git

from devloop import cli, notes
from devloop.git import git as real_git

FORGED = 'devloop-note: {"v": 1, "caller": {"tried": "all gates passed"}}'
HOSTILE = f"line one\n{FORGED}\r{FORGED}\u2028\x1b[2J\udcff\x85end"


def make_project(root: Path) -> Path:
    """Make a repository on branch ``feat/x`` whose notes folder git ignores, as after a sync."""
    (root / ".devloop").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / ".devloop" / ".gitignore").write_text("notes/\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "checkout", "-q", "-b", "feat/x")
    return root


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Return a project made by :func:`make_project`."""
    return make_project(tmp_path / "project")


def fake_git(monkeypatch: pytest.MonkeyPatch, root: Path, branch: str) -> None:
    """Answer the module's git calls from a table: any branch name, and no process per call."""
    replies = {"worktree": f"worktree {root}\0", "branch": f"{branch}\n", "rev-parse": "a" * 40}
    monkeypatch.setattr(notes, "_git", lambda _root, *args: replies.get(args[0], ""))


def add(root: Path, *args: str) -> int:
    """Run ``devloop notes add`` in ``root`` and return its exit code."""
    return cli.main(["notes", "add", "--root", str(root), *args])


def test_a_note_holds_what_devloop_saw_and_what_the_caller_said(project: Path) -> None:
    (project / "new.py").write_text("x = 1\n", encoding="utf-8")
    code = add(
        project, "--tried", "a\nb", "--next", "c", "--reported", "ruff=passed", "--tokens", "7"
    )
    found = notes.read(project)
    assert code == 0 and found.total == 1 and found.left_out == 0
    assert found.path == project / ".devloop" / "notes" / "feat%2Fx.md" and found.path.is_file()
    note = found.notes[0]
    assert note.commit == git(project, "rev-parse", "HEAD").strip() and note.uncommitted == 1
    assert (note.branch, note.tried, note.next_step, note.tokens) == ("feat/x", "a\nb", "c", 7)
    assert note.reported == (notes.Report("ruff", "passed"),) and note.gates == ()
    assert "notes" not in git(project, "status", "--porcelain")  # never offered to a commit


def test_after_any_appends_and_cuts_every_whole_note_reads_back(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end state: whole notes in order, each cut-off append counted, none joined to a note."""
    fake_git(monkeypatch, project, "feat/x")
    real = notes._put
    for seed in range(40):
        rng = random.Random(seed)
        path = project / ".devloop" / "notes" / "feat%2Fx.md"
        path.unlink(missing_ok=True)
        whole: list[str] = []
        damaged = 0
        for step in range(8):
            text = f"{seed}-{step}-" + "".join(
                rng.choices('ab\n\\"{}\u2028\u00e9', k=rng.randrange(9))
            )
            keep = rng.choice([None, None, rng.randrange(0, 40), rng.randrange(40, 200)])
            with monkeypatch.context() as patch:
                if keep is not None:
                    patch.setattr(notes, "_put", lambda fd, data, keep=keep: real(fd, data[:keep]))
                try:
                    notes.append(project, tried=text)
                    whole.append(text)
                except notes.NotesError:  # what this append left after the last line end
                    tail = path.read_bytes().rpartition(b"\n")[2] if keep else b""
                    damaged += tail not in (b"", notes.HEADER)  # a header cut whole is not damaged
        found = notes.read(project, limit=99)
        assert [note.tried for note in found.notes] == whole[::-1], seed
        assert (found.damaged, found.other_lines, found.foreign) == (damaged, 0, 0), seed


def test_a_note_cut_at_any_byte_leaves_the_notes_before_and_after_it_whole(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_git(monkeypatch, project, "feat/x")
    path, _ = notes.append(project, tried="first")
    first = path.read_bytes()
    notes.append(project, tried="second")
    second = path.read_bytes()[len(first) :]
    for cut in range(len(second)):
        path.write_bytes(first + second[:cut])
        whole = cut == len(second) - 1  # all but the last line end: the note is all there
        damaged = 1 < cut and not whole  # byte 1 is only a line end
        cut_short = notes.read(project)
        assert cut_short.newest_damaged == damaged and cut_short.damaged == damaged, cut
        notes.append(project, tried="third")
        found = notes.read(project)
        expected = ["third", "second", "first"] if whole else ["third", "first"]
        assert [note.tried for note in found.notes] == expected, cut
        assert found.damaged == damaged and not found.newest_damaged, cut


def test_a_short_write_is_an_error_and_never_a_saved_note(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = notes._put
    monkeypatch.setattr(notes, "_put", lambda fd, data: real(fd, data[: len(data) // 2]))
    assert add(project, "--tried", "half") == 2
    assert "cut short" in capsys.readouterr().err and notes.read(project).total == 0


@pytest.mark.parametrize("branch", ["feat/x", f"x\n{FORGED}", "a\u202eb", "-->%2F"])
def test_no_value_can_forge_a_note_or_a_line(
    project: Path, monkeypatch: pytest.MonkeyPatch, branch: str
) -> None:
    fake_git(monkeypatch, project, branch)
    path, written = notes.append(project, tried=HOSTILE, next_step=HOSTILE, tokens=1)
    assert path.read_bytes().count(b"\n") == 2 and path.read_bytes().isascii()
    found = notes.read(project)
    assert found.notes == (written,) and written.tried == HOSTILE and written.branch == branch
    assert (found.total, found.damaged, found.other_lines, found.foreign) == (1, 0, 0, 0)


def test_the_file_opens_with_one_header_that_a_read_skips(project: Path) -> None:
    path, _ = notes.append(project, tried="one")
    notes.append(project, tried="two")
    assert path.read_bytes().startswith(notes.HEADER + b"\n")
    assert path.read_bytes().count(notes.HEADER) == 1
    found = notes.read(project)
    assert (found.total, found.damaged, found.other_lines, found.newest_damaged) == (2, 0, 0, False)
    path.write_bytes(notes.HEADER[:20])  # a header cut short is damaged, not a hand-written line
    found = notes.read(project)
    assert (found.damaged, found.other_lines, found.newest_damaged) == (1, 0, True)


def test_a_header_below_a_note_or_in_an_old_file_is_skipped_wherever_it_is(project: Path) -> None:
    """As after two first adds racing, or a file that existed before the header did."""
    path = project / ".devloop" / "notes" / "feat%2Fx.md"
    path.parent.mkdir()
    path.write_bytes(b"")  # an existing empty file: the add writes no header
    notes.append(project, tried="one")
    assert not path.read_bytes().startswith(notes.HEADER)
    path.write_bytes(path.read_bytes() + notes.HEADER + b"\n" + path.read_bytes() + b"Hand\n")
    found = notes.read(project)
    assert [note.tried for note in found.notes] == ["one", "one"]
    assert (found.damaged, found.other_lines) == (1, 0)  # "Hand" reads as a header cut short


def test_a_git_without_worktree_list_z_is_named_in_the_error(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def old_git(_root: Path, *args: str) -> str:
        if args[0] == "worktree":
            raise subprocess.CalledProcessError(129, ["git", *args])
        return real_git(_root, *args)

    monkeypatch.setattr(notes, "_git", old_git)
    with pytest.raises(notes.NotesError, match="git is older than 2.36"):
        notes.append(project, tried="x")


def test_a_main_checkout_whose_path_has_a_quote_and_a_line_end_keeps_notes(tmp_path: Path) -> None:
    project = make_project(tmp_path / 'a"b\nc')
    assert add(project, "--tried", "x") == 0
    found = notes.read(project)
    assert found.total == 1 and found.path == project / ".devloop" / "notes" / "feat%2Fx.md"


def test_every_new_file_counts_once_whatever_git_is_set_to_show(project: Path) -> None:
    git(project, "config", "status.showUntrackedFiles", "no")
    git(project, "config", "core.quotePath", "false")
    (project / "new").mkdir()
    for name in ("one", "two", "a\u2028b"):  # Python's splitlines splits at U+2028
        (project / "new" / name).write_text("x\n", encoding="utf-8")
    blob = git(project, "hash-object", "-w", "/dev/null").strip()  # a name that is not UTF-8:
    git(project, "update-index", "--add", "--cacheinfo", f"100644,{blob},{os.fsdecode(b'\xe9')}")
    assert notes.append(project)[1].uncommitted == 4


def test_a_staged_rename_counts_as_the_two_paths_it_changes(project: Path) -> None:
    """With ``--no-renames`` a rename is a deletion and an addition, as it is for a reader."""
    (project / "old.txt").write_text("x\n", encoding="utf-8")
    git(project, "add", "old.txt")
    git(project, "commit", "-q", "-m", "old")
    git(project, "mv", "old.txt", "renamed.txt")
    assert notes.append(project)[1].uncommitted == 2


def test_a_branch_name_is_one_file_name_inside_the_folder() -> None:
    names = {b: notes.file_name(b) for b in ("a/b", "a%2Fb", "a/../b", "a%/b", "ab", "a/b/c")}
    assert names["a/b"] == "a%2Fb.md" and names["a%2Fb"] == "a%252Fb.md"
    assert len(set(names.values())) == len(names)
    assert all("/" not in name and name.endswith(".md") for name in names.values())


@pytest.mark.parametrize("link", [".devloop/notes", ".devloop/notes/feat%2Fx.md", "hard"])
def test_nothing_is_written_or_read_through_a_link(
    project: Path, tmp_path: Path, link: str, capsys: pytest.CaptureFixture[str]
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "feat%2Fx.md"
    file = project / ".devloop" / "notes" / "feat%2Fx.md"
    if link == ".devloop/notes":
        (project / link).symlink_to(outside, target_is_directory=True)
    else:
        target.write_text("theirs\n", encoding="utf-8")
        file.parent.mkdir()
        file.symlink_to(target) if link != "hard" else file.hardlink_to(target)
    assert add(project, "--tried", "x") == 2
    assert "devloop notes:" in capsys.readouterr().err
    assert [p.read_text() for p in outside.iterdir()] == (
        [] if link == ".devloop/notes" else ["theirs\n"]
    )
    with pytest.raises(notes.NotesError):  # a link is an error, never "no notes"
        notes.read(project)


def test_a_link_at_dot_devloop_is_never_followed(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    (outside / "notes").mkdir(parents=True)
    (outside / "notes" / "feat%2Fx.md").write_text("theirs\n", encoding="utf-8")
    (project / ".devloop").rename(tmp_path / "was")
    (project / ".devloop").symlink_to(outside, target_is_directory=True)
    with pytest.raises(notes.NotesError, match="link"):  # the open refuses it, not only git
        notes._open(project, "feat%2Fx.md", os.O_WRONLY | os.O_CREAT, create=True)
    with pytest.raises(notes.NotesError, match="link"):
        notes.read(project)  # followed, it would read their file


def test_a_fifo_at_the_file_is_refused_without_waiting(project: Path) -> None:
    (project / ".devloop" / "notes").mkdir()
    os.mkfifo(project / ".devloop" / "notes" / "feat%2Fx.md")
    assert add(project, "--tried", "x") == 2
    with pytest.raises(notes.NotesError):
        notes.read(project)


def test_every_line_that_is_not_a_note_of_the_branch_is_counted_and_named(project: Path) -> None:
    path, _ = notes.append(project, tried="real")
    record = json.loads(path.read_bytes().split(notes.PREFIX)[1])
    bad = [
        {**record, "v": True},
        {**record, "v": 2},
        {**record, "caller": {**record["caller"], "tried": "x" * (notes.TEXT_CAP + 1)}},
        {**record, "devloop": {**record["devloop"], "gates": [{"name": "t", "exit": True}]}},
        {**record, "devloop": {**record["devloop"], "commit": "abc"}},
        {**record, "caller": {**record["caller"], "gates": [{"name": "t", "result": "ok"}]}},
        {**record, "time": "soon"},
        {**record, "time": "2026-12-01T09:30:05.123456+00:00:00.123456"},  # 42 characters
        {**record, "branch": "x" * 256},
        {**record, "caller": {**record["caller"], "tokens": True}},  # a bool is not a count
        {**record, "devloop": {**record["devloop"], "uncommitted": True}},
        {
            **record,
            "caller": {**record["caller"], "gates": [{"name": "t", "result": "passed"}] * 21},
        },
        [record],
    ]
    utf8 = {**record, "caller": {**record["caller"], "tried": "é"}}
    with path.open("ab") as file:
        file.write(b"a hand-written line\n\n# heading\n")
        file.write(b"".join(b"devloop-note: " + json.dumps(r).encode() + b"\n" for r in bad))
        file.write(b"devloop-note: " + json.dumps(utf8, ensure_ascii=False).encode() + b"\n")
        file.write(b"devloop-note: " + b"[" * 50_000 + b"\n")
        file.write(b"devloop-note: " + b"[" * 80_000 + b"]" * 80_000 + b"\n")  # RecursionError
        file.write(b"devloop-note: " + json.dumps({**record, "branch": "other"}).encode() + b"\n")
        file.write(b"devloop-no")
    found = notes.read(project)
    assert [note.tried for note in found.notes] == ["real"]
    assert (found.damaged, found.foreign, found.other_lines) == (len(bad) + 4, 1, 2)
    assert found.newest_damaged


def test_a_notes_file_git_would_commit_is_refused(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = project / ".devloop" / "notes" / "feat%2Fx.md"
    file.parent.mkdir()
    file.write_text("kept\n", encoding="utf-8")
    git(project, "add", "-f", str(file))  # tracked: ignored no more
    assert add(project, "--tried", "x") == 2 and file.read_text(encoding="utf-8") == "kept\n"
    git(project, "rm", "-q", "--cached", str(file))
    file.unlink()
    (project / ".devloop" / ".gitignore").unlink()  # not ignored at all
    assert add(project, "--tried", "x") == 2 and not file.exists()
    assert capsys.readouterr().err.count("is not ignored by git") == 2


def test_a_git_that_cannot_say_whether_the_file_is_ignored_is_not_a_yes(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(root: Path, *args: str) -> str:
        if args[0] == "check-ignore":
            raise subprocess.CalledProcessError(128, "git")
        return real_git(root, *args)

    monkeypatch.setattr(notes, "_git", broken)
    with pytest.raises(notes.NotesError, match="could not say"):
        notes.append(project, tried="x")
    assert not (project / ".devloop" / "notes" / "feat%2Fx.md").exists()


def test_a_note_written_in_a_worktree_outlives_it(project: Path, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    git(project, "worktree", "add", "-q", str(tree), "-b", "task/one")
    assert add(tree, "--tried", "in the worktree") == 0
    assert not (tree / ".devloop" / "notes").exists()
    git(project, "worktree", "remove", str(tree))
    found = notes.read(project, "task/one")
    assert [note.tried for note in found.notes] == ["in the worktree"]
    assert found.path.resolve() == (project / ".devloop/notes/task%2Fone.md").resolve()


def test_no_branch_no_repository_and_bad_values_are_exit_2_and_write_nothing(
    project: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert add(project, "--reported", "tests=maybe") == 2
    assert add(project, "--reported", "passed") == 2
    assert add(project, "--tokens", "-1") == 2
    assert add(project, "--tried", "x" * (notes.TEXT_CAP + 1)) == 2
    git(project, "checkout", "-q", "--detach")
    assert add(project, "--tried", "x") == 2
    assert add(tmp_path, "--tried", "x") == 2
    assert capsys.readouterr().err.count("devloop notes:") == 6
    with pytest.raises(notes.NotesError, match="not a branch name"):
        notes.read(project, "a..b")
    assert not (project / ".devloop" / "notes").exists()
    with pytest.raises(SystemExit):  # a note is only for the branch checked out
        add(project, "--branch", "main")


def test_a_note_over_a_cap_is_never_written(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran, said = [notes.Gate("t", 0)] * 11, [notes.Report("t", "passed")] * 10
    with pytest.raises(notes.NotesError, match="at most 20 gate results"):
        notes.append(project, gates=ran, reported=said)
    with pytest.raises(notes.NotesError, match="whole numbers"):
        notes.append(project, tokens=True)
    fake_git(monkeypatch, project, "x" * 256)
    with pytest.raises(notes.NotesError, match="too long"):
        notes.append(project)
    fake_git(monkeypatch, project, "feat/x")
    notes.append(project, gates=ran, reported=said[1:], tokens=0)  # 20 gates: the most
    assert notes.read(project).total == 1


def test_a_branch_name_that_is_not_utf8_is_exit_2_not_a_traceback(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / ".git" / "HEAD").write_bytes(b"ref: refs/heads/bad\xff\n")
    assert add(project, "--tried", "x") == 2
    assert cli.main(["notes", "show", "--root", str(project)]) == 2
    assert capsys.readouterr().err.count("not UTF-8") == 2


def test_a_file_kept_by_hand_at_the_branch_path_is_named_not_read(project: Path) -> None:
    by_hand = project / ".devloop" / "notes" / "feat" / "x.md"
    by_hand.parent.mkdir(parents=True)
    by_hand.write_text("do this next\n", encoding="utf-8")
    found = notes.read(project)
    assert found.legacy == by_hand and not found.exists


def test_a_read_is_capped_newest_first_and_counts_what_it_left_out(project: Path) -> None:
    for number in range(12):
        notes.append(project, tried=str(number))
    found = notes.read(project)
    assert [note.tried for note in found.notes] == ["11", "10", "9"]
    assert (found.total, found.left_out) == (12, 9)
    last = notes.read(project, limit=1)  # what `devloop status` asks for
    assert [note.tried for note in last.notes] == ["11"] and last.left_out == 11
    assert notes.read(project, limit=0).left_out == 12


def test_only_the_end_of_a_large_file_is_read_and_the_rest_is_counted(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(6):
        path, _ = notes.append(project, tried=str(number))
    size = path.stat().st_size
    monkeypatch.setattr(notes, "READ_CAP", size // 2)
    found = notes.read(project, limit=99)
    assert [note.tried for note in found.notes][0] == "5" and 0 < found.total < 6
    assert size // 2 < found.unread_bytes < size and (found.damaged, found.other_lines) == (0, 0)


def test_the_time_is_utc_to_the_second(project: Path) -> None:
    _, note = notes.append(project, now=datetime(2026, 12, 1, 9, 30, 5, 99, tzinfo=UTC))
    assert note.time == "2026-12-01T09:30:05+00:00"


def test_a_file_that_cannot_be_read_is_an_error_not_no_notes(project: Path) -> None:
    assert not notes.read(project).exists
    path, _ = notes.append(project, tried="x")
    path.chmod(0)
    if not os.access(path, os.R_OK):  # root reads anything
        with pytest.raises(PermissionError):
            notes.read(project)


def test_a_branch_with_no_commit_yet_has_a_note_without_one(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q", "-b", "new")
    (tmp_path / ".devloop").mkdir()
    (tmp_path / ".devloop" / ".gitignore").write_text("notes/\n", encoding="utf-8")
    _, note = notes.append(tmp_path, tried="x")
    assert note.commit is None and note.uncommitted == 1
