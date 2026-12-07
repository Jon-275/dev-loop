"""The loop's clone: the trusted base, a task's worktree and branch, records and notes."""

from __future__ import annotations

import json
import shutil
import signal
from pathlib import Path

import pytest
from conftest import git

from devloop.run.api import Changes, Stop, WorldError
from devloop.run.judge import Interrupted
from devloop.run.local import Clone
from devloop.task_file import Task
from devloop.task_store import read_records

CARDS = Path(__file__).resolve().parents[1] / "devloop" / "council"
TASK = Task("a", "A", 2, ("src/*",), "true")


@pytest.fixture
def clone(tmp_path: Path) -> Clone:
    """Return a clone of an ``origin`` whose ``main`` has the plan, a card and a design."""
    origin, root = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(root))
    # The loop's own git takes no identity from the environment: the clone's settings
    # (or the owner's saved ones) must name one, as on a runner with none of its own.
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@example.invalid")
    (root / ".devloop" / "designs").mkdir(parents=True)
    (root / "devloop" / "council").mkdir(parents=True)
    shutil.copy(CARDS / "architect.md", root / "devloop" / "council")
    (root / "devloop.toml").write_text('[framework]\nversion = "0.14"\n', encoding="utf-8")
    (root / ".gitignore").write_text(".devloop/notes/\n", encoding="utf-8")
    plan = {
        "id": "a",
        "title": "A",
        "tier": 2,
        "files": ["src/*"],
        "acceptance": "test -f src/done",
    }
    (root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    (root / ".devloop" / "designs" / "a.md").write_text("Reviewers: architect\n")
    _commit(root)
    git(root, "push", "-q", "origin", "main")
    return Clone(root, "main")


def _commit(root: Path, name: str = "", text: str = "x") -> str:
    """Commit ``name`` with ``text`` (if any) in ``root``; return the new head."""
    if name:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "c")
    return git(root, "rev-parse", "HEAD").strip()


def test_the_trusted_commit_is_the_base_on_origin(clone: Clone) -> None:
    trusted = clone.trusted()
    assert trusted == git(clone.root, "rev-parse", "origin/main").strip()
    _commit(clone.root, "local.txt")  # a local commit is not trusted
    assert clone.trusted() == trusted


def test_a_task_gets_its_own_worktree_and_branch_from_the_base(clone: Clone) -> None:
    trusted = clone.trusted()
    assert clone.prepare(TASK, trusted) == trusted
    path = clone.worktree("a")
    assert git(path, "branch", "--show-current").strip() == "run/a"
    head = _commit(path, "src/done")
    assert clone.prepare(TASK, trusted) == head  # the same worktree, not a new branch
    assert clone.head(TASK) == head
    assert clone.changes(trusted, head) == Changes(("src/done",), frozenset({"src/done"}))
    git(path, "mv", "src/done", "src/moved")
    moved = _commit(path)
    assert clone.changes(head, moved) == Changes(
        ("src/done", "src/moved"), frozenset({"src/moved"})
    )
    assert clone.contains(head, trusted) and not clone.contains(trusted, head)


def test_progress_is_a_new_commit_that_changes_the_tree(clone: Clone) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    empty = _commit(path)
    assert not clone.progressed(trusted, empty)
    assert clone.progressed(empty, _commit(path, "src/x.py"))
    assert not clone.progressed(empty, empty)


def test_push_sends_the_judged_commit_and_is_never_forced(clone: Clone) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    first = _commit(clone.worktree("a"), "src/done")
    clone.push(TASK, first)
    assert git(clone.root, "ls-remote", "origin", "run/a").split()[0] == first
    clone.push(TASK, first)  # again: nothing to do
    with pytest.raises(WorldError, match="git push failed"):
        clone.push(TASK, trusted)  # not a fast-forward: refused, not forced


def test_catching_up_merges_the_base_or_leaves_nothing_on_a_conflict(
    clone: Clone, tmp_path: Path
) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    _commit(path, "src/mine.py", "mine")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    _commit(other, "README.md")
    git(other, "push", "-q", "origin", "main")
    moved = clone.trusted()
    head = clone.catch_up(TASK, moved)
    assert head is not None and clone.contains(head, moved)
    _commit(other, "src/mine.py", "theirs")
    git(other, "push", "-q", "origin", "main")
    before = clone.head(TASK)
    assert clone.catch_up(TASK, clone.trusted()) is None
    assert clone.head(TASK) == before
    assert git(path, "status", "--porcelain") == ""


