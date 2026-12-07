"""A local git or ssh that does not answer is an error, never an empty or healthy answer.

The task store, ``devloop status``, ``devloop tasks verify``, ``devloop size --base`` and
the readers of a remote's ssh host alias. A real ``git`` (or ``ssh``) on ``PATH`` sleeps
for 10 s on one command, and only that call's bound is cut to 1 s: the messages name the
real bound (60 s for git, 5 s for ssh).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import MergeRepo, git, lines
from test_size import CFG, NO_API, _on_pr_branch
from test_status import project
from test_status import run as run_local
from test_status_github import run as run_status
from test_task_verify import IDS, World

from devloop import ci_time, cli, size, status, stops
from devloop import git as gitmod
from devloop import task_store as store
from devloop import task_verify as tv
from devloop.git import GitTimeout
from devloop.run import github
from devloop.run.api import WorldError

__all__ = ["project"]  # the fixture, used by name

ALIAS = "git@github-work:own/repo.git"


class Stall:
    """Which command stalls: a ``git`` or ``ssh`` on ``PATH`` that sleeps 10 s on it."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Keep where the marker goes and how to set the environment."""
        self.marker = folder / "armed"
        self.monkeypatch = monkeypatch

    def on(self, word: str, *, armed: bool = True) -> None:
        """Stall a call with ``word`` as an argument (``ssh``: every ssh call).

        Unarmed, it stalls only once :attr:`marker` exists (a task's command makes it).
        """
        self.monkeypatch.setenv("HANG_ON", word)
        if armed:
            self.marker.touch()


