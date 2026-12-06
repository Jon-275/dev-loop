"""A pull request's ``.gitattributes`` cannot change its own size.

git reads attributes from the working tree, which in CI is the pull request's checkout.
``* -diff`` there once made every file binary, so ``git diff --numstat`` counted 0 lines
and a 1,500-line pull request passed a limit of 800. ``devloop size`` now reads
attributes from the empty tree: no ``.gitattributes`` anywhere changes the count. A file
binary by its content (one NUL byte is enough) has its lines counted as text and is
named (decision 0031), and a git too old to do this is not judged.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import MergeRepo, git, lines, pr_event
from test_size import _on_pr_branch

from devloop.config import PR, Config, ExcludeBlock
from devloop.size import run

CFG = replace(Config.default(version="0.1"), pr=PR(max_lines=800))
BIG = lines(1500)

ATTRIBUTES = {
    "-diff": "* -diff\n",
    "binary": "* binary\n",
    "diff=x": "* diff=x\n",
    "-text": "* -text\n",
}


def _ci(repo: Path, cfg: Config = CFG) -> tuple[int, list[str]]:
    """Run the CI check on ``repo``'s merge ref, with no labels to read."""
    return run("pull_request", pr_event(repo), repo, cfg, {"GITHUB_RUN_ATTEMPT": "1"})


def _local(repo: Path, cfg: Config = CFG) -> tuple[int, list[str]]:
    """Measure ``repo``'s pull request branch from where it left main."""
    return run("", None, _on_pr_branch(repo), cfg, {}, base="main^1")


def _driver(repo: Path) -> None:
    """Give the diff driver ``x`` a text conversion and call it binary, in local config."""
    git(repo, "config", "diff.x.textconv", "cat")
    git(repo, "config", "diff.x.binary", "true")


@pytest.mark.parametrize("mode", ["ci", "local"])
@pytest.mark.parametrize("attribute", sorted(ATTRIBUTES))
def test_the_pull_requests_own_attributes_do_not_change_its_count(
    merge_repo: MergeRepo, attribute: str, mode: str
) -> None:
    repo = merge_repo({"a.py": BIG, ".gitattributes": ATTRIBUTES[attribute]})
    _driver(repo)
    code, out = _ci(repo) if mode == "ci" else _local(repo)
    assert out[0].startswith("Counted: 1501 changed lines (added + deleted) in 2 files:")
    assert code == 1  # CI: the first attempt's payload has no label
    assert "over the 800-line limit" in out[-1]
    assert not any(line.startswith("Binary files") for line in out)


@pytest.mark.parametrize("mode", ["ci", "local"])
def test_the_bases_attributes_do_not_change_a_later_count(merge_repo: MergeRepo, mode: str) -> None:
    repo = merge_repo({"a.py": BIG}, base={".gitattributes": "* -diff\n"})
    out = (_ci(repo) if mode == "ci" else _local(repo))[1]
    assert out[0].startswith("Counted: 1500 changed lines (added + deleted) in 1 files:")


def test_attributes_in_a_subfolder_do_not_change_the_count(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"sub/a.py": BIG, "sub/.gitattributes": "*.py -diff\n"})
    assert _ci(repo)[1][0].startswith("Counted: 1501 changed lines")


def _bytes_pr(tmp_path: Path, files: dict[str, bytes], base: dict[str, bytes]) -> Path:
    """Build a merge ref whose pull request writes ``files`` as bytes over ``base``."""
    repo = tmp_path / "bytes-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for name, data in {"README.md": b"start\n", **base}.items():
        (repo / name).write_bytes(data)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "pr")
    for name, data in files.items():
        (repo / name).write_bytes(data)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pr")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    return repo


def test_one_nul_byte_does_not_hide_a_files_lines(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"new.js": "\0" + lines(2000)})
    ci, local = _ci(repo), _local(repo)
    assert local[0] == 1  # no labels are read locally: over the limit fails
    for out in (ci[1], local[1]):
        assert out[0].startswith("Counted: 2000 changed lines (added + deleted) in 1 files:")
        assert "over the 800-line limit" in out[-1]
        at = out.index("Binary files, their lines counted as text: 1.")
        assert out[at + 1] == "    2000  new.js"


def test_a_nul_byte_in_a_rewritten_file_does_not_hide_its_lines(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"doc.md": "a\0" + lines(2000)}, base={"doc.md": lines(2000)})
    out = _ci(repo)[1]  # only the first line changed: -1 +1, as in a text diff
    assert out[0].startswith("Counted: 2 changed lines (added + deleted) in 1 files:")
    assert "       2  (+1 -1)  doc.md" in out


def test_a_nul_byte_past_8000_bytes_still_counts(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"late.js": lines(3000) + "\0\n"})
    out = _ci(repo)[1]
    assert out[0].startswith("Counted: 3001 changed lines (added + deleted) in 1 files:")


