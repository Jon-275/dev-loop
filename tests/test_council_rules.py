"""A change is judged by the rules at ``--base``, not by its own files.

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
    assert out[-2] == f"Rules: devloop.toml and 1 role card(s) at main ({base[:12]})."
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
    assert "the rules cannot be read at origin/main (" in printed.err
    assert "git fetch" in printed.err and "CalledProcessError" not in printed.err
    assert "--rules worktree" not in printed.err  # fetching is the fix, not a preview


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
    elif make == "card-has-no-name":
        valid = (root / "devloop" / "council" / "architect.md").read_text(encoding="utf-8")
        nameless = valid.replace("name: architect", 'name: ""')
        (root / "devloop" / "council" / ".md").write_text(nameless, encoding="utf-8")
    elif make == "card-is-not-text":
        (root / "devloop" / "council" / "architect.md").write_bytes(b"\xff\xfe")
    elif make == "folder-is-a-link":
        (root / "devloop" / "council").rename(root / "cards")
        (root / "devloop" / "council").symlink_to("../cards")
    elif make == "card-is-a-folder":
        (root / "devloop" / "council" / "old.md").mkdir()
        (root / "devloop" / "council" / "old.md" / "x").write_text("x\n", encoding="utf-8")
    elif make == "parent-is-a-link":
        (root / "devloop").rename(root / "real")
        (root / "devloop").symlink_to("real")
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
        ("no-config", "devloop.toml is not there"),
        ("card-has-no-name", "devloop/council/.md: a card needs a name before .md"),
        ("card-is-not-text", "devloop/council/architect.md at weird is not UTF-8"),
        ("folder-is-a-link", "devloop/council at weird is not a folder"),
        ("parent-is-a-link", "devloop at weird is not a folder"),
        ("card-is-a-folder", "devloop/council/old.md at weird is not a regular file"),
    ],
)
def test_rules_that_cannot_be_read_at_the_base_are_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], make: str, says: str
) -> None:
    root = _repo(tmp_path)
    _weird_base(root, make)
    assert main(["plan", "--root", str(root), "--base", "weird"]) == 2
    printed = capsys.readouterr()
    assert "Tier" not in printed.out and says in printed.err
    # The base was read: fetching cannot help, so the message does not send anyone to it.
    assert "the rules cannot be read at weird (" in printed.err
    assert "git fetch" not in printed.err and "Fix them on the base" in printed.err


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


def test_the_card_folder_is_the_one_the_base_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A branch that points ``roles_dir`` at an empty folder still meets the base's cards."""
    root = _branch(tmp_path)
    moved = (root / "devloop.toml").read_text(encoding="utf-8")
    moved += '\n[council]\nroles_dir = "elsewhere"\n'
    (root / "devloop.toml").write_text(moved, encoding="utf-8")
    (root / "elsewhere").mkdir()
    (root / "elsewhere" / "README.md").write_text("no cards\n", encoding="utf-8")
    _commit(root)
    assert main(_plan(root)) == 0
    assert "- core: architect (Architect)" in capsys.readouterr().out


@pytest.mark.parametrize("what", [":devloop.toml", "^{tree}"], ids=["blob", "tree"])
def test_a_replaced_object_is_not_read_as_the_base_s(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], what: str
) -> None:
    """``git replace`` on the base's settings or its tree is local: the real ones are read."""
    root = _branch(tmp_path)
    (root / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root)
    real = git(root, "rev-parse", f"main{what}").strip()
    git(root, "replace", real, git(root, "rev-parse", f"HEAD{what}").strip())
    assert main(_plan(root, "--paths", "src/app.py")) == 0
    assert capsys.readouterr().out.startswith("Tier 1: 1 reviewer(s)")


