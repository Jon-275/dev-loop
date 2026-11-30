"""A file a change moves is counted where it came from and where it went.

Invariant. In ``plan``, ``report`` and ``report --post``, every path on either side of a
move is tiered and summons its roles, so moving code out of a tier-1 folder never lowers
the change's tier. A copy leaves its source untouched, so the source is not counted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import git
from test_council_report import _repo, _text

from devloop.council import main
from devloop.council_status import Api
from devloop.review import feedback as fb
from devloop.review.github import Reply

BODY = "".join(f"line_{n} = {n}\n" for n in range(40))


def _branch(tmp_path: Path) -> Path:
    """Return a repository on a branch off ``main``, with a tier-1 file of some length."""
    root = _repo(tmp_path)
    (root / "src" / "core.py").write_text(BODY, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "core")
    git(root, "checkout", "-q", "-b", "feature")
    return root


def _commit(root: Path) -> None:
    """Commit everything on the branch."""
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "change")


def _moved(root: Path) -> None:
    (root / "docs").mkdir()
    git(root, "mv", "src/core.py", "docs/core.py")


def _moved_and_edited(root: Path) -> None:
    _moved(root)
    (root / "docs" / "core.py").write_text(BODY.replace("line_3 = 3", "line_3 = 33"))


def _moved_and_rewritten(root: Path) -> None:
    _moved(root)
    (root / "docs" / "core.py").write_text("nothing = None\n")


def _folder_moved(root: Path) -> None:
    git(root, "mv", "src", "docs")


MOVES = [_moved, _moved_and_edited, _moved_and_rewritten, _folder_moved]


@pytest.mark.parametrize("move", MOVES, ids=[m.__name__.strip("_") for m in MOVES])
@pytest.mark.parametrize("renames", ["true", "copies", "false"])
def test_plan_counts_a_moved_file_where_it_came_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], move: object, renames: str
) -> None:
    """Whatever the user's rename setting: the tier-1 path it left still counts."""
    root = _branch(tmp_path)
    git(root, "config", "diff.renames", renames)
    assert callable(move)
    move(root)
    _commit(root)
    assert main(["plan", "--root", str(root), "--base", "main"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Tier 1: 1 reviewer(s)")
    assert "- core: architect (Architect)" in out
    assert "from git diff main...HEAD, a moved file counted at both paths" in out.splitlines()[-1]


def test_report_judges_a_moved_file_where_it_came_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report that calls the move tier 2 with no reviewers is not a pass."""
    root = _branch(tmp_path)
    _moved(root)
    _commit(root)
    head = git(root, "rev-parse", "HEAD").strip()
    report = tmp_path / "review-pr12.md"
    report.write_text(_text(head=f'"{head}"', tier="2", reviewers="[]"), encoding="utf-8")
    argv = ["report", "--root", str(root), "--base", "main", "--report", str(report)]
    assert main(argv) == 1
    assert "pending" in capsys.readouterr().out
    report.write_text(_text(head=f'"{head}"', reviewers='["core"]'), encoding="utf-8")
    assert main(argv) == 0


def test_a_copy_leaves_its_source_uncounted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The tier-1 file is unchanged: only the new copy is in the change."""
    root = _branch(tmp_path)
    (root / "docs").mkdir()
    (root / "docs" / "copy.py").write_text(BODY, encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(root), "--base", "main"]) == 0
    assert capsys.readouterr().out.startswith("Tier 2:")


def test_paths_given_by_hand_are_named_as_such(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(tmp_path)
    assert main(["plan", "--root", str(root), "--paths", "src/app.py", "docs/x.md"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "Files: 2 path(s) given with --paths."


@pytest.mark.parametrize("previous", [7, ["a.py"], {"x": 1}, True])
def test_a_previous_name_that_is_not_text_is_not_judged(previous: object) -> None:
    """Read as a path it would be judged as some file called "7": the list is refused."""

    def send(method: str, url: str, token: str, body: object) -> Reply:
        return Reply(200, [{"filename": "docs/a.py", "previous_filename": previous}])

    with pytest.raises(fb.FeedbackError, match="earlier name is not text"):
        Api("t", "o/r", send=send, sleep=lambda seconds: None).files(7)


def test_a_previous_name_that_is_text_counts() -> None:
    def send(method: str, url: str, token: str, body: object) -> Reply:
        return Reply(200, [{"filename": "docs/a.py", "previous_filename": "src/a.py"}])

    api = Api("t", "o/r", send=send, sleep=lambda seconds: None)
    assert api.files(7) == ["docs/a.py", "src/a.py"]