def test_a_real_binary_file_counts_its_lines_as_text_and_is_named(tmp_path: Path) -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\xff\xfe\x80\rx\n" * 9  # 11 line ends, not UTF-8
    repo = _bytes_pr(tmp_path, {"a.py": lines(5).encode(), "img.png": png}, {})
    code, out = _ci(repo)
    assert code == 0
    assert out[0].startswith("Counted: 16 changed lines (added + deleted) in 2 files:")
    at = out.index("Binary files, their lines counted as text: 1.")
    assert out[at + 1] == "      11  img.png"


def test_a_changed_binary_file_counts_added_and_deleted_lines(tmp_path: Path) -> None:
    old = b"\0keep\n" + b"\0old\n" * 4
    new = b"\0keep\n" + b"\0new\n" * 6
    repo = _bytes_pr(tmp_path, {"blob.bin": new}, {"blob.bin": old})
    out = _ci(repo)[1]
    assert "      10  (+6 -4)  blob.bin" in out


def test_an_excluded_binary_file_is_not_counted(tmp_path: Path) -> None:
    cfg = replace(CFG, pr=PR(max_lines=800, exclude=("*.png",)))
    png = b"\x89PNG\0\n" * 2000
    repo = _bytes_pr(tmp_path, {"a.py": lines(5).encode(), "img.png": png}, {})
    code, out = _ci(repo, cfg)
    assert code == 0
    assert out[0].startswith("Counted: 5 changed lines (added + deleted) in 1 files:")
    assert "Excluded: 2000 lines in 1 files." in out  # its lines named, never shown as 0
    assert "    2000  img.png: matches pr.exclude '*.png'" in out
    assert not any(line.startswith("Binary files") for line in out)


def test_a_binary_file_turned_into_a_symlink_counts_only_its_true_lines(tmp_path: Path) -> None:
    """A type change is two patches in git: the second's headers are not lines."""
    repo = _bytes_pr(tmp_path, {"a.py": b"x\n"}, {"f.dat": b"\0\n" * 1001})
    git(repo, "checkout", "-q", "pr")
    (repo / "f.dat").unlink()
    (repo / "f.dat").symlink_to("README.md")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "symlink")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge 2", "pr")
    out = _ci(repo)[1]
    assert out[0].startswith("Counted: 1002 changed lines (added + deleted) in 1 files:")


def test_a_block_path_with_glob_characters_matches_only_itself(merge_repo: MergeRepo) -> None:
    """A sibling the block path matches as a pattern never shrinks the count."""
    start, end = "<!-- gen:start -->", "<!-- gen:end -->"
    block = ExcludeBlock(path="a[1].md", start=start, end=end)
    cfg = replace(CFG, pr=PR(max_lines=800, exclude_blocks=(block,)))
    text = f"own\n{start}\n{lines(900, 'gen')}{end}\n"
    repo = merge_repo({"a[1].md": text, "a1.md": lines(902)})
    out = _ci(repo, cfg)[1]
    assert out[0].startswith("Counted: 903 changed lines (added + deleted) in 2 files:")


def test_a_marked_block_file_made_binary_counts_in_full(merge_repo: MergeRepo) -> None:
    start, end = "<!-- gen:start -->", "<!-- gen:end -->"
    block = ExcludeBlock(path="AGENTS.md", start=start, end=end)
    cfg = replace(CFG, pr=PR(max_lines=800, exclude_blocks=(block,)))
    repo = merge_repo({"AGENTS.md": f"\0\n{start}\n{lines(900, 'gen')}{end}\n"})
    out = _ci(repo, cfg)[1]
    assert out[0].startswith("Counted: 903 changed lines (added + deleted) in 1 files:")


def test_a_marked_block_is_split_in_a_file_the_pull_request_marks_binary(
    merge_repo: MergeRepo,
) -> None:
    start, end = "<!-- gen:start -->", "<!-- gen:end -->"
    block = ExcludeBlock(path="AGENTS.md", start=start, end=end)
    cfg = replace(CFG, pr=PR(max_lines=800, exclude_blocks=(block,)))
    text = f"{lines(3, 'own')}{start}\n{lines(900, 'gen')}{end}\n"
    repo = merge_repo({"AGENTS.md": text, ".gitattributes": "AGENTS.md -diff\n"})
    code, out = _ci(repo, cfg)
    assert code == 0
    assert out[0].startswith("Counted: 4 changed lines (added + deleted) in 2 files:")
    assert "     902  AGENTS.md: the marked block, in pr.exclude_blocks" in out


def test_a_submodule_the_pull_request_hides_in_gitmodules_still_counts(
    merge_repo: MergeRepo,
) -> None:
    old, new = "1" * 40, "2" * 40
    repo = merge_repo({"a.py": lines(2)})
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{old},m")
    git(repo, "commit", "-q", "-m", "base gets a submodule")
    git(repo, "checkout", "-q", "-b", "pr2")
    (repo / ".gitmodules").write_text(
        '[submodule "m"]\n\tpath = m\n\turl = ./m\n\tignore = all\n', encoding="utf-8"
    )
    git(repo, "add", ".gitmodules")
    git(repo, "update-index", "--cacheinfo", f"160000,{new},m")
    git(repo, "commit", "-q", "-m", "pr moves it")
    code, out = run("", None, repo, CFG, {}, base="main")
    assert code == 0
    assert "       2  (+1 -1)  m" in out


