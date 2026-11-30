"""A change is judged by the base's rules, which the branch cannot choose.

States. The rules are ``devloop.toml`` (the tier globs, ``council.require_status``,
``council.roles_dir``) and the role cards. Invariants: ``plan`` and ``report`` read both
as git objects at the base, never from working files, so nothing a branch commits or
leaves uncommitted changes its own tier or who is summoned; rules that cannot be read
are not judged (exit 2), never replaced by the branch's own; the working tree's rules
are a labelled preview that cannot be posted.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from conftest import git
from test_council_report import _repo, _text

import devloop.council
from devloop.council import main
from devloop.git import git as real_git

LOWERED = '[framework]\nversion = "0.6"\n\n[tiers]\n1 = []\n3 = ["**"]\n'
UNREQUIRED = (
    '[framework]\nversion = "0.6"\n\n[tiers]\n1 = ["src/*"]\n\n[council]\nrequire_status = []\n'
)


def _commit(root: Path, message: str = "change") -> str:
    """Commit everything and return the new head."""
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD").strip()


def _branch(tmp_path: Path) -> Path:
    """Return a repository on a branch off ``main`` that has edited a tier-1 file."""
    root = _repo(tmp_path)
    git(root, "checkout", "-q", "-b", "feature")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    return root


def _plan(root: Path, *extra: str) -> list[str]:
    """Return the arguments of ``plan`` against ``main``."""
    return ["plan", "--root", str(root), "--base", "main", *extra]


def test_a_branch_that_lowers_its_own_tier_is_judged_by_the_base(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    base = git(root, "rev-parse", "main").strip()
    (root / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root)
    assert main(_plan(root)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Tier 1: 1 reviewer(s)") and out[1] == "- core: architect (Architect)"
    assert out[-2] == f"Rules: devloop.toml and 1 role card(s) at main ({base[:7]})."
    assert out[-1] == (
        "This change edits the rules; it is judged by the base's. "
        "--rules worktree previews the new ones."
    )


def test_the_working_tree_s_rules_are_a_labelled_preview(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    (root / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root)
    assert main(_plan(root, "--rules", "worktree")) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Tier 3:")
    assert out[-1] == (
        "Rules: the working tree's devloop.toml and role cards: a preview, not what CI judges by."
    )


def test_a_branch_that_no_longer_requires_the_status_still_needs_a_council(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With the base's rules a stale report is pending; by the branch's own, "not required"."""
    root = _branch(tmp_path)
    (root / "devloop.toml").write_text(UNREQUIRED, encoding="utf-8")
    _commit(root)
    report = tmp_path / "review-pr12.md"
    report.write_text(_text(reviewers='["core"]'), encoding="utf-8")  # another head
    argv = ["report", "--root", str(root), "--base", "main", "--report", str(report)]
    assert main(argv) == 1
    assert "pending" in capsys.readouterr().out
    assert main([*argv, "--rules", "worktree"]) == 0
    assert "not required" in capsys.readouterr().out


def test_a_branch_that_deletes_the_role_cards_still_summons_them(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    (root / "devloop" / "council" / "architect.md").unlink()
    _commit(root)
    assert main(_plan(root)) == 0
    assert "- core: architect (Architect)" in capsys.readouterr().out
    assert main(_plan(root, "--rules", "worktree")) == 0
    assert "Tier 1: 0 reviewer(s)" in capsys.readouterr().out


def test_uncommitted_rules_change_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    _commit(root)
    (root / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    (root / "devloop" / "council" / "architect.md").write_text("not a card\n", encoding="utf-8")
    assert main(_plan(root)) == 0
    assert capsys.readouterr().out.startswith("Tier 1: 1 reviewer(s)")


def test_paths_given_by_hand_are_judged_by_the_base_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    (root / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root)
    assert main(_plan(root, "--paths", "src/app.py")) == 0
    assert capsys.readouterr().out.startswith("Tier 1: 1 reviewer(s)")


def test_a_linked_worktree_reads_the_same_base(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(tmp_path)
    linked = tmp_path / "linked"
    git(root, "worktree", "add", "-q", "-b", "feature", str(linked))
    (linked / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    (linked / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(linked)
    assert main(_plan(linked)) == 0
    assert capsys.readouterr().out.startswith("Tier 1: 1 reviewer(s)")


def test_a_base_that_cannot_be_read_is_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never the branch's own rules instead: exit 2, and what to run next."""
    root = _branch(tmp_path)
    (root / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(root), "--base", "origin/main"]) == 2
    printed = capsys.readouterr()
    assert "Tier" not in printed.out
    assert "the rules cannot be read at origin/main" in printed.err
    assert "git fetch" in printed.err and "--rules worktree" in printed.err


def _weird_base(root: Path, make: str) -> None:
    """Commit a base, on the branch ``weird``, whose rules are not plain files."""
    git(root, "checkout", "-q", "-b", "weird", "main")
    if make == "config-is-a-link":
        (root / "real.toml").write_text((root / "devloop.toml").read_text(), encoding="utf-8")
        (root / "devloop.toml").unlink()
        (root / "devloop.toml").symlink_to("real.toml")
    elif make == "card-is-a-link":
        card = root / "devloop" / "council" / "architect.md"
        (root / "elsewhere.md").write_text(card.read_text(), encoding="utf-8")
        card.unlink()
        card.symlink_to("../../elsewhere.md")
    elif make == "card-is-invalid":
        (root / "devloop" / "council" / "architect.md").write_text("no frontmatter\n")
    elif make == "no-config":
        (root / "devloop.toml").unlink()
    _commit(root, "weird")
    git(root, "checkout", "-q", "-b", "feature", "main")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    _commit(root)


@pytest.mark.parametrize(
    ("make", "says"),
    [
        ("config-is-a-link", "devloop.toml at weird is not a regular file"),
        ("card-is-a-link", "devloop/council/architect.md at weird is not a regular file"),
        ("card-is-invalid", "devloop/council/architect.md"),
        ("no-config", "the rules cannot be read at weird"),
    ],
)
def test_rules_that_are_not_plain_files_at_the_base_are_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], make: str, says: str
) -> None:
    root = _repo(tmp_path)
    _weird_base(root, make)
    assert main(["plan", "--root", str(root), "--base", "weird"]) == 2
    printed = capsys.readouterr()
    assert "Tier" not in printed.out and says in printed.err


def test_a_git_failure_listing_the_cards_is_not_an_empty_council(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder that is really absent at the base summons nobody; a failed read is not that."""
    root = _branch(tmp_path)
    _commit(root)

    def flaky(where: Path, *args: str) -> str:
        if "ls-tree" in args and any("council" in arg for arg in args):
            raise subprocess.CalledProcessError(128, "git ls-tree")
        return real_git(where, *args)

    monkeypatch.setattr(devloop.council, "git", flaky)
    assert main(_plan(root)) == 2
    assert "Tier" not in capsys.readouterr().out


def test_a_base_with_no_council_folder_summons_nobody(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(tmp_path)
    git(root, "checkout", "-q", "-b", "bare", "main")
    (root / "devloop" / "council" / "architect.md").unlink()
    _commit(root, "no council")
    git(root, "checkout", "-q", "-b", "feature", "main")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(root), "--base", "bare"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Tier 1: 0 reviewer(s)") and "0 role card(s) at bare" in out


def test_a_preview_cannot_be_posted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _branch(tmp_path)
    _commit(root)
    argv = ["report", "--root", str(root), "--post", "--pr", "7", "--rules", "worktree"]
    assert main(argv) == 2
    assert "--rules worktree is a preview and cannot be posted" in capsys.readouterr().err
