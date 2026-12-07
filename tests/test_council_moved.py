"""A file a change moves is counted where it came from and where it went.

Invariant. In ``plan``, ``report`` and ``report --post``, every path on either side of a
move is tiered and summons its roles, so moving code out of a tier-1 folder never lowers
the change's tier. A copy leaves its source untouched, so the source is not counted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from budgets import quiet
from conftest import git
from test_council_report import _repo, _text

from devloop.council import main
from devloop.council_status import Api
from devloop.github_client import Reply
from devloop.pull_reader import Pull
from devloop.review import feedback as fb
from devloop.review.status_guard import Head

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
    listed = [line for line in out.splitlines() if line.startswith("Files: ")]
    assert "from git diff main...HEAD, a moved file counted at both paths" in listed[0]


def test_report_judges_a_moved_file_where_it_came_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report that calls the move tier 2 with no reviewers is not a pass."""
    root = _branch(tmp_path)
    _moved(root)
    _commit(root)
    head = git(root, "rev-parse", "HEAD").strip()
    base = git(root, "merge-base", "main", head).strip()
    report = tmp_path / "review-pr12.md"
    text = _text(head=f'"{head}"', tier="2", reviewers="[]", base=f'"{base}"')
    report.write_text(text, encoding="utf-8")
    argv = ["report", "--root", str(root), "--base", "main", "--report", str(report)]
    assert main(argv) == 1
    first, merge, rules, _proof, verdict = capsys.readouterr().out.splitlines()
    assert merge.startswith("Merge base: ")
    assert rules.startswith("Rules: devloop.toml and 1 role card(s) at main (")
    assert first == (
        f"Files: 2 path(s) from git diff main...{head[:12]}, a moved file counted at both paths."
    )
    assert "pending: reviewed as tier 2, but the change is tier 1" in verdict
    text = _text(head=f'"{head}"', reviewers='["core"]', base=f'"{base}"')
    report.write_text(text, encoding="utf-8")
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
    assert (
        main(["plan", "--root", str(root), "--base", "main", "--paths", "src/app.py", "docs/x.md"])
        == 0
    )
    assert capsys.readouterr().out.splitlines()[-2] == "Files: 2 path(s) given with --paths."


def _change(record: dict[str, object]) -> tuple[str, ...]:
    """Return the paths of a pull request whose comparison lists the one file ``record``."""
    compared = {"total_commits": 1, "merge_base_commit": {"sha": "d" * 40}, "files": [record]}

    def send(method: str, url: str, token: str, body: object) -> Reply:
        return Reply(200, compared)

    pull = Pull(7, Head("a" * 40, due=True), "c" * 40, 1, 1)
    return Api("t", "o/r", send=send, budget=quiet()).change(pull).paths


@pytest.mark.parametrize("previous", [7, ["a.py"], {"x": 1}, True, 0, False])
def test_a_previous_name_that_is_not_text_is_not_judged(previous: object) -> None:
    """Read as a path it would be judged as some file called "7": the list is refused."""
    with pytest.raises(fb.FeedbackError, match="earlier name is not text"):
        _change({"filename": "docs/a.py", "previous_filename": previous})


def test_a_previous_name_that_is_text_counts() -> None:
    assert _change({"filename": "docs/a.py", "previous_filename": "src/a.py"}) == (
        "docs/a.py",
        "src/a.py",
    )


@pytest.mark.parametrize("record", [{}, {"previous_filename": None}, {"previous_filename": ""}])
def test_a_file_that_was_not_moved_is_one_path(record: dict[str, object]) -> None:
    """GitHub leaves the earlier name out, or null: either way the file is judged."""
    assert _change({"filename": "docs/a.py", **record}) == ("docs/a.py",)


@pytest.mark.parametrize("hidden_by", ["gitmodules", "config"])
def test_a_submodule_pointer_counts_whatever_the_branch_says(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hidden_by: str
) -> None:
    """``ignore = all`` in the branch's own ``.gitmodules`` would leave the path out."""
    root = _branch(tmp_path)
    head = git(root, "rev-parse", "HEAD").strip()
    git(root, "update-index", "--add", "--cacheinfo", f"160000,{head},src/vendor")
    if hidden_by == "gitmodules":
        (root / ".gitmodules").write_text(
            '[submodule "vendor"]\n\tpath = src/vendor\n\turl = ./x\n\tignore = all\n'
        )
        git(root, "add", ".gitmodules")
    else:
        git(root, "config", "diff.ignoreSubmodules", "all")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "vendor")
    assert main(["plan", "--root", str(root), "--base", "main"]) == 0
    assert capsys.readouterr().out.startswith("Tier 1: 1 reviewer(s)")


def test_a_base_that_starts_with_a_dash_is_not_an_option(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    _moved(root)
    _commit(root)
    written = tmp_path / "written"
    assert main(["plan", "--root", str(root), f"--base=--output={written}"]) == 2
    assert not written.exists() and not list(tmp_path.glob("written*"))
    assert "Tier" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "given",
    ["src", "src/", "newdir/", ".", "./", "/etc/passwd", "../x.py", "src/../src/app.py", ""],
)
def test_paths_that_no_tier_glob_could_match_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], given: str
) -> None:
    """A folder, an absolute path or one that climbs out reads as a lower tier: not judged."""
    root = _repo(tmp_path)
    assert main(["plan", "--root", str(root), "--base", "main", "--paths", given]) == 2
    printed = capsys.readouterr()
    assert "Tier" not in printed.out and "--paths takes files relative" in printed.err


@pytest.mark.parametrize("given", ["./src/app.py", "././src/app.py", "src//app.py", "src/./new.py"])
def test_a_path_written_loosely_is_the_same_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], given: str
) -> None:
    """Also a file that does not exist yet: a plan is made before the change."""
    root = _repo(tmp_path)
    assert main(["plan", "--root", str(root), "--base", "main", "--paths", given]) == 0
    assert capsys.readouterr().out.startswith("Tier 1:")


def test_a_file_named_like_the_range_does_not_confuse_git(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without the closing ``--`` git cannot tell the range from this file, and refuses."""
    root = _branch(tmp_path)
    (root / "main...HEAD").write_text("x\n")
    _moved(root)
    _commit(root)
    assert main(["plan", "--root", str(root), "--base", "main"]) == 0
    assert capsys.readouterr().out.startswith("Tier 1:")


@pytest.mark.usefixtures("unknown_format_git")
def test_an_unknown_object_format_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    _moved(root)
    _commit(root)
    assert main(["plan", "--root", str(root), "--base", "main"]) == 2
    out, err = capsys.readouterr()
    assert "Tier" not in out
    assert "devloop council: unknown object format 'sha512'" in err