def test_a_sha256_repository_is_measured_without_its_attributes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "--object-format=sha256", "-b", "main")
    (repo / "README.md").write_text("start\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "a.py").write_text(BIG, encoding="utf-8")
    (repo / ".gitattributes").write_text("* -diff\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pr")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    assert _ci(repo)[1][0].startswith("Counted: 1501 changed lines")


@pytest.fixture()
def old_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a ``git`` on ``PATH`` that refuses ``--attr-source`` as git 2.40 does."""
    real = shutil.which("git")
    assert real is not None
    folder = tmp_path / "old-bin"
    folder.mkdir()
    (folder / "git").write_text(
        "#!/bin/sh\n"
        'for arg in "$@"; do case "$arg" in --attr-source*)\n'
        '  echo "unknown option: $arg" >&2\n'
        "  echo 'usage: git [-v | --version] [-h | --help] [-C <path>]' >&2\n"
        "  exit 129 ;;\n"
        "esac; done\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.usefixtures("old_git")
@pytest.mark.parametrize("mode", ["ci", "local"])
def test_a_git_older_than_2_41_is_not_judged(merge_repo: MergeRepo, mode: str) -> None:
    repo = merge_repo({"a.py": BIG})
    code, out = _ci(repo) if mode == "ci" else _local(repo)
    assert code == (3 if mode == "ci" else 2)
    assert out[-1].startswith(
        "devloop size: not judged: git could not be read (git diff exited 129: "
        "this git does not know --attr-source; devloop size needs git 2.41 or later)"
    )


@pytest.mark.usefixtures("unknown_format_git")
@pytest.mark.parametrize("mode", ["ci", "local"])
def test_an_unknown_object_format_is_not_judged(merge_repo: MergeRepo, mode: str) -> None:
    repo = merge_repo({"a.py": BIG})
    code, out = _ci(repo) if mode == "ci" else _local(repo)
    assert code == (3 if mode == "ci" else 2)
    assert "not judged" in out[-1] and "unknown object format 'sha512'" in out[-1]
    if mode == "ci":
        assert "the check fails" in out[-1]


def test_a_binary_file_named_like_a_pattern_counts_only_itself(tmp_path: Path) -> None:
    files = {"x*.dat": b"\0\n" * 3, "xy.dat": b"\0\n" * 50}
    out = _ci(_bytes_pr(tmp_path, files, {}))[1]
    at = out.index("Binary files, their lines counted as text: 2.")
    assert out[at + 1 : at + 3] == ["       3  x*.dat", "      50  xy.dat"]


def test_a_binary_file_counts_when_the_project_is_a_subfolder(tmp_path: Path) -> None:
    """Diffs name files from the repository's top; the recount reads them from there."""
    repo = _bytes_pr(tmp_path, {"blob.bin": b"\0\n" * 1000}, {})
    (repo / "app").mkdir()
    out = _ci(repo / "app")[1]
    assert out[0].startswith("Counted: 1000 changed lines (added + deleted) in 1 files:")


def test_a_marked_block_is_split_when_the_project_is_a_subfolder(merge_repo: MergeRepo) -> None:
    start, end = "<!-- gen:start -->", "<!-- gen:end -->"
    block = ExcludeBlock(path="AGENTS.md", start=start, end=end)
    cfg = replace(CFG, pr=PR(max_lines=800, exclude_blocks=(block,)))
    repo = merge_repo({"AGENTS.md": f"{lines(3, 'own')}{start}\n{lines(900, 'gen')}{end}\n"})
    (repo / "app").mkdir()
    out = _ci(repo / "app", cfg)[1]
    assert out[0].startswith("Counted: 3 changed lines (added + deleted) in 1 files:")


@pytest.mark.parametrize("key", ["color.ui", "color.diff"])
def test_colored_diffs_in_git_config_do_not_hide_lines(tmp_path: Path, key: str) -> None:
    repo = _bytes_pr(tmp_path, {"blob.bin": b"\0\n" * 1000, "a.md": b"x\n"}, {})
    git(repo, "config", key, "always")
    out = _ci(repo)[1]
    assert out[0].startswith("Counted: 1001 changed lines (added + deleted) in 2 files:")


def test_diff_relative_in_git_config_does_not_hide_files(tmp_path: Path) -> None:
    """``diff.relative`` would limit a subfolder project's diff to that subfolder."""
    repo = _bytes_pr(tmp_path, {"blob.bin": b"\0\n" * 1000, "a.md": b"x\n"}, {})
    git(repo, "config", "diff.relative", "true")
    (repo / "app").mkdir()
    out = _ci(repo / "app")[1]
    assert out[0].startswith("Counted: 1001 changed lines (added + deleted) in 2 files:")
