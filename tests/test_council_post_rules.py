"""``report --post`` judges by the default branch's rules, as GitHub names its tip.

States. The rules are ``devloop.toml`` and the role cards. A run knows three commits: the
tip GitHub names for the default branch, the commit checked out, and the pull request's
head. Invariants: a status that is posted was judged by the rules at the tip, read as
git objects, or (CI's own status only) at a checkout GitHub says is behind the tip with
no rule file changed between them; never by working files, a local ref or an older
commit's weaker rules. A run that cannot do that posts no pass: CI leaves "could not
check" unless a verdict stands, a maintainer posts nothing, and the exit code is 2.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from pathlib import Path

import pytest
from budgets import quiet
from conftest import git
from test_council_rules import LOWERED
from test_council_status import BASE, CARD, Fake, _fork, _report

from devloop import council_status
from devloop.council import CouncilError, main
from devloop.council_report import NOT_REQUIRED
from devloop.council_status import COULD_NOT_CHECK, Api, default_rules
from devloop.git import git as real_git

STRONG = '[framework]\nversion = "0.6"\n\n[tiers]\n1 = ["src/*"]\n'


@dataclass
class World:
    """One repository's history, and clones that hold different parts of it."""

    weak: str  #: the oldest commit: rules that call every change tier 3
    strong: str  #: the next: ``src/*`` is tier 1
    tip: str  #: the default branch's tip: the same rules, one more change
    old_weak: Path  #: a clone made before the tip, checked out at ``weak``
    old_same: Path  #: a clone made before the tip, checked out at ``strong``
    branch: Path  #: a clone with the tip, on a branch that lowers its own rules
    plain: Path  #: a folder that is not a repository, with lowered rules in it


def _commit(root: Path, message: str) -> str:
    """Commit everything and return the new head."""
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD").strip()