@pytest.fixture()
def stall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stall:
    """Stall one command and give only that call a 1 s bound; every real call keeps its own.

    The bound is shortened per call, never for the real git calls around it, so a slow
    machine under ``pytest -n auto`` cannot make a real read time out.
    """
    real = shutil.which("git")
    assert real is not None
    folder = tmp_path / "stall-bin"
    folder.mkdir()
    stalled = Stall(folder, monkeypatch)
    (folder / "git").write_text(
        "#!/bin/sh\n"
        f'if [ -n "$HANG_ON" ] && [ -e "{stalled.marker}" ]; then\n'
        '  case " $* " in *" $HANG_ON "*) exec sleep 10 ;; esac\n'
        "fi\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    (folder / "ssh").write_text("#!/bin/sh\nexec sleep 10\n", encoding="utf-8")
    for name in ("git", "ssh"):
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("HANG_ON", raising=False)
    run = subprocess.run

    def bounded(argv: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[Any]:
        """Run as subprocess.run does; the stalled call, if bounded at all, gets 1 s."""
        word = os.environ.get("HANG_ON")
        if word in argv and stalled.marker.exists() and kwargs.get("timeout") is not None:
            kwargs["timeout"] = 1.0
        return run(argv, **cast("dict[str, Any]", kwargs))

    monkeypatch.setattr(subprocess, "run", bounded)
    monkeypatch.setattr(stops, "run", bounded)  # the git calls start through it
    return stalled


def _repo(tmp_path: Path) -> Path:
    """Return a repository with one commit."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "commit", "-q", "--allow-empty", "-m", "first")
    return root


# The task store ----------------------------------------------------------------------


def test_the_store_raises_a_timeout_never_an_answer_or_a_store_error(
    tmp_path: Path, stall: Stall
) -> None:
    """Not a CalledProcessError (an answer) and not a StoreError (read as "no commit")."""
    stall.on("rev-parse")
    started = time.monotonic()
    with pytest.raises(GitTimeout) as raised:
        store.plain_git(tmp_path, "rev-parse", "HEAD")
    assert time.monotonic() - started < 8
    assert str(raised.value) == "git rev-parse did not answer within 60s"
    assert not isinstance(raised.value, subprocess.CalledProcessError | store.StoreError)


def test_the_bound_is_read_when_git_is_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raising ``devloop.git.LOCAL_TIMEOUT`` reaches the store too."""
    seen: list[object] = []

    def record(argv: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Note the bound; answer as git does."""
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, b"x\n", b"")

    monkeypatch.setattr(subprocess, "run", record)
    monkeypatch.setattr(stops, "run", record)
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 77.0)
    assert store.plain_git(tmp_path, "rev-parse", "HEAD") == "x\n"
    assert seen == [77.0]


def test_in_history_raises_and_never_says_not_in_history(tmp_path: Path, stall: Stall) -> None:
    """False would make a run catch up (merge) from a read that did not answer."""
    stall.on("merge-base")
    with pytest.raises(GitTimeout, match="git merge-base did not answer within 60s"):
        store.in_history(tmp_path, "a" * 40, "b" * 40)


def test_loading_the_tasks_raises_and_never_marks_every_pass_stale(
    tmp_path: Path, stall: Stall
) -> None:
    """A HEAD that is not read is not "no commit yet": ``load`` raises."""
    root = World(tmp_path).root
    stall.on("HEAD^{commit}")
    with pytest.raises(GitTimeout, match="git rev-parse did not answer"):
        store.load(root)


def test_status_names_the_timeout_and_reads_no_task(tmp_path: Path, stall: Stall) -> None:
    """The tasks' parts are not read, with git's own words; nothing reads as stale."""
    root = World(tmp_path).root
    stall.on("HEAD^{commit}")
    found = run_local(root, offline=True)
    for name in ("task", "tasks"):
        part = found.parts[name]
        assert part.state == status.NOT_READ
        assert part.reason == "cannot read the tasks: git rev-parse did not answer within 60s"
    assert "stale" not in "\n".join(status.render(found))


# devloop tasks verify ----------------------------------------------------------------


def test_verify_stops_with_the_reason_before_any_task_runs(
    tmp_path: Path, stall: Stall, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2 naming git, never a traceback; no command ran."""
    world = World(tmp_path)
    stall.on("ls-tree")
    assert tv.command(world.root, "HEAD", [], {}) == 2
    assert capsys.readouterr().err == (
        "devloop tasks verify: git ls-tree did not answer within 60s\n"
    )
    assert not (world.ledger / "runs").exists()


def test_a_tree_that_cannot_be_read_first_judges_nothing(tmp_path: Path, stall: Stall) -> None:
    """Every task is not judged, with the reason; no command ran."""
    world = World(tmp_path)
    stall.on("--porcelain=v1")
    report = tv.verify(world.root, rev="HEAD")
    assert {o.verdict for o in report.outcomes} == {"not judged"}
    assert all("git status did not answer within 60s" in o.cause for o in report.outcomes)
    assert not (world.ledger / "runs").exists()


def test_a_timeout_after_a_task_ran_records_nothing_and_stops(tmp_path: Path, stall: Stall) -> None:
    """The task is not judged, the rest not run, and the records file is unchanged."""
    world = World(tmp_path)
    world.exit("a", 0)
    (world.ledger / "a.do").write_text(f"touch '{stall.marker}'\n")
    records = store.common_dir(world.root) / store.RECORDS
    before = records.read_bytes() if records.exists() else None
    stall.on("--porcelain=v1", armed=False)  # armed by task a's command
    report = tv.verify(world.root, rev="HEAD")
    first, *rest = report.outcomes
    assert (first.id, first.verdict) == ("a", "not judged")
    assert first.cause == "git status did not answer within 60s"
    assert [(o.id, o.verdict, o.cause) for o in rest] == [
        (task_id, "not judged", "not run: git did not answer") for task_id in IDS[1:]
    ]
    assert (records.read_bytes() if records.exists() else None) == before


def test_a_timeout_naming_the_next_log_keeps_the_recorded_pass_in_the_report(
    tmp_path: Path, stall: Stall, capsys: pytest.CaptureFixture[str]
) -> None:
    """Task a passed and was recorded; git stalls naming b's log: the report still says so.

    Never exit 2 ("could not start") with the pass hidden: a passed, b not judged with
    git's words, c not run, exit 3.
    """
    world = World(tmp_path)
    world.exit("a", 0)
    (world.ledger / "a.do").write_text(f"touch '{stall.marker}'\n")
    stall.on("--git-dir", armed=False)  # only the log's name asks for it
    assert tv.command(world.root, "HEAD", [], {}) == 3
    out = capsys.readouterr().out.splitlines()
    assert "passed     a" in out
    assert "not judged b: git rev-parse did not answer within 60s" in out
    assert "not judged c: not run: git did not answer" in out
    assert store.read_records(world.root)["a"].state == "passed"


def test_a_record_write_that_git_stalls_stops_verify_and_is_never_a_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A timeout writing a's record is not "its record could not be written" and on."""
    world = World(tmp_path)
    world.exit("a", 0)

    def stalled(*args: object) -> bool:
        """Stall as the records' git does, before anything is written."""
        raise GitTimeout(["rev-parse"], 60.0)

    monkeypatch.setattr(tv, "update_record", stalled)
    report = tv.verify(world.root, rev="HEAD")
    assert [(o.id, o.verdict, o.cause) for o in report.outcomes] == [
        ("a", "not judged", "git rev-parse did not answer within 60s"),
        *((task_id, "not judged", "not run: git did not answer") for task_id in IDS[1:]),
    ]
    assert store.read_records(world.root) == {}


# devloop size --base -----------------------------------------------------------------


def test_size_names_the_timeout_never_asks_if_the_base_is_fetched(
    merge_repo: MergeRepo, stall: Stall
) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    stall.on("merge-base")
    code, out = size.run("", None, repo, CFG, NO_API, base="main^1")
    assert (code, out) == (
        2,
        [
            "devloop size: not judged: git could not be read (git merge-base did not answer "
            "within 60s), so the branch from main^1 was not measured."
        ],
    )


def test_size_that_cannot_measure_is_an_error_not_a_traceback(
    merge_repo: MergeRepo, stall: Stall
) -> None:
    repo = _on_pr_branch(merge_repo({"a.py": lines(10)}))
    stall.on("diff")
    code, out = size.run("", None, repo, CFG, NO_API, base="main^1")
    assert (code, out) == (
        2,
        [
            "devloop size: not judged: git could not be read (git diff did not answer "
            "within 60s), so the branch from main^1 was not measured."
        ],
    )


# A remote's host, and the remote itself ---------------------------------------------


def test_status_says_the_remote_was_not_read_when_ssh_does_not_answer(
    project: Path, stall: Stall
) -> None:
    git(project, "remote", "set-url", "origin", ALIAS)
    stall.on("ssh")
    found = run_status(project)
    reason = "remote 'origin' was not read: ssh -G did not answer within 5s"
    assert found.parts["pull_request"].state == status.NOT_READ
    assert found.parts["pull_request"].reason == reason


def test_status_says_the_remote_was_not_read_when_git_does_not_answer(
    project: Path, stall: Stall
) -> None:
    """Never "no remote 'origin'": git did not say there is none."""
    stall.on("get-url")
    found = run_status(project)
    reason = "remote 'origin' was not read: git remote did not answer within 60s"
    assert found.parts["pull_request"].reason == reason


def test_ci_time_is_a_setup_error_when_ssh_does_not_answer(tmp_path: Path, stall: Stall) -> None:
    """Exit 2 naming ssh, never "needs a repository on github.com"."""
    root = _repo(tmp_path)
    git(root, "remote", "add", "origin", ALIAS)
    stall.on("ssh")
    err: list[str] = []
    code = ci_time.main(root, None, 5, None, {"GITHUB_TOKEN": "t"}, print, err.append)
    assert code == 2
    assert err == ["devloop ci-time: origin's host is not known: ssh -G did not answer within 5s"]


def test_a_run_stops_when_ssh_does_not_answer(tmp_path: Path) -> None:
    """``devloop run`` gets a WorldError (a not-judged stop), never "not on github.com"."""

    def hangs(args: list[str], **kwargs: float) -> subprocess.CompletedProcess[str]:
        """Time out as a stalled ``ssh -G`` does."""
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    with pytest.raises(WorldError, match=r"origin's host is not known: ssh -G did not answer"):
        github.for_clone(tmp_path, "main", ALIAS, run=hangs)


def test_a_git_timeout_that_reaches_the_command_line_is_a_plain_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2 naming git's command, never a traceback (exit 1)."""

    def stalled(argv: object = None) -> int:
        """Stall as a command's git does."""
        raise GitTimeout(["status"], 60.0)

    monkeypatch.setattr(cli, "main", stalled)
    assert cli.entry(["status"], environ={}) == 2
    assert capsys.readouterr().err == "devloop: git status did not answer within 60s\n"
