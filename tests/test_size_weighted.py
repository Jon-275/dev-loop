"""Tests for test lines counting half in ``devloop size`` (decision 0019)."""

import json
import math
import random
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import MergeRepo, lines

from devloop.cli import main
from devloop.config import PR, Config
from devloop.size import FileCount, Size, run, verdict

CFG = replace(Config.default(version="0.1"), pr=PR(max_lines=100))
NO_API: dict[str, str] = {}


def _run(repo: Path, cfg: Config = CFG) -> tuple[int, list[str]]:
    return run("pull_request", None, repo, cfg, NO_API)


def test_test_lines_count_half_so_a_branch_raw_over_the_limit_passes(
    merge_repo: MergeRepo,
) -> None:
    code, out = _run(merge_repo({"a.py": lines(60), "tests/test_a.py": lines(80)}))
    assert code == 0
    assert out[0] == (
        "Counted: 140 changed lines (added + deleted) in 2 files: source and docs 60, "
        "tests 80 (pr.test_paths: tests/*; counted at half)."
    )
    assert out[-1] == (
        "Within the limit: 100 of 100 (source and docs 60 + tests 80 at half, rounded up)."
    )
    assert not any("label" in line for line in out)  # labels are read only when over


def test_the_test_half_is_rounded_up(merge_repo: MergeRepo, tmp_path: Path) -> None:
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps({"pull_request": {"labels": [], "number": 7}}), "utf-8")
    repo = merge_repo({"a.py": lines(100), "tests/test_a.py": lines(1)})
    code, out = run("pull_request", str(payload), repo, CFG, NO_API)
    assert code == 1
    assert out[-1].startswith(
        "This pull request counts 101 lines (source and docs 100 + tests 1 at half, "
        "rounded up; 101 changed in all), over the 100-line limit."
    )


def test_rounding_is_once_on_the_total_never_per_file(merge_repo: MergeRepo) -> None:
    """Two one-line test files are 1 line, not 2: splitting tests never lowers the figure."""
    repo = merge_repo({"a.py": lines(99), "tests/a.py": lines(1), "tests/b.py": lines(1)})
    code, out = _run(repo)
    assert code == 0
    assert out[-1].startswith("Within the limit: 100 of 100 (")


def test_test_files_are_marked_in_the_largest_files(merge_repo: MergeRepo) -> None:
    out = _run(merge_repo({"a.py": lines(5), "tests/test_a.py": lines(9)}))[1]
    assert "       9  (+9 -0)  tests/test_a.py  (tests, half)" in out
    assert "       5  (+5 -0)  a.py" in out


def test_only_paths_that_start_with_a_test_path_count_half(merge_repo: MergeRepo) -> None:
    repo = merge_repo({"src/app/tests/x.py": lines(30), "contests/x.py": lines(30)})
    out = _run(repo)[1]
    assert "source and docs 60, tests 0" in out[0]


def test_an_excluded_file_under_tests_is_excluded_not_halved(merge_repo: MergeRepo) -> None:
    cfg = replace(CFG, pr=PR(max_lines=100, exclude=("tests/data/*",)))
    repo = merge_repo({"tests/data/big.json": lines(500), "tests/test_a.py": lines(10)})
    out = _run(repo, cfg)[1]
    assert "source and docs 0, tests 10" in out[0]
    assert "Excluded: 500 lines in 1 files." in out


def test_configured_test_paths_are_used(merge_repo: MergeRepo) -> None:
    cfg = replace(CFG, pr=PR(max_lines=100, test_paths=("packages/*/tests/*",)))
    repo = merge_repo({"packages/a/tests/test_x.py": lines(40), "tests/test_y.py": lines(10)})
    out = _run(repo, cfg)[1]
    assert "source and docs 10, tests 40 (pr.test_paths: packages/*/tests/*;" in out[0]


@pytest.mark.parametrize("written", ["tests/", "./tests/*", "tests/*"])
def test_the_owners_tests_folder_is_read_in_any_usual_spelling(
    merge_repo: MergeRepo, written: str
) -> None:
    """`tests/`, as the owner wrote it, means the folder; it never halves nothing."""
    from devloop.config import parse_config

    pr = parse_config(f'[framework]\nversion = "0.1"\n[pr]\ntest_paths = ["{written}"]\n').pr
    assert pr.test_paths == ("tests/*",)
    out = _run(merge_repo({"tests/test_a.py": lines(40)}), replace(CFG, pr=pr))[1]
    assert "source and docs 0, tests 40" in out[0]


def test_no_test_paths_counts_every_line_in_full(merge_repo: MergeRepo) -> None:
    cfg = replace(CFG, pr=PR(max_lines=100, test_paths=()))
    out = _run(merge_repo({"tests/test_a.py": lines(150)}), cfg)[1]
    assert "(pr.test_paths is empty; nothing counted at half)" in out[0]
    assert "counts 150 lines" in out[-1]


def test_the_large_label_still_waives_the_weighted_figure() -> None:
    size = Size((FileCount("a.py", 300, 0), FileCount("tests/t.py", 2, 0, test=True)), ())
    code, message = verdict(size, {"large-pr-approved"}, CFG)
    assert code == 0
    assert "counts 301 lines" in message
    assert "It has the `large-pr-approved` label" in message


def test_the_weighted_figure_is_full_plus_half_the_tests_rounded_up_once() -> None:
    """For random sets of files the parts add up and the figure is never below half."""
    rng = random.Random(19)
    for _ in range(500):
        files = tuple(
            FileCount(f"f{n}", rng.randint(0, 50), rng.randint(0, 50), test=rng.random() < 0.5)
            for n in range(rng.randint(0, 8))
        )
        size = Size(files, ())
        assert size.full + size.tests == size.total
        assert size.weighted == size.full + math.ceil(size.tests / 2)
        assert size.weighted * 2 >= size.total


def test_ci_reads_test_paths_from_the_base_not_the_pull_request(
    merge_repo: MergeRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pull request that makes all of src/ a test path is still judged by the base's."""
    base_rules = '[framework]\nversion = "0.1"\n\n[pr]\nmax_lines = 100\n'
    own_rules = base_rules + 'test_paths = ["src/*"]\n'
    repo = merge_repo(
        {"devloop.toml": own_rules, "src/app.py": lines(150)}, base={"devloop.toml": base_rules}
    )
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps({"pull_request": {"labels": [], "number": 7}}), "utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(payload))
    argv = ["size", "--root", str(repo), "--event", "pull_request", "--config-from", "HEAD^1"]
    assert main(argv) == 1


def test_agents_md_says_tests_count_half_only_when_they_do() -> None:
    from devloop.agents_md import render_template

    halved = render_template(CFG)[0]["rules"]
    full = render_template(replace(CFG, pr=PR(max_lines=100, test_paths=())))[0]["rules"]
    assert "lock files excluded, test lines counting half)." in halved
    assert "lock files excluded)." in full and "counting half" not in full