def _world(tmp_path: Path) -> World:
    """Build the history weak, strong, tip, and the four places a post can run from."""
    origin = tmp_path / "origin"
    (origin / "devloop" / "council").mkdir(parents=True)
    (origin / "src").mkdir()
    (origin / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    (origin / "devloop" / "council" / "architect.md").write_text(CARD, encoding="utf-8")
    (origin / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(origin, "init", "-q", "-b", "main")
    weak = _commit(origin, "weak rules")
    (origin / "devloop.toml").write_text(STRONG, encoding="utf-8")
    strong = _commit(origin, "strong rules")
    for name in ("old_weak", "old_same"):
        git(tmp_path, "clone", "-q", str(origin), name)
    git(tmp_path / "old_weak", "checkout", "-q", "--detach", weak)
    (origin / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    tip = _commit(origin, "the tip")
    branch = tmp_path / "branch"
    git(tmp_path, "clone", "-q", str(origin), "branch")
    git(branch, "checkout", "-q", "-b", "feature")
    (branch / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    (branch / "devloop" / "council" / "architect.md").unlink()
    _commit(branch, "lower my own rules")
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "devloop.toml").write_text(LOWERED, encoding="utf-8")
    return World(weak, strong, tip, tmp_path / "old_weak", tmp_path / "old_same", branch, plain)


def _ahead(old: str, files: list[str], **other: object) -> dict[str, object]:
    """Return GitHub's comparison when ``old`` is one commit behind, with ``files`` changed."""
    reply: dict[str, object] = {
        "status": "ahead",
        "ahead_by": 1,
        "behind_by": 0,
        "merge_base_commit": {"sha": old},
        "files": [{"filename": name} for name in files],
    }
    return {**reply, **other}


def _post(
    root: Path,
    fake: Fake,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    ci: bool = False,
    report: bool = False,
    outputs: Path | None = None,
) -> int:
    """Run ``devloop council report --post`` in ``root`` against ``fake``; return its code."""
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    if outputs is not None:
        monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    if ci:
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(
        council_status, "Api", lambda token, repo: Api(token, repo, send=fake, budget=quiet())
    )
    argv = ["report", "--root", str(root), "--post", "--pr", "7", "--repo", "o/r"]
    if report:
        (tmp_path / "review-pr7.md").write_text(_report(), encoding="utf-8")
        argv += ["--report", str(tmp_path / "review-pr7.md")]
    return main(argv)


def _fake(world: World, **settings: object) -> Fake:
    """Return a GitHub whose default branch's tip is the world's, changing ``src/app.py``."""
    fake = Fake(["src/app.py"])
    fake.tip = {"sha": world.tip}
    for name, value in settings.items():
        setattr(fake, name, value)
    return fake


def test_a_branch_that_lowers_its_rules_is_posted_by_the_default_branch_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The headline case: from the branch's own checkout the post was "not required"."""
    world = _world(tmp_path)
    fake = _fake(world)
    assert _post(world.branch, fake, monkeypatch, tmp_path) == 1
    assert [body["state"] for body in fake.posted] == ["pending"]
    rules = (
        f"Rules: devloop.toml and 1 role card(s) at the default branch's tip ({world.tip[:12]})."
    )
    assert rules in capsys.readouterr().out
    (world.branch / "devloop.toml").write_text("not [toml", encoding="utf-8")  # never read
    assert _post(world.branch, fake, monkeypatch, tmp_path, report=True) == 0
    assert fake.posted[-1]["state"] == "success" and "safe" in fake.posted[-1]["description"]


@pytest.mark.parametrize("ci", [False, True], ids=["by-hand", "ci-env-set-by-hand"])
def test_a_report_is_never_posted_by_a_checkout_that_lacks_the_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], ci: bool
) -> None:
    """A maintainer's verdict needs the tip itself: the fix is a fetch, and nothing is posted."""
    world = _world(tmp_path)
    fake = _fake(world, compare=_ahead(world.weak, ["src/app.py"]))
    assert _post(world.old_weak, fake, monkeypatch, tmp_path, ci=ci, report=True) == 2
    # The one comparison read is the pull request's own; the checkout's is never asked for.
    assert fake.posted == []
    assert [BASE in url for url in fake.gets if "/compare/" in url] == [True]
    said = capsys.readouterr().out
    assert "git fetch" in said and world.tip[:12] in said and "--rules worktree" not in said


def test_ci_behind_the_tip_with_the_same_rules_judges_by_its_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The default branch moved under the run, but not its rules: no re-run is needed."""
    world = _world(tmp_path)
    fake = _fake(world, compare=_ahead(world.strong, ["src/app.py"]))
    assert _post(world.old_same, fake, monkeypatch, tmp_path, ci=True) == 1
    assert [body["state"] for body in fake.posted] == ["pending"]
    assert any(url.endswith(f"/compare/{world.strong}...{world.tip}") for url in fake.gets)
    said = capsys.readouterr().out
    assert world.strong[:12] in said and world.tip[:12] in said and "behind" in said


def _not_behind(world: World) -> dict[str, object]:
    """Return every comparison that does not prove "behind the tip, with the same rules"."""
    good = _ahead(world.strong, ["src/app.py"])
    return {
        "diverged": {**good, "status": "diverged", "behind_by": 1},
        "behind": {**good, "status": "behind", "behind_by": 1, "ahead_by": 0},
        "identical": {**good, "status": "identical", "ahead_by": 0},
        "only-the-word-behind": {**good, "status": "behind"},
        "also-behind": {**good, "behind_by": 1},
        "behind-by-false": {**good, "behind_by": False},
        "behind-by-text": {**good, "behind_by": "0"},
        "ahead-by-nothing": {**good, "ahead_by": 0},
        "another-merge-base": {**good, "merge_base_commit": {"sha": world.weak}},
        "no-files": {k: v for k, v in good.items() if k != "files"},
        "a-file-with-no-name": {**good, "files": [{"status": "modified"}]},
        "cut-short": {**good, "files": [{"filename": f"f{n}"} for n in range(300)]},
        "settings-changed": _ahead(world.strong, ["devloop.toml"]),
        "folder-became-a-link": _ahead(world.strong, ["devloop/council"]),
        "folder-above-changed": _ahead(world.strong, ["devloop"]),
        "card-renamed": {
            **good,
            "files": [{"filename": "x.md", "previous_filename": "devloop/council/architect.md"}],
        },
        "not-an-object": ["ahead"],
    }


NOT_BEHIND = [
    "diverged",
    "behind",
    "identical",
    "only-the-word-behind",
    "also-behind",
    "behind-by-false",
    "behind-by-text",
    "ahead-by-nothing",
    "another-merge-base",
    "no-files",
    "a-file-with-no-name",
    "cut-short",
    "settings-changed",
    "folder-became-a-link",
    "folder-above-changed",
    "card-renamed",
    "not-an-object",
]


@pytest.mark.parametrize("case", NOT_BEHIND)
def test_ci_that_cannot_prove_its_checkout_has_the_tip_s_rules_does_not_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    world = _world(tmp_path)
    assert sorted(_not_behind(world)) == sorted(NOT_BEHIND)
    fake = _fake(world, compare=_not_behind(world)[case])
    assert _post(world.old_same, fake, monkeypatch, tmp_path, ci=True) == 2
    assert [body["description"] for body in fake.posted] == [COULD_NOT_CHECK]


def test_an_old_commit_s_weaker_rules_never_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checking out an old default-branch commit and calling it CI is not a way to pass."""
    world = _world(tmp_path)
    fake = _fake(world, compare=_ahead(world.weak, ["devloop.toml", "src/app.py"]))
    assert _post(world.old_weak, fake, monkeypatch, tmp_path, ci=True) == 2
    assert [body["description"] for body in fake.posted] == [COULD_NOT_CHECK]
    fake.fail = "/compare/"
    assert _post(world.old_weak, fake, monkeypatch, tmp_path, ci=True) == 2
    assert all(body["state"] == "failure" for body in fake.posted)


def _named_like(world: World, digits: int) -> str:
    """Make a local branch at the weak commit whose name is ``digits`` hex digits."""
    name = "c" * digits
    git(world.branch, "branch", name, world.weak)
    return name


@pytest.mark.parametrize(
    "tip",
    ["not-an-object", "no-sha", "upper", "short", "ref-of-50", "ref-of-64", "a-tag"],
)
def test_a_tip_that_is_not_that_commit_here_does_not_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tip: str
) -> None:
    """A full lowercase id that git resolves to itself, or nothing is judged."""
    world = _world(tmp_path)
    git(world.branch, "tag", "-a", "-m", "t", "old", world.weak)
    replies: dict[str, object] = {
        "not-an-object": [world.tip],
        "no-sha": {"commit": world.tip},
        "upper": {"sha": world.tip.upper()},
        "short": {"sha": world.tip[:39]},
        "ref-of-50": {"sha": _named_like(world, 50)},
        "ref-of-64": {"sha": _named_like(world, 64)},
        "a-tag": {"sha": git(world.branch, "rev-parse", "old").strip()},
    }
    fake = _fake(world, tip=replies[tip])
    assert _post(world.branch, fake, monkeypatch, tmp_path, report=True) == 2
    assert fake.posted == []
    assert _post(world.branch, fake, monkeypatch, tmp_path, ci=True) == 2
    assert [body["description"] for body in fake.posted] == [COULD_NOT_CHECK]


