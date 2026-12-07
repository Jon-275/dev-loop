"""Tests for the record store and for reading the task file from a commit."""

from __future__ import annotations

import fcntl
import json
import os
import random
import re
import stat
import subprocess
import time
from pathlib import Path

import pytest
from conftest import git
from fsize_helpers import fail_folder_flush
from test_task_records import random_record, task

from devloop import git as gitmod
from devloop import stops, task_file
from devloop import task_records as tr
from devloop import task_store as store
from devloop.task_records import PassedAt, Record, Regressed

FIXTURES = Path(__file__).parent / "fixtures" / "tasks"
COMMIT = "a" * 40
PASSED = Record("passed", 4, PassedAt(COMMIT, "v1:x"))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Return a git repository whose one commit holds the version 1 task file."""
    root = tmp_path / "repo"
    (root / ".devloop").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    tasks = (FIXTURES / "tasks-v1.json").read_text(encoding="utf-8")
    (root / ".devloop" / "tasks.json").write_text(tasks, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "plan")
    return root


def records_file(root: Path) -> Path:
    """Return where ``root``'s records are kept."""
    return root / ".git" / store.RECORDS


def test_records_written_by_version_1_load() -> None:
    records = store.parse_records((FIXTURES / "task-records-v1.json").read_text(encoding="utf-8"))
    assert records["render-page"] == Record("in_progress")
    at = PassedAt("1" * 40, "v1:0e2f")
    assert records["parse-header"] == Record("merged", 12, at, Regressed("2" * 40, 1))


@pytest.mark.parametrize("seed", range(30))
def test_any_valid_records_survive_a_write_and_a_read(seed: int) -> None:
    rng = random.Random(seed)
    records = {f"t{n}": random_record(rng, task(f"t{n}")) for n in range(rng.randint(0, 5))}
    numbered = [key for key, record in records.items() if record.pr is not None]
    for number, key in enumerate(numbered, 1):  # a pull request belongs to one task
        records[key] = Record(
            records[key].state, number, records[key].passed_at, records[key].regressed
        )
    assert store.parse_records(store.dump_records(records)) == records


def test_nothing_recorded_reads_as_no_records_and_the_first_write_creates_them(repo: Path) -> None:
    assert store.read_records(repo) == {}
    assert store.update_record(repo, "parse-header", Record(), PASSED)
    assert store.read_records(repo) == {"parse-header": PASSED}
    assert git(repo, "status", "--porcelain", "-uall") == ""  # recording never dirties the tree
    left = sorted(path.name for path in records_file(repo).parent.iterdir())
    assert left == ["task-records.json", "task-records.lock"]


def record_data(**changes: object) -> dict[str, object]:
    """Return a valid record as JSON data, with ``changes`` applied."""
    return {"state": "todo", "pr": None, "passed_at": None, "regressed": None, **changes}


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("{", "not JSON"),
        ("[]", "'version' and 'records'"),
        (json.dumps({"version": 2, "records": {}}), "version 2"),
        (json.dumps({"version": 0, "records": {}}), "1 or more"),
        (json.dumps({"version": 1, "records": []}), "keyed by task id"),
        (json.dumps({"version": 1, "records": {"a": {"state": "todo"}}}), "a: must be an object"),
        (json.dumps({"version": 1, "records": {"a": record_data(state="done")}}), "state 'done'"),
        (json.dumps({"version": 1, "records": {"a": record_data(pr=True)}}), "a: 'state'"),
        (json.dumps({"version": 1, "records": {"a": record_data(state="passed")}}), "passed_at"),
        (
            json.dumps({"version": 1, "records": {"a": record_data(passed_at={"commit": "x"})}}),
            "a: 'passed_at'",
        ),
        (
            json.dumps(
                {"version": 1, "records": {"a": record_data(regressed={"commit": "x", "exit": 0})}}
            ),
            "a: 'regressed'",
        ),
        (
            json.dumps({"version": 1, "records": {"a": record_data(pr=3), "b": record_data(pr=3)}}),
            "pull request 3 is recorded for 2 tasks",
        ),
    ],
)
def test_records_that_cannot_be_read_are_an_error_never_no_records(
    repo: Path, text: str, named: str
) -> None:
    records_file(repo).parent.mkdir()
    records_file(repo).write_text(text, encoding="utf-8")
    with pytest.raises(store.StoreError, match=named):
        store.read_records(repo)
    with pytest.raises(store.StoreError):
        store.update_record(repo, "parse-header", Record(), PASSED)
    assert records_file(repo).read_text(encoding="utf-8") == text