def test_a_design_must_name_every_role_the_council_summons(clone: Clone) -> None:
    trusted = clone.trusted()
    assert clone.design(TASK, trusted) is None
    assert clone.design(Task("b", "B", 2, ("src/*",), "true"), trusted) == (
        f".devloop/designs/b.md with a 'Reviewers:' line is not at {trusted[:12]}"
    )
    designs = clone.root / ".devloop" / "designs"
    designs.joinpath("c.md").write_text("Reviewers: architect, nobody\n")
    designs.joinpath("d.md").write_text("Reviewers:\n")
    moved = _commit(clone.root)
    git(clone.root, "push", "-q", "origin", "main")
    assert clone.trusted() == moved
    c, d = (Task(x, "X", 2, ("src/*",), "true") for x in "cd")
    assert clone.design(c, moved) == ".devloop/designs/c.md names nobody, which no role card is"
    assert clone.design(d, moved) == (
        ".devloop/designs/d.md does not name architect, which the council summons"
    )


def test_the_design_is_read_at_the_trusted_commit_not_the_work_tree(clone: Clone) -> None:
    trusted = clone.trusted()
    (clone.root / ".devloop" / "designs" / "a.md").write_text("nothing\n")
    assert clone.design(TASK, trusted) is None


def test_a_new_hook_or_setting_changes_the_fingerprint(clone: Clone) -> None:
    before = clone.fingerprint()
    assert clone.fingerprint() == before
    hook = clone.home.parent.parent / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\n")
    assert clone.fingerprint() != before
    hook.unlink()
    assert clone.fingerprint() == before
    git(clone.root, "config", "core.fsmonitor", "evil")
    assert clone.fingerprint() != before


def test_a_pull_request_is_recorded_once_then_merged(clone: Clone) -> None:
    clone.record(TASK, 7, merged=False)
    clone.record(TASK, 7, merged=False)
    assert (read_records(clone.root)["a"].state, read_records(clone.root)["a"].pr) == ("todo", 7)
    clone.record(TASK, 7, merged=True)
    assert read_records(clone.root)["a"].state == "merged"
    with pytest.raises(WorldError, match="cannot be recorded"):
        clone.record(Task("b", "B", 2, ("x",), "true"), 7, merged=False)  # one PR, one task


def test_a_stop_is_noted_on_the_task_s_branch(clone: Clone) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    clone.note("a", Stop("budget", "a used its 3 sessions", "a"))
    text = (clone.root / ".devloop" / "notes" / "run%2Fa.md").read_text()
    assert "devloop run stopped (budget): a used its 3 sessions" in text
    clone.note(None, Stop("done", "every task is merged"))
    assert list((clone.root / ".devloop" / "notes").iterdir())


def test_merged_tasks_are_checked_at_the_base(clone: Clone) -> None:
    trusted = clone.trusted()
    clone.record(TASK, 1, merged=True)
    clone.verify_merged(trusted, ["a"])
    base = clone.home / "base"
    assert git(base, "rev-parse", "HEAD").strip() == trusted
    assert read_records(clone.root)["a"].state == "merged"


def test_a_submodule_pointer_is_reported(clone: Clone, tmp_path: Path) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    sub = git(path, "rev-parse", "HEAD").strip()
    git(path, "update-index", "--add", "--cacheinfo", f"160000,{sub},vendor/sub")
    git(path, "commit", "-q", "-m", "sub")
    changes = clone.changes(trusted, clone.head(TASK))
    assert changes.submodules == {"vendor/sub"} and "vendor/sub" in changes.paths