def test_rules_that_cannot_be_read_at_the_tip_leave_a_verdict_standing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _world(tmp_path)
    (world.branch / "devloop.toml").unlink()
    broken = _commit(world.branch, "no settings")
    fake = _fake(world, tip={"sha": broken})
    assert _post(world.branch, fake, monkeypatch, tmp_path, ci=True) == 2
    assert [body["description"] for body in fake.posted] == [COULD_NOT_CHECK]
    said = capsys.readouterr().out
    assert "devloop.toml is not there" in said and "on the default branch" in said
    assert "--base" not in said and "--rules worktree" not in said
    standing = _fake(world, tip={"sha": broken}, current="success")
    assert _post(world.branch, standing, monkeypatch, tmp_path, ci=True) == 2
    assert _post(world.branch, standing, monkeypatch, tmp_path, report=True) == 2
    assert standing.posted == []


@pytest.mark.parametrize("error", [FileNotFoundError("git"), None], ids=["no-git", "no-repo"])
def test_git_failing_is_could_not_check_with_a_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    """The workflow is always told a result: with none it would overwrite a verdict."""
    world = _world(tmp_path)
    fake = _fake(world)
    if error is not None:

        def broken(*args: object) -> str:
            raise error

        monkeypatch.setattr(council_status, "git", broken)
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    assert _post(world.plain, fake, monkeypatch, tmp_path, ci=True, outputs=out) == 2
    assert "result=could-not-check" in out.read_text(encoding="utf-8")
    assert [body["description"] for body in fake.posted] == [COULD_NOT_CHECK]


def test_a_file_name_git_cannot_decode_is_could_not_check_with_a_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import devloop.council

    world = _world(tmp_path)

    def odd(where: Path, *args: str) -> str:
        if "ls-tree" in args and any("council" in arg for arg in args):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return real_git(where, *args)

    monkeypatch.setattr(devloop.council, "git", odd)
    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    standing = _fake(world, current="success")
    assert _post(world.branch, standing, monkeypatch, tmp_path, ci=True, outputs=out) == 2
    assert "result=could-not-check" in out.read_text(encoding="utf-8") and standing.posted == []