def test_a_record_that_changed_is_not_overwritten_and_others_are_kept(repo: Path) -> None:
    assert store.update_record(repo, "gone", Record(), Record("blocked"))  # an orphan is kept
    assert store.update_record(repo, "parse-header", Record(), Record("blocked"))
    before = records_file(repo).read_bytes()
    assert not store.update_record(repo, "parse-header", Record(), PASSED)
    assert records_file(repo).read_bytes() == before
    assert store.update_record(repo, "parse-header", Record("blocked"), PASSED)
    assert store.read_records(repo) == {"gone": Record("blocked"), "parse-header": PASSED}


@pytest.mark.parametrize(
    ("new", "named"),
    [
        (Record("merged", 4), "pull request 4 is recorded for 2 tasks"),
        (Record("bogus"), "render-page: state 'bogus' is not one of"),
        (Record("merged"), "render-page: merged without a pull request"),
    ],
)
def test_an_update_that_would_leave_records_no_read_accepts_is_refused(
    repo: Path, new: Record, named: str
) -> None:
    assert store.update_record(repo, "parse-header", Record(), PASSED)
    before = records_file(repo).read_bytes()
    with pytest.raises(store.StoreError, match=named):
        store.update_record(repo, "render-page", Record(), new)
    assert records_file(repo).read_bytes() == before
    assert not list(records_file(repo).parent.glob("*.tmp"))
    assert store.read_records(repo) == {"parse-header": PASSED}