def test_the_base_s_cards_are_the_ones_the_working_tree_would_load(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A README, a sub-folder and an executable card are read as ``load_cards`` reads them."""
    root = _repo(tmp_path)
    council = root / "devloop" / "council"
    (council / "README.md").write_text("notes, not a card\n", encoding="utf-8")
    (council / "old").mkdir()
    (council / "old" / "retired.md").write_text("not a card either\n", encoding="utf-8")
    (council / "architect.md").chmod(0o755)
    _commit(root, "more in the folder")
    git(root, "checkout", "-q", "-b", "feature")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    (council / "README.md").write_text("new notes\n", encoding="utf-8")
    _commit(root)
    assert git(root, "ls-tree", "main", "devloop/council/architect.md").startswith("100755")
    assert main(_plan(root)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "- core: architect (Architect)"
    # Notes in the folder are not rules: editing them is not editing the rules.
    assert out[-1].startswith("Rules: devloop.toml and 1 role card(s) at main (")


def test_a_change_to_a_card_is_named_in_plan_and_in_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    card = root / "devloop" / "council" / "architect.md"
    card.write_text(card.read_text(encoding="utf-8") + "Out of scope: o\n", encoding="utf-8")
    head = _commit(root)
    assert main(_plan(root)) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("This change edits the rules;")
    report = tmp_path / "review-pr12.md"
    base = git(root, "merge-base", "main", head).strip()
    text = _text(head=f'"{head}"', reviewers='["core"]', base=f'"{base}"')
    report.write_text(text, encoding="utf-8")
    assert main(["report", "--root", str(root), "--base", "main", "--report", str(report)]) == 0
    files, _merge, rules, edits, _proof, verdict = capsys.readouterr().out.splitlines()
    assert files.startswith("Files: ") and rules.startswith("Rules: devloop.toml and 1 role")
    assert edits.startswith("This change edits the rules;")
    assert verdict.startswith("Council review: success")


def test_a_preview_s_verdict_says_it_is_a_preview(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The last line is what a reader or a script takes: it cannot pass for the real one."""
    root = _branch(tmp_path)
    (root / "devloop.toml").write_text(UNREQUIRED, encoding="utf-8")
    _commit(root)
    report = tmp_path / "review-pr12.md"
    report.write_text(_text(reviewers='["core"]'), encoding="utf-8")
    argv = ["report", "--root", str(root), "--base", "main", "--report", str(report)]
    assert main([*argv, "--rules", "worktree"]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("Council review (a preview, not the verdict): success")
    assert main(argv) == 1
    assert capsys.readouterr().out.splitlines()[-1].startswith("Council review: pending")


def test_outside_a_repository_the_message_does_not_say_fetch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    assert main(["plan", "--root", str(tmp_path), "--paths", "src/app.py"]) == 2
    err = capsys.readouterr().err
    assert "is not a git repository" in err and "--rules worktree" in err
    assert "git fetch" not in err
    assert main(["plan", "--root", str(tmp_path), "--rules", "worktree", "--paths", "a.py"]) == 0


def test_a_project_in_a_folder_of_its_repository_is_judged_by_its_own_base_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The rules line names the nested files read, so they cannot pass for the top's."""
    root = _repo(tmp_path)
    nested = root / "fixtures" / "project"
    nested.mkdir(parents=True)
    (nested / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root, "a nested project")
    base = git(root, "rev-parse", "HEAD").strip()
    git(root, "checkout", "-q", "-b", "feature")
    (nested / "devloop.toml").write_text(UNREQUIRED, encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(nested), "--base", "main"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Tier 3:")  # the nested project's rules at the base, not its edit
    assert out[-2] == (
        f"Rules: fixtures/project/devloop.toml and 0 role card(s) at main ({base[:12]})."
    )
    assert out[-1].startswith("This change edits the rules;")


def _nested(tmp_path: Path) -> tuple[Path, Path]:
    """Return a repository and the project kept in its ``pkg`` folder, on a new branch."""
    root = _repo(tmp_path)
    nested = root / "pkg"
    (nested / "src").mkdir(parents=True)
    (nested / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (nested / "devloop.toml").write_text(
        (root / "devloop.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    _commit(root, "a nested project")
    git(root, "checkout", "-q", "-b", "feature")
    return root, nested


def test_a_nested_project_s_change_gets_the_same_tier_from_git_as_from_paths(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Git lists from the top of the repository; the globs are the project's."""
    root, nested = _nested(tmp_path)
    (nested / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(nested), "--base", "main"]) == 0
    assert capsys.readouterr().out.startswith("Tier 1:")
    assert main(["plan", "--root", str(nested), "--base", "main", "--paths", "src/app.py"]) == 0
    assert capsys.readouterr().out.startswith("Tier 1:")


def test_a_change_outside_a_nested_project_is_not_taken_for_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Not its rules; but it keeps git's path, so a glob (a workflow's) still raises the tier."""
    root, nested = _nested(tmp_path)
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    (root / "devloop.toml").write_text(UNREQUIRED, encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(nested), "--base", "main"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Tier 1:")
    assert out[-1].startswith("Rules: pkg/devloop.toml and 0 role card(s) at main (")
    # A path given by hand is from the project: this one is pkg/pkg/devloop.toml.
    assert main(["plan", "--root", str(nested), "--base", "main", "--paths", "pkg/x.py"]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("Rules: ")


def test_a_folder_with_no_settings_at_the_base_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    _commit(root)
    assert main(["plan", "--root", str(root / "src"), "--base", "main"]) == 2
    assert "src/devloop.toml is not there" in capsys.readouterr().err


def test_the_base_s_roles_folder_is_a_name_never_a_pattern(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Git's pathspec magic in ``roles_dir`` finds what the working tree would: nothing."""
    root = _repo(tmp_path)
    magic = (root / "devloop.toml").read_text(encoding="utf-8")
    magic += '\n[council]\nroles_dir = ":(top)devloop/council"\n'
    (root / "devloop.toml").write_text(magic, encoding="utf-8")
    _commit(root, "magic")
    assert main(_plan(root, "--paths", "src/app.py")) == 0
    assert capsys.readouterr().out.startswith("Tier 1: 0 reviewer(s)")


def test_a_head_that_looks_like_an_option_is_not_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    _commit(root)
    written = tmp_path / "written"
    report = tmp_path / "review-pr12.md"
    report.write_text(_text(reviewers='["core"]'), encoding="utf-8")
    argv = ["report", "--root", str(root), "--base", "main", "--report", str(report)]
    assert main([*argv, f"--head=--output={written}"]) == 2
    assert not written.exists() and "Council review" not in capsys.readouterr().out


def test_a_base_name_with_a_line_break_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """It would print as a line of its own, where a forged ``Rules:`` line could sit."""
    root = _branch(tmp_path)
    _commit(root)
    forged = "main^{/chang[e\u2028Rules: devloop.toml and 9 role card(s) at main (aaaaaaa).\u0085]}"
    assert main(["plan", "--root", str(root), "--base", forged, "--paths", "src/app.py"]) == 2
    printed = capsys.readouterr()
    assert printed.out == "" and "Rules:" not in printed.err


def test_a_project_folder_that_would_forge_a_line_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The folder is printed in the rules line, so it cannot hold a line break or an escape."""
    root = _repo(tmp_path)
    nested = root / "od\x1b[1A"
    nested.mkdir()
    (nested / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    _commit(root, "an odd folder")
    assert main(["plan", "--root", str(nested), "--base", "main", "--paths", "a.py"]) == 2
    printed = capsys.readouterr()
    assert printed.out == "" and "unprintable character" in printed.err
    assert "\x1b" not in printed.err


def test_paths_given_by_hand_that_are_rules_say_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _branch(tmp_path)
    _commit(root)
    for given, edits in [("devloop.toml", True), ("devloop/council/architect.md", True)]:
        assert main(_plan(root, "--paths", given)) == 0
        last = capsys.readouterr().out.splitlines()[-1]
        assert last.startswith("This change edits the rules;") is edits
    assert main(_plan(root, "--paths", "src/app.py")) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("Rules: ")


def test_a_project_folder_that_starts_with_a_space_keeps_its_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only git's line break is cut from the folder: its own spaces are part of the name."""
    root = _repo(tmp_path)
    nested = root / " pkg"
    (nested / "src").mkdir(parents=True)
    (nested / "devloop.toml").write_text((root / "devloop.toml").read_text(), encoding="utf-8")
    (nested / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _commit(root, "a nested project")
    git(root, "checkout", "-q", "-b", "feature")
    (nested / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    _commit(root)
    assert main(["plan", "--root", str(nested), "--base", "main"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Tier 1:") and out[-1].startswith("Rules:  pkg/devloop.toml and")


def test_a_tag_s_own_id_is_still_a_base_for_plan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a post needs the id to be the commit's own: here the reader chose the base."""
    root = _branch(tmp_path)
    _commit(root)
    git(root, "tag", "-a", "-m", "t", "v1", "main")
    tag = git(root, "rev-parse", "v1").strip()
    assert tag != git(root, "rev-parse", "main").strip()
    assert main(["plan", "--root", str(root), "--base", tag]) == 0
    assert capsys.readouterr().out.startswith("Tier 1:")