def test_outside_a_repository_a_post_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = _world(tmp_path)
    fake = _fake(world)
    assert _post(world.plain, fake, monkeypatch, tmp_path, report=True) == 2
    said = capsys.readouterr().out
    assert "is not a git repository" in said and "git fetch" not in said and fake.posted == []


def test_a_nested_project_s_own_rule_change_stops_ci_using_its_checkout(tmp_path: Path) -> None:
    """Between the checkout and the tip, the rule files that count are the project's own."""
    world = _world(tmp_path)
    nested = world.old_same / "pkg"
    nested.mkdir()
    (nested / "devloop.toml").write_text(STRONG, encoding="utf-8")
    here = _commit(world.old_same, "a nested project")
    fake = _fake(world, tip={"sha": "d" * 40}, compare=_ahead(here, ["devloop.toml"]))
    api = Api("t", "o/r", send=fake, budget=quiet())
    assert default_rules(api, nested, fallback=True).below == "pkg/"
    fake.compare = _ahead(here, ["pkg/devloop.toml"])
    with pytest.raises(CouncilError, match="rules changed during this run"):
        default_rules(api, nested, fallback=True)


def test_a_status_that_is_not_due_reads_no_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _world(tmp_path)
    fake = _fork(shared=1)
    assert _post(world.branch, fake, monkeypatch, tmp_path, ci=True) == 0
    assert fake.posted == [] and not any(url.endswith("/commits/HEAD") for url in fake.gets)


def test_whatever_happens_no_pass_comes_from_rules_that_are_not_the_tip_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end state, over where it runs, who runs it, what GitHub says and what stands.

    By the tip's rules the change is tier 1: CI's own status is pending, and a safe
    report passes. A pass by anything else would say "not required".
    """
    world = _world(tmp_path)
    places = {
        "branch": world.branch,
        "old_same": world.old_same,
        "old_weak": world.old_weak,
        "plain": world.plain,
    }
    since = {world.strong: ["src/app.py"], world.weak: ["devloop.toml", "src/app.py"]}
    compares = {  # GitHub's word is the truth here: what really changed up to the tip
        "true": lambda old: _ahead(old, since.get(old, [])),
        "rules-changed": lambda old: _ahead(old, ["devloop.toml"]),
        "diverged": lambda old: {**_ahead(old, []), "status": "diverged", "behind_by": 2},
    }
    for place, ci, report, compare, standing in itertools.product(
        places, [False, True], [False, True], compares, [None, "success"]
    ):
        old = {"old_same": world.strong, "old_weak": world.weak}.get(place, world.tip)
        fake = _fake(world, compare=compares[compare](old), current=standing)
        code = _post(places[place], fake, monkeypatch, tmp_path, ci=ci, report=report)
        case = (place, ci, report, compare, standing)
        judged = place == "branch" or (
            ci and not report and place == "old_same" and compare == "true"
        )
        assert not any(NOT_REQUIRED in body["description"] for body in fake.posted), case
        if not judged:
            assert code == 2, case
            assert all(body["description"] == COULD_NOT_CHECK for body in fake.posted), case
            assert not fake.posted or (not report and standing is None), case
        elif report:
            assert code == 0 and [body["state"] for body in fake.posted] == ["success"], case
        elif standing:
            assert code == 0 and fake.posted == [], case  # the verdict on the head is kept
        else:
            assert code == 1 and [body["state"] for body in fake.posted] == ["pending"], case


def test_a_nested_project_s_files_are_matched_from_its_folder_when_posting() -> None:
    """GitHub lists from the top of the repository, as git does."""
    from test_council_status import CARDS, TIERED

    from devloop.council import Rules
    from devloop.council_status import publish

    def posted(files: list[str]) -> str:
        fake = Fake(files)
        api = Api("t", "o/r", send=fake, budget=quiet())
        rules = Rules(TIERED, CARDS, "Rules: fixed", " pkg/")
        publish(api, 7, lambda: rules, None, "run")
        return str(fake.posted[-1]["description"])

    assert NOT_REQUIRED in posted([" pkg/docs/x.md"])
    assert NOT_REQUIRED not in posted([" pkg/src/app.py"])
    assert NOT_REQUIRED not in posted(["src/app.py", " pkg/docs/x.md"])  # outside keeps its path