@pytest.mark.parametrize("step", ["replace", "fsync"])
def test_a_write_that_fails_leaves_the_old_file_and_no_temporary_one(
    repo: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    store.update_record(repo, "parse-header", Record(), Record("in_progress"))
    before = records_file(repo).read_bytes()

    def fail(*args: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, step, fail)
    with pytest.raises(OSError, match="No space"):
        store.update_record(repo, "parse-header", Record("in_progress"), PASSED)
    monkeypatch.undo()
    assert records_file(repo).read_bytes() == before
    assert not list(records_file(repo).parent.glob("*.tmp"))


def test_the_records_file_stays_private_to_its_owner(repo: Path) -> None:
    store.update_record(repo, "parse-header", Record(), Record("in_progress"))
    records_file(repo).chmod(0o644)
    store.update_record(repo, "parse-header", Record("in_progress"), PASSED)
    assert records_file(repo).stat().st_mode & 0o777 == 0o600


def test_the_records_folder_is_flushed_so_the_new_name_survives_a_power_loss(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders: list[bool] = []
    real = os.fsync

    def spy(handle: int) -> None:
        folders.append(stat.S_ISDIR(os.fstat(handle).st_mode))
        real(handle)

    monkeypatch.setattr(os, "fsync", spy)
    store.update_record(repo, "parse-header", Record(), Record("in_progress"))
    assert folders[-1]


def test_a_record_written_but_not_flushed_is_recorded(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fail_folder_flush(monkeypatch)
    assert store.update_record(repo, "parse-header", Record(), Record("in_progress"))
    monkeypatch.undo()
    assert store.read_records(repo) == {"parse-header": Record("in_progress")}
    assert "its folder could not be flushed to disk" in capsys.readouterr().err
    assert store.update_record(repo, "parse-header", Record("in_progress"), PASSED)


@pytest.mark.parametrize("dangling", [False, True], ids=["valid", "dangling"])
def test_a_link_at_the_records_path_is_replaced_and_its_target_untouched(
    repo: Path, tmp_path: Path, dangling: bool
) -> None:
    victim = tmp_path / "outside" / "victim.json"
    victim.parent.mkdir()
    if not dangling:
        victim.write_text('{"version": 1, "records": {}}\n')
        victim.chmod(0o644)
    records_file(repo).parent.mkdir(parents=True, exist_ok=True)
    records_file(repo).symlink_to(victim)
    assert store.update_record(repo, "t", Record(), Record("in_progress"))
    assert not records_file(repo).is_symlink()
    assert store.read_records(repo) == {"t": Record("in_progress")}
    if dangling:
        assert not victim.exists()
    else:
        assert victim.read_text() == '{"version": 1, "records": {}}\n'
        assert victim.stat().st_mode & 0o777 == 0o644


def test_the_check_and_the_write_happen_under_the_lock(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.update_record(repo, "parse-header", Record(), Record("in_progress"))
    read, held = store.read_records, []

    def read_and_probe(root: Path) -> dict[str, Record]:
        """Try to take the lock from another descriptor while the update reads."""
        with open(records_file(root).with_suffix(".lock"), "a", encoding="utf-8") as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(True)
        return read(root)

    monkeypatch.setattr(store, "read_records", read_and_probe)
    assert store.update_record(repo, "parse-header", Record("in_progress"), PASSED)
    assert held == [True]


def test_records_are_shared_by_every_worktree_of_the_clone(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-q", str(other), "-b", "side")
    assert store.update_record(other, "parse-header", Record(), PASSED)
    assert store.read_records(repo) == {"parse-header": PASSED}


def test_a_git_folder_whose_name_ends_in_a_space_is_found(tmp_path: Path) -> None:
    folder, root = tmp_path / "git folder ", tmp_path / "work"
    git(tmp_path, "init", "-q", "--separate-git-dir", str(folder), str(root))
    assert store.common_dir(root) == folder.resolve()
    assert store.update_record(root, "parse-header", Record(), PASSED)
    assert (folder / store.RECORDS).is_file()
    assert not (tmp_path / "git folder").exists()  # nothing written beside it
    assert store.read_records(root) == {"parse-header": PASSED}


def test_a_task_file_at_a_commit_that_is_not_utf8_is_refused(repo: Path) -> None:
    target = repo / ".devloop" / "tasks.json"
    text = target.read_bytes()
    target.write_bytes(text.replace(b'"title": "', b'"title": "\xff', 1))
    git(repo, "commit", "-qam", "a stray byte inside a title")
    with pytest.raises(task_file.TaskFileError, match="not UTF-8"):
        task_file.read_tasks(repo)
    with pytest.raises(store.StoreError, match="is not UTF-8 text"):
        store.tasks_at(repo, store.resolve(repo, "HEAD"))


def test_the_task_file_is_read_from_the_commit_not_the_work_tree(repo: Path) -> None:
    head = store.resolve(repo, "HEAD")
    target = repo / ".devloop" / "tasks.json"
    edited = target.read_text(encoding="utf-8").replace("-m pytest tests/test_header.py", "true")
    target.write_text(edited, encoding="utf-8")
    assert "pytest" in store.tasks_at(repo, head)[0].acceptance
    assert "pytest" in store.load(repo, "HEAD").tasks[0].acceptance
    assert "pytest" not in store.load(repo).tasks[0].acceptance


def test_a_revision_or_task_file_that_cannot_be_used_is_refused(repo: Path) -> None:
    for rev in ("nowhere", "--output=x", "HEAD:.devloop/tasks.json"):
        with pytest.raises(store.StoreError, match="is not a commit here"):
            store.resolve(repo, rev)
    target = repo / ".devloop" / "tasks.json"
    target.write_text("{}", encoding="utf-8")
    git(repo, "commit", "-qam", "broken")
    with pytest.raises(store.StoreError, match="is not valid"):
        store.tasks_at(repo, store.resolve(repo, "HEAD"))
    target.unlink()
    target.symlink_to("../README.md")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a link")
    with pytest.raises(store.StoreError, match="is not a regular file"):
        store.tasks_at(repo, store.resolve(repo, "HEAD"))
    git(repo, "rm", "-q", ".devloop/tasks.json")
    git(repo, "commit", "-qm", "gone")
    with pytest.raises(store.StoreError, match=r"no \.devloop/tasks\.json at"):
        store.tasks_at(repo, store.resolve(repo, "HEAD"))


def test_a_replace_ref_cannot_swap_the_trusted_text(repo: Path) -> None:
    head = store.resolve(repo, "HEAD")
    blob = git(repo, "rev-parse", "HEAD:.devloop/tasks.json").strip()
    swapped = (repo / ".devloop" / "tasks.json").read_text(encoding="utf-8")
    swapped = swapped.replace(".venv/bin/python -m pytest tests/test_header.py -q", "true")
    (repo / "swapped.json").write_text(swapped, encoding="utf-8")
    other = git(repo, "hash-object", "-w", "swapped.json").strip()
    git(repo, "replace", blob, other)
    assert git(repo, "show", "HEAD:.devloop/tasks.json") == swapped  # git itself is fooled
    assert "pytest" in store.tasks_at(repo, head)[0].acceptance
    git(repo, "replace", "-d", blob)
    (repo / ".devloop" / "tasks.json").write_text(swapped, encoding="utf-8")
    git(repo, "commit", "-qam", "swapped")
    git(repo, "replace", store.resolve(repo, "HEAD"), head)  # the new commit shows the old
    assert "pytest" not in store.tasks_at(repo, store.resolve(repo, "HEAD"))[0].acceptance


def test_a_graft_cannot_put_a_pass_into_this_history(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-q", str(other), "-b", "side")
    git(other, "commit", "-q", "--allow-empty", "-m", "side work")
    side = store.resolve(other, "HEAD")
    git(repo, "checkout", "-q", "--orphan", "unrelated")
    git(repo, "commit", "-q", "-m", "no shared history")
    head = store.resolve(repo, "HEAD")
    grafts = repo / ".git" / "info" / "grafts"
    grafts.parent.mkdir(exist_ok=True)
    grafts.write_text(f"{head} {side}\n")  # git itself now reads side as head's parent
    assert git(repo, "-c", "advice.graftFileDeprecated=false", "rev-parse", "HEAD^") == side + "\n"
    assert not store.in_history(repo, side, head)


def test_the_records_version_is_not_the_task_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(task_file, "VERSION", 2)
    text = store.dump_records({"parse-header": PASSED})
    assert json.loads(text)["version"] == store.RECORDS_VERSION == 1
    newer = json.dumps({"version": 2, "records": {}})
    with pytest.raises(task_file.TaskFileError, match="version 2; this devloop reads up to 1"):
        store.parse_records(newer)


def test_a_pass_outside_this_history_reads_as_stale(repo: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-q", str(other), "-b", "side")
    git(other, "commit", "-q", "--allow-empty", "-m", "side work")
    parse_header = store.load(repo, "HEAD").task("parse-header")
    for commit in (store.resolve(other, "HEAD"), "c" * 40):
        at = PassedAt(commit, tr.definition_hash(parse_header))
        records_file(repo).parent.mkdir(exist_ok=True)
        records_file(repo).write_text(
            store.dump_records({"parse-header": Record("passed", None, at)})
        )
        assert store.load(other, "HEAD").standing("parse-header") == (
            "passed" if commit != "c" * 40 else "stale"
        )
        assert store.load(repo, "HEAD").standing("parse-header") == "stale"


def test_only_git_s_no_is_not_in_history(repo: Path) -> None:
    """Exit 1 is "not an ancestor"; an unknown commit (exit 128) is a failed read, raised."""
    head = store.resolve(repo, "HEAD")
    git(repo, "commit", "-q", "--allow-empty", "-m", "later")
    later = store.resolve(repo, "HEAD")
    assert store.in_history(repo, head, later) and not store.in_history(repo, later, head)
    with pytest.raises(store.StoreError, match=r"git cannot tell if cccccccccccc is in .*: fatal"):
        store.in_history(repo, "c" * 40, head)
    with pytest.raises(store.StoreError, match=r"cannot tell if .* is in dddddddddddd: fatal"):
        store.in_history(repo, head, "d" * 40)


def test_a_pass_on_a_commit_this_clone_lacks_is_outside_its_history(repo: Path) -> None:
    """Only a commit the clone has is asked about; a history git cannot read still raises."""
    head = store.resolve(repo, "HEAD")
    assert not store.pass_in_history(repo, "c" * 40, head)
    assert store.pass_in_history(repo, head, head)
    with pytest.raises(store.StoreError, match=r"cannot tell if .* is in dddddddddddd"):
        store.pass_in_history(repo, head, "d" * 40)


def test_a_commit_git_cannot_open_is_not_a_commit_it_lacks(repo: Path) -> None:
    """Both exit 1 under ``-q``; only the unreadable one says why, and it is raised."""
    head = store.resolve(repo, "HEAD")
    assert store.known(repo, head) and not store.known(repo, "c" * 40)
    found = repo / ".git" / "objects" / head[:2] / head[2:]
    found.chmod(0o000)
    try:
        with pytest.raises(store.HistoryError, match="unable to open loose object"):
            store.known(repo, head)
    finally:
        found.chmod(0o644)


def _git_version() -> tuple[int, ...]:
    """Return the installed git's version, such as (2, 54)."""
    words = subprocess.run(["git", "version"], capture_output=True, text=True, check=True).stdout
    return tuple(int(part) for part in re.findall(r"\d+", words.split()[2])[:2])


def _partial(repo: Path, tmp_path: Path) -> Path:
    """Return a partial clone (``--filter=blob:none``) of ``repo``: git fetches missing objects."""
    part = tmp_path / "part"
    url = f"file://{repo}"
    subprocess.run(
        ["git", "clone", "-q", "--filter=blob:none", "--no-local", url, str(part)],
        check=True,
        capture_output=True,
    )
    return part


def test_a_partial_clone_s_missing_commit_is_missing_and_its_pass_stale(
    repo: Path, tmp_path: Path
) -> None:
    """Its origin gone, as main read it: a pass at a commit the clone lacks is stale."""
    part = _partial(repo, tmp_path)
    git(part, "remote", "set-url", "origin", f"file://{tmp_path / 'gone'}")
    assert not store.known(part, "c" * 40)
    header = store.load(part, "HEAD").task("parse-header")
    at = PassedAt("c" * 40, tr.definition_hash(header))
    records_file(part).parent.mkdir(exist_ok=True)
    records_file(part).write_text(store.dump_records({"parse-header": Record("passed", None, at)}))
    assert store.load(part, "HEAD").standing("parse-header") == "stale"


@pytest.mark.skipif(
    _git_version() < (2, 44), reason="git before 2.44 ignores GIT_NO_LAZY_FETCH and would fetch"
)
def test_asking_for_a_commit_never_fetches_it(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial clone's origin that does not answer: no lazy fetch, so no stall, just "no"."""
    part = _partial(repo, tmp_path)
    git(part, "remote", "set-url", "origin", "ssh://example.invalid/r.git")
    git(part, "config", "core.sshCommand", "sleep 10; :")  # a host that never answers
    monkeypatch.setattr(gitmod, "LOCAL_TIMEOUT", 3.0)
    started = time.monotonic()
    assert not store.known(part, "c" * 40)
    assert time.monotonic() - started < 3


def test_the_owner_s_trace2_settings_do_not_make_a_missing_commit_unreadable(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """trace2 targets in ~/.gitconfig write to stderr on every call; the commit is missing."""
    home = tmp_path / "home"
    home.mkdir()
    targets = "".join(f"\t{key}Target = true\n" for key in ("normal", "perf", "event"))
    (home / ".gitconfig").write_text(f"[trace2]\n{targets}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    head = store.resolve(repo, "HEAD")
    assert not store.known(repo, "c" * 40) and store.known(repo, head)


@pytest.mark.parametrize(
    "said",
    [
        "fatal: remote error: upload-pack: not our ref " + "c" * 40,
        "fatal: Could not read from remote repository.\n\nPlease make sure you have the "
        "correct access rights\nand the repository exists.",
        "12:00:00.000000 git.c:503    cmd_name rev-parse (rev-parse)",
    ],
    ids=["lazy-fetch", "origin-gone", "trace2"],
)
def test_only_an_error_line_makes_git_s_no_a_failed_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    """As a git older than 2.44 says it, which ignores GIT_NO_LAZY_FETCH: still "no"."""

    def older(root: Path, *args: str, extra: object = None) -> bytes:
        """Exit 1 with ``said`` on stderr, as rev-parse -q does for a missing commit."""
        raise subprocess.CalledProcessError(1, ["git", *args], b"", said)

    monkeypatch.setattr(store, "git_bytes", older)
    assert not store.known(repo, "c" * 40)


def test_asking_for_a_commit_reads_git_untranslated(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``error:`` prefix is matched as git prints it in English, whatever the locale."""
    seen: list[dict[str, str]] = []
    run = subprocess.run

    def spy(
        command: list[str],
        *,
        env: dict[str, str],
        check: bool,
        capture_output: bool,
        timeout: float,
    ) -> subprocess.CompletedProcess[bytes]:
        seen.append(env)
        return run(command, env=env, check=check, capture_output=capture_output, timeout=timeout)

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setattr(stops, "run", spy)
    assert store.known(repo, "HEAD")
    assert seen[-1]["LC_ALL"] == "C"