@pytest.mark.parametrize("where", ["worktree", "global", "include", "xdg"])
def test_a_setting_a_session_could_write_changes_the_fingerprint(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    included = home / "more.gitconfig"
    (home / ".gitconfig").write_text(f"[include]\n\tpath = {included}\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    clone.prepare(TASK, clone.trusted())
    before = clone.fingerprint()
    if where == "worktree":
        git(clone.root, "config", "extensions.worktreeConfig", "true")
        before = clone.fingerprint()
        git(clone.worktree("a"), "config", "--worktree", "core.hooksPath", "/tmp/evil")
    elif where == "global":
        (home / ".gitconfig").write_text("[core]\n\thooksPath = /tmp/evil\n")
    elif where == "include":
        included.write_text("[core]\n\tfsmonitor = /tmp/evil\n")
    else:
        (home / ".config" / "git" / "config").write_text("[core]\n\tfsmonitor = x\n")
    assert clone.fingerprint() != before


def test_the_loop_s_git_runs_no_hook_the_settings_name(clone: Clone, tmp_path: Path) -> None:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "post-merge").write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    (hooks / "post-merge").chmod(0o755)
    git(clone.root, "config", "core.hooksPath", str(hooks))
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    _commit(clone.worktree("a"), "src/mine.py")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    _commit(other, "README.md")
    git(other, "push", "-q", "origin", "main")
    assert clone.catch_up(TASK, clone.trusted()) is not None
    assert not (tmp_path / "ran").exists()


def test_an_origin_a_setting_rewrites_is_refused(clone: Clone, tmp_path: Path) -> None:
    fake = tmp_path / "agent.git"
    git(tmp_path, "clone", "-q", "--bare", str(tmp_path / "origin.git"), str(fake))
    git(clone.root, "config", f"url.{fake}.insteadOf", str(tmp_path / "origin.git"))
    with pytest.raises(WorldError, match="is rewritten to"):
        clone.trusted()


def test_the_owner_s_global_settings_are_copied_once_for_the_run(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[foo]\n\tname = Owner\n")
    monkeypatch.setenv("HOME", str(home))
    clone.snapshot()
    (home / ".gitconfig").write_text("[foo]\n\tname = Agent\n")
    assert clone.git(clone.root, "config", "foo.name").strip() == "Owner"


def test_a_checkout_with_changes_is_dirty(clone: Clone) -> None:
    assert clone.dirty() == []
    (clone.root / "stray.txt").write_text("x")
    assert clone.dirty() == ["?? stray.txt"]


def _moved_base(clone: Clone, tmp_path: Path) -> str:
    """Prepare the task with a commit of its own, move origin's main, return the new base."""
    clone.prepare(TASK, clone.trusted())
    _commit(clone.worktree("a"), "src/mine.py")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    _commit(other, "README.md")
    git(other, "push", "-q", "origin", "main")
    return clone.trusted()


def test_a_settings_file_a_session_writes_is_never_read_by_the_loop(
    clone: Clone, tmp_path: Path
) -> None:
    """The snapshot is in memory: a planted copy beside the ledger runs nothing."""
    clone.snapshot()
    program = tmp_path / "gpg"
    program.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\nexit 1\n")
    program.chmod(0o755)
    planted = f"[commit]\n\tgpgSign = true\n[gpg]\n\tprogram = {program}\n"
    clone.home.mkdir(parents=True, exist_ok=True)
    (clone.home / "gitconfig.snapshot").write_text(planted)
    assert not [p for p in clone.home.iterdir() if p.name != "gitconfig.snapshot"]
    assert clone.catch_up(TASK, _moved_base(clone, tmp_path)) is not None
    assert not (tmp_path / "ran").exists()


def test_the_loop_s_git_runs_no_fsmonitor_the_settings_name(clone: Clone, tmp_path: Path) -> None:
    program = tmp_path / "monitor"
    program.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    program.chmod(0o755)
    git(clone.root, "config", "core.fsmonitor", str(program))
    assert clone.dirty() == []
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("where", ["info/attributes", "info/grafts", "objects/info/alternates"])
def test_git_s_other_files_change_the_fingerprint(clone: Clone, where: str) -> None:
    before = clone.fingerprint()
    path = clone.home.parent.parent / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("* filter=evil\n")
    assert clone.fingerprint() != before


def test_the_default_attributes_file_changes_the_fingerprint(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    before = clone.fingerprint()
    (tmp_path / "xdg" / "git").mkdir(parents=True)
    (tmp_path / "xdg" / "git" / "attributes").write_text("* filter=evil\n")
    assert clone.fingerprint() != before


def test_the_merged_tasks_are_checked_in_a_fresh_checkout_every_time(clone: Clone) -> None:
    """A file left in the base's checkout is gone the next time: it cannot sway a check."""
    clone.record(TASK, 1, merged=True)
    plan = {"id": "a", "title": "A", "tier": 2, "files": ["src/*"], "acceptance": "test ! -f left"}
    (clone.root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    (clone.root / ".gitignore").write_text(".devloop/notes/\nleft\n")
    _commit(clone.root)
    git(clone.root, "push", "-q", "origin", "main")
    trusted = clone.trusted()
    clone.verify_merged(trusted, ["a"])
    assert read_records(clone.root)["a"].passed_at is not None
    (clone.home / "base" / "left").write_text("x")
    clone.verify_merged(trusted, ["a"])
    assert read_records(clone.root)["a"].regressed is None


def test_includes_in_the_owner_s_settings_are_read_once_at_the_start(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative include does not break the loop's git; an absolute one is not read live."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig.local").write_text("[foo]\n\trelative = yes\n")
    (home / "more.gitconfig").write_text("[foo]\n\tbar = at-start\n")
    included = f"[include]\n\tpath = .gitconfig.local\n\tpath = {home}/more.gitconfig\n"
    (home / ".gitconfig").write_text(included)
    monkeypatch.setenv("HOME", str(home))
    clone.snapshot()
    (home / "more.gitconfig").write_text("[foo]\n\tbar = changed\n")
    assert clone.git(clone.root, "config", "foo.bar").strip() == "at-start"
    assert clone.git(clone.root, "config", "foo.relative").strip() == "yes"


def test_a_global_setting_added_after_the_start_is_not_read(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    clone.snapshot()
    (home / ".gitconfig").write_text("[core]\n\tsshCommand = /tmp/agent-ssh\n")
    with pytest.raises(WorldError):
        clone.git(clone.root, "config", "core.sshCommand")


def test_the_default_attributes_file_is_not_read_by_the_loop_s_git(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    (tmp_path / "xdg" / "git").mkdir(parents=True)
    (tmp_path / "xdg" / "git" / "attributes").write_text("* filter=evil\n")
    assert "evil" not in clone.git(clone.root, "check-attr", "-a", "devloop.toml")


def test_the_settings_are_read_as_the_clone_s_folder_would_read_them(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ``includeIf "gitdir:"`` for the clone is honoured, wherever the loop was started."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "for-clone.gitconfig").write_text("[foo]\n\twhere = clone\n")
    gitdir = str(clone.root.resolve())
    rule = f'[includeIf "gitdir:{gitdir}/"]\n\tpath = {home}/for-clone.gitconfig\n'
    (home / ".gitconfig").write_text(rule)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)
    clone.snapshot()
    assert clone.git(clone.root, "config", "foo.where").strip() == "clone"


def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: str) -> None:
    """Give the owner a global settings file holding ``settings``."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(settings)
    monkeypatch.setenv("HOME", str(home))


def test_the_clone_s_own_settings_rank_above_the_saved_global_ones(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in git: a repository's ``user.email`` or ``remote.origin.url`` wins over global."""
    _home(
        tmp_path, monkeypatch, '[user]\n\temail = global@x\n[remote "origin"]\n\turl = /nowhere\n'
    )
    git(clone.root, "config", "user.email", "local@x")
    clone.snapshot()
    assert clone.git(clone.root, "config", "user.email").strip() == "local@x"
    assert clone.trusted() == git(clone.root, "rev-parse", "origin/main").strip()


def test_a_setting_with_no_value_stays_true(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``[foo] flag`` with no ``=`` is true to git, so it is true to the loop's git too."""
    _home(tmp_path, monkeypatch, "[foo]\n\tflag\n")
    clone.snapshot()
    assert clone.git(clone.root, "config", "--type=bool", "foo.flag").strip() == "true"


def test_merged_work_that_is_not_judged_stops_the_run(clone: Clone) -> None:
    """Its old record would stand for a check that did not happen."""
    clone.record(TASK, 1, merged=True)
    plan = {"id": "a", "title": "A", "tier": 2, "files": ["src/*"], "acceptance": "touch stray"}
    (clone.root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    _commit(clone.root)
    git(clone.root, "push", "-q", "origin", "main")
    with pytest.raises(WorldError, match="merged work not judged"):
        clone.verify_merged(clone.trusted(), ["a"])


def test_a_stop_is_not_noted_with_settings_changed_during_the_run(
    clone: Clone, tmp_path: Path
) -> None:
    """Noting runs ``git status``, which would run an ``fsmonitor`` a session set."""
    clone.snapshot()
    ran = tmp_path / "ran"
    monitor = tmp_path / "monitor.sh"
    monitor.write_text(f"#!/bin/sh\ntouch {ran}\n")
    monitor.chmod(0o755)
    git(clone.root, "config", "core.fsmonitor", str(monitor))
    with pytest.raises(WorldError, match="not noted"):
        clone.note(None, Stop("owner", "the clone's git configuration or hooks changed"))
    assert not ran.exists()


def test_a_removed_submodule_is_reported_whatever_diff_ignore_submodules_says(
    clone: Clone,
) -> None:
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    sub = git(path, "rev-parse", "HEAD").strip()
    git(path, "update-index", "--add", "--cacheinfo", f"160000,{sub},vendor/sub")
    git(path, "commit", "-q", "-m", "sub")
    added = clone.head(TASK)
    git(path, "rm", "-q", "--cached", "vendor/sub")
    git(path, "commit", "-q", "-m", "no sub")
    git(clone.root, "config", "diff.ignoreSubmodules", "all")
    changes = clone.changes(added, clone.head(TASK))
    assert changes.submodules == {"vendor/sub"} and "vendor/sub" in changes.paths


def test_the_design_is_read_without_replacement_objects(clone: Clone) -> None:
    """A replacement of the trusted commit made by a session neither hides nor adds one."""
    trusted = clone.trusted()
    assert clone.design(TASK, trusted) is None
    before = clone.fingerprint()
    (clone.root / ".devloop" / "designs" / "a.md").unlink()
    other = _commit(clone.root)
    git(clone.root, "replace", trusted, other)
    assert clone.design(TASK, trusted) is None  # the fetched commit's design, still
    assert clone.fingerprint() != before  # and the run stops on the new replacement


def test_a_stop_is_noted_after_the_loop_makes_a_task_s_worktree(clone: Clone) -> None:
    """The loop's own new worktree is not a change of settings."""
    clone.snapshot()
    clone.prepare(TASK, clone.trusted())
    clone.note("a", Stop("budget", "a used its 3 sessions", "a"))
    assert (clone.root / ".devloop" / "notes" / "run%2Fa.md").exists()


def test_the_settings_are_read_with_git_s_messages_in_english(
    clone: Clone, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing settings file is told by git's English words, whatever the locale."""
    import subprocess

    seen: list[dict[str, str]] = []
    real = subprocess.run

    def spy(
        command: list[str],
        *,
        capture_output: bool,
        check: bool,
        env: dict[str, str],
        cwd: Path | None = None,
        timeout: float,
    ) -> subprocess.CompletedProcess[bytes]:
        """Keep the environment of each ``git config`` call, then run it within its bound."""
        if "config" in command:
            seen.append(env)
        return real(
            command, capture_output=capture_output, check=check, env=env, cwd=cwd, timeout=timeout
        )

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setattr("devloop.run.local.subprocess.run", spy)
    monkeypatch.setattr("devloop.stops.run", spy)
    clone.snapshot()
    assert seen and all(env["LC_ALL"] == "C" for env in seen[:2])


def test_a_global_and_a_local_credential_helper_are_both_asked_in_git_s_order(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git combines every scope's helpers, saved global first: the loop's git does too."""
    import os
    import subprocess

    log = tmp_path / "asked"
    helper = "!f() { echo %s >> " + str(log) + "; }; f"
    _home(tmp_path, monkeypatch, f'[credential]\n\thelper = "{helper % "manager"}"\n')
    git(clone.root, "config", "credential.helper", helper % "cache")
    git(clone.root, "config", "user.name", "local")  # a single-valued key: the clone's wins
    clone.snapshot()
    passed = clone._passed(clone.root)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    env["GIT_CONFIG_COUNT"] = str(len(passed))
    for number, (key, value) in enumerate(passed):
        env[f"GIT_CONFIG_KEY_{number}"], env[f"GIT_CONFIG_VALUE_{number}"] = key, value
    subprocess.run(
        ["git", "-C", str(clone.root), "credential", "fill"],
        input=b"protocol=https\nhost=example.invalid\n\n",
        capture_output=True,
        env=env,
        check=False,
    )
    assert log.read_text().split() == ["manager", "cache"]


def test_a_merge_that_fails_to_commit_is_not_called_a_conflict(
    clone: Clone, tmp_path: Path
) -> None:
    """Signing that fails is git's message, raised; the merge is undone, nothing left."""
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    _commit(path, "src/mine.py", "mine")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    _commit(other, "README.md")
    git(other, "push", "-q", "origin", "main")
    git(clone.root, "config", "commit.gpgSign", "true")
    git(clone.root, "config", "gpg.program", "false")
    before = clone.head(TASK)
    with pytest.raises(WorldError, match="could not be merged into run/a: git merge failed"):
        clone.catch_up(TASK, clone.trusted())
    assert clone.head(TASK) == before
    assert git(path, "status", "--porcelain") == ""


def test_origin_s_address_comes_from_the_clone_s_own_settings_only(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A global ``remote.origin.url`` is not the clone's origin, even where it would work."""
    _home(tmp_path, monkeypatch, f'[remote "origin"]\n\turl = {tmp_path / "origin.git"}\n')
    git(clone.root, "config", "--unset", "remote.origin.url")
    clone.snapshot()
    with pytest.raises(WorldError):
        clone.trusted()


def test_a_new_worktree_does_not_hide_settings_changed_before_it(
    clone: Clone, tmp_path: Path
) -> None:
    """The start mark moves with the loop's own worktree only while nothing else changed."""
    clone.snapshot()
    git(clone.root, "config", "core.fsmonitor", str(tmp_path / "monitor.sh"))
    clone.prepare(TASK, clone.trusted())
    with pytest.raises(WorldError, match="not noted"):
        clone.note("a", Stop("budget", "a used its 3 sessions", "a"))


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_while_merged_work_is_checked_interrupts_the_run(clone: Clone, number: int) -> None:
    """Never a not-judged check that lets the run go on: the stop ends it."""
    clone.record(TASK, 1, merged=True)
    name = signal.Signals(number).name.removeprefix("SIG")
    plan = {
        "id": "a",
        "title": "A",
        "tier": 2,
        "files": ["src/*"],
        "acceptance": f"kill -{name} $PPID; sleep 30",
    }
    (clone.root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    _commit(clone.root)
    git(clone.root, "push", "-q", "origin", "main")
    default = signal.default_int_handler if number == signal.SIGINT else signal.SIG_DFL
    before = signal.signal(number, default)  # a background job may start with it ignored
    try:
        with pytest.raises(Interrupted, match=signal.Signals(number).name):
            clone.verify_merged(clone.trusted(), ["a"])
    finally:
        signal.signal(number, before)


def test_the_loop_s_merge_commit_is_the_owner_s_saved_identity(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the owner's global settings name one; git may not make one up from the host."""
    _home(
        tmp_path, monkeypatch, "[user]\n\tname = Owner\n\temail = owner@x\n\tuseConfigOnly = true\n"
    )
    git(clone.root, "config", "--unset", "user.name")
    git(clone.root, "config", "--unset", "user.email")
    clone.snapshot()
    head = clone.catch_up(TASK, _moved_base(clone, tmp_path))
    assert head is not None
    assert git(clone.root, "log", "-1", "--format=%cn <%ce>", head).strip() == "Owner <owner@x>"


def test_a_key_the_saved_settings_list_twice_still_yields_to_the_clone_s_own(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Set in system and global, or twice through an include, ``user.email`` is one value."""
    _home(tmp_path, monkeypatch, "[user]\n\temail = first@x\n\temail = second@x\n")
    git(clone.root, "config", "user.email", "local@x")
    clone.snapshot()
    assert clone.git(clone.root, "config", "user.email").strip() == "local@x"


def test_a_submodule_conflict_is_a_conflict_whatever_diff_ignore_submodules_says(
    clone: Clone, tmp_path: Path
) -> None:
    """Both sides move one pointer: a conflict (None), not a failed merge to raise."""
    sub = git(clone.root, "rev-parse", "HEAD").strip()
    git(clone.root, "update-index", "--add", "--cacheinfo", f"160000,{sub},vendor/sub")
    git(clone.root, "commit", "-q", "-m", "sub")
    git(clone.root, "push", "-q", "origin", "main")
    trusted = clone.trusted()
    clone.prepare(TASK, trusted)
    path = clone.worktree("a")
    mine = _commit(path, "src/mine.py")
    git(path, "update-index", "--cacheinfo", f"160000,{mine},vendor/sub")
    git(path, "commit", "-q", "-m", "my pointer")
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    theirs = _commit(other, "README.md")
    git(other, "update-index", "--cacheinfo", f"160000,{theirs},vendor/sub")
    git(other, "commit", "-q", "-m", "their pointer")
    git(other, "push", "-q", "origin", "main")
    git(clone.root, "config", "diff.ignoreSubmodules", "all")
    before = clone.head(TASK)
    assert clone.catch_up(TASK, clone.trusted()) is None
    assert clone.head(TASK) == before


def test_a_clean_catch_up_merges_whatever_the_owner_s_merge_ff_says(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``merge.ff=only`` would refuse the merge commit both sides' new commits need."""
    _home(tmp_path, monkeypatch, "[merge]\n\tff = only\n")
    clone.snapshot()
    moved = _moved_base(clone, tmp_path)
    head = clone.catch_up(TASK, moved)
    assert head is not None and clone.contains(head, moved)


@pytest.mark.parametrize("setting", ["followTags = true", "gpgSign = true"])
def test_a_push_sends_the_one_branch_whatever_the_owner_s_push_settings_say(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    """No tag goes with it, and no signed push, which most servers (GitHub's) refuse."""
    _home(tmp_path, monkeypatch, f"[push]\n\t{setting}\n")
    clone.snapshot()
    clone.prepare(TASK, clone.trusted())
    head = _commit(clone.worktree("a"), "src/done")
    git(clone.root, "tag", "-a", "-m", "release", "v1", head)
    clone.push(TASK, head)
    assert git(clone.root, "ls-remote", "origin", "run/a").split()[0] == head
    assert git(clone.root, "ls-remote", "--tags", "origin") == ""


def _submodule(tmp_path: Path, into: Path) -> tuple[Path, Path]:
    """Add a submodule at ``vendor/lib`` in ``into``; return its origin and its checkout."""
    origin, seed = tmp_path / "lib.git", tmp_path / "lib-seed"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(seed))
    _commit(seed, "lib.txt")
    git(seed, "push", "-q", "origin", "main")
    git(
        into,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(origin),
        "vendor/lib",
    )
    _commit(into)
    return origin, into / "vendor" / "lib"


def test_a_push_never_pushes_a_submodule_whatever_the_owner_s_settings_say(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``push.recurseSubmodules=on-demand`` would publish the submodule's commits too."""
    origin, lib = _submodule(tmp_path, clone.root)
    git(clone.root, "push", "-q", "origin", "main")
    _home(tmp_path, monkeypatch, "[push]\n\trecurseSubmodules = on-demand\n")
    clone.snapshot()
    clone.prepare(TASK, clone.trusted())
    published = git(origin, "rev-parse", "main").strip()
    moved = _commit(lib, "lib.txt", "new")  # in the clone's own checkout of it
    path = clone.worktree("a")
    git(path, "update-index", "--cacheinfo", f"160000,{moved},vendor/lib")
    head = _commit(path, "src/done")
    clone.push(TASK, head)
    assert git(clone.root, "ls-remote", "origin", "run/a").split()[0] == head
    assert git(origin, "rev-parse", "main").strip() == published


def test_a_changed_submodule_is_dirty_whatever_diff_ignore_submodules_says(
    clone: Clone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's ``diff.ignoreSubmodules=all`` would hide it from ``git status``."""
    _, lib = _submodule(tmp_path, clone.root)
    _home(tmp_path, monkeypatch, "[diff]\n\tignoreSubmodules = all\n")
    clone.snapshot()
    assert clone.dirty() == []
    (lib / "lib.txt").write_text("changed", encoding="utf-8")
    assert clone.dirty() == [" M vendor/lib"]
