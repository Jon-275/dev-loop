"""Where a task's record is kept, and how the task file is read from a commit.

Records live in ``<git common dir>/devloop/task-records.json``: outside the work tree, so
recording never dirties it, never committed, and shared by every worktree of the clone.
Only :func:`read_records` and :func:`update_record` know that path. The file is not
tamper-proof: anyone who can write the clone can write it.

The task file can be read from a commit (:func:`tasks_at`), so that what is run is the
text of a revision somebody trusts and never text that exists only in a work tree. Every
git command here ignores replace refs and grafts (:func:`plain_git`): a local ``git
replace`` could otherwise swap the trusted text, or a commit's history, for another, and a
``.git/info/grafts`` line could give a commit any parents. Every git command here is
stopped after :data:`devloop.git.LOCAL_TIMEOUT` and raised as
:class:`~devloop.git.GitTimeout`: never an answer, never a :class:`StoreError`.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

from devloop import git as gitmod
from devloop import stops
from devloop import task_file as tf
from devloop import task_records as tr
from devloop.atomic import NotFlushed, replace_file
from devloop.task_file import Task
from devloop.task_records import PassedAt, Record, Regressed, TaskFile

RECORDS = "devloop/task-records.json"
#: The records file's own schema version, raised by a change to it (not to the task file).
RECORDS_VERSION = 1
_RECORD_KEYS = {"state", "pr", "passed_at", "regressed"}


class StoreError(Exception):
    """A revision, the task file at it, or the records cannot be read."""


class HistoryError(StoreError):
    """Git cannot tell whether a commit is in a history, or cannot read a commit."""


def git_bytes(root: Path, *args: str, extra: Mapping[str, str] | None = None) -> bytes:
    """Run git in ``root`` with replace refs and grafts ignored; return its output as bytes.

    No ``GIT_*`` variable is inherited; the variables in ``extra`` are set after.
    ``--no-replace-objects`` does not turn grafts off, so the graft file is pointed at an
    empty one. The call is stopped after :data:`devloop.git.LOCAL_TIMEOUT` seconds, read at
    call time.

    Raises:
        devloop.git.GitTimeout: git did not answer in time (an ``OSError``; never a
            ``CalledProcessError`` or a :class:`StoreError`, which callers read as answers).
        subprocess.CalledProcessError: git failed; its message is in ``stderr``, as text.

    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    seconds = gitmod.LOCAL_TIMEOUT
    try:
        done = stops.run(
            ["git", "-C", str(root), "--no-replace-objects", *args],
            env={**env, "GIT_GRAFT_FILE": os.devnull, **(extra or {})},
            check=False,
            capture_output=True,
            timeout=seconds,
        )
    except subprocess.TimeoutExpired:
        raise gitmod.GitTimeout(args, seconds) from None
    if done.returncode:
        stderr = done.stderr.decode("utf-8", "surrogateescape")
        raise subprocess.CalledProcessError(done.returncode, done.args, done.stdout, stderr)
    return done.stdout


def plain_git(root: Path, *args: str) -> str:
    """Run git as :func:`git_bytes` does; return its output as text.

    A path that is not UTF-8 survives as :func:`os.fsdecode` would give it. File contents
    are not read this way: they must be UTF-8, which :func:`tasks_at` checks.

    Raises:
        subprocess.CalledProcessError: git failed; its message is in ``stderr``.

    """
    return git_bytes(root, *args).decode("utf-8", "surrogateescape")


def common_dir(root: Path) -> Path:
    """Return the clone's common git folder, the same for every worktree of it.

    Only git's final newline is removed: a folder's name may end in a space.
    """
    found = plain_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(found.removesuffix("\n"))


def _said(error: subprocess.CalledProcessError) -> str:
    """Return git's last line (its ``fatal:``, after any hints), or its exit code."""
    lines = str(error.stderr).strip().splitlines()
    return lines[-1] if lines else f"exit {error.returncode}"


def in_history(root: Path, commit: str, head: str) -> bool:
    """Return whether ``commit`` is in ``head``'s history.

    False only on git's own "not an ancestor" (exit 1).

    Raises:
        HistoryError: git cannot tell (an unknown commit or head, a corrupt repository):
            never "not in history".
        devloop.git.GitTimeout: git did not answer.

    """
    try:
        plain_git(root, "merge-base", "--is-ancestor", commit, head)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return False
        said = _said(error)
        raise HistoryError(f"git cannot tell if {commit[:12]} is in {head[:12]}: {said}") from error
    return True


#: What :func:`known` runs git with: no lazy fetch of a missing object, no trace output.
_QUIET = {
    "LC_ALL": "C",  # the ``error:`` prefix, untranslated
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_TRACE2": "0",
    "GIT_TRACE2_PERF": "0",
    "GIT_TRACE2_EVENT": "0",
}


def known(root: Path, commit: str) -> bool:
    """Return whether this clone has ``commit``: false only on git's "no" (exit 1).

    Under ``-q`` an object git cannot open (its file or folder unreadable) exits 1 too,
    but with an ``error:`` line (``unable to open loose object …: Permission denied``):
    that is a failed read. Other lines on stderr are not: a partial clone's failed lazy
    fetch (``fatal: … not our ref``, ``fatal: Could not read from remote repository``) or
    a trace2 target the owner's settings set. Both are also turned off for this call
    (:data:`_QUIET`); a git older than 2.44 ignores ``GIT_NO_LAZY_FETCH``. An unreadable
    pack or index file prints nothing, so it reads as missing: a pass there reads stale.

    Raises:
        HistoryError: git cannot read it otherwise.
        devloop.git.GitTimeout: git did not answer.

    """
    try:
        git_bytes(
            root,
            "rev-parse",
            "-q",
            "--verify",
            "--end-of-options",
            f"{commit}^{{commit}}",
            extra=_QUIET,
        )
    except subprocess.CalledProcessError as error:
        failed = [line for line in str(error.stderr).splitlines() if line.startswith("error:")]
        if error.returncode == 1 and not failed:
            return False
        said = failed[0] if failed else _said(error)
        raise HistoryError(f"git cannot read {commit[:12]}: {said}") from error
    return True


def pass_in_history(root: Path, commit: str, head: str) -> bool:
    """Return whether a pass recorded at ``commit`` is in ``head``'s history.

    False too for a commit this clone does not have (another clone's, or one gone): that
    pass says nothing about this history. A commit it has is asked about as
    :func:`in_history` asks, and raises as it does.
    """
    return known(root, commit) and in_history(root, commit, head)


def _record(data: object) -> Record:
    """Return the record ``data`` holds; raise ValueError naming what is wrong with it."""
    if not isinstance(data, dict) or set(data) != _RECORD_KEYS:
        raise ValueError(f"must be an object with exactly {', '.join(sorted(_RECORD_KEYS))}")
    state, pr, at, bad = (data[key] for key in ("state", "pr", "passed_at", "regressed"))
    if not isinstance(state, str) or not (pr is None or tf.is_int(pr, 1, sys.maxsize)):
        raise ValueError("'state' must be text and 'pr' null or a number, 1 or more")
    passed_at = regressed = None
    if at is not None:
        if not isinstance(at, dict) or set(at) != {"commit", "definition"}:
            raise ValueError("'passed_at' must be null or an object with commit and definition")
        if not all(isinstance(value, str) for value in at.values()):
            raise ValueError("'passed_at' must hold text")
        passed_at = PassedAt(at["commit"], at["definition"])
    if bad is not None:
        if not isinstance(bad, dict) or set(bad) != {"commit", "exit"}:
            raise ValueError("'regressed' must be null or an object with commit and exit")
        if not isinstance(bad["commit"], str) or not tf.is_int(bad["exit"], 1, 125):
            raise ValueError("'regressed' must hold a commit and an exit code, 1 to 125")
        regressed = Regressed(bad["commit"], bad["exit"])
    record = Record(state, pr, passed_at, regressed)
    problems = tr.record_problems(record)
    if problems:
        raise ValueError("; ".join(problems))
    return record


def parse_records(text: str) -> dict[str, Record]:
    """Return the records ``text`` holds, by task id.

    Raises:
        tf.TaskFileError: the text is not a valid records file; every problem is named.

    """
    data = tf.read_json(text)
    if not isinstance(data, dict) or set(data) != {"version", "records"}:
        raise tf.TaskFileError(["the records must be an object with 'version' and 'records'"])
    version, problems = data["version"], []
    if not tf.is_int(version, 1, sys.maxsize):
        problems.append("'version' must be a whole number, 1 or more")
    elif version > RECORDS_VERSION:
        problems.append(
            f"written for version {version}; this devloop reads up to {RECORDS_VERSION}"
        )
    items = data["records"]
    if problems or not isinstance(items, dict):
        raise tf.TaskFileError(problems or ["'records' must be an object keyed by task id"])
    records: dict[str, Record] = {}
    for task_id, item in items.items():
        try:
            records[task_id] = _record(item)
        except ValueError as error:
            problems.append(f"{task_id}: {error}")
    numbers = Counter(record.pr for record in records.values() if record.pr is not None)
    problems += [
        f"pull request {pr} is recorded for {n} tasks" for pr, n in numbers.items() if n > 1
    ]
    if problems:
        raise tf.TaskFileError(problems)
    return records


def dump_records(records: Mapping[str, Record]) -> str:
    """Return ``records`` as the text of a records file."""
    items = {
        task_id: {
            "state": record.state,
            "pr": record.pr,
            "passed_at": record.passed_at and vars(record.passed_at),
            "regressed": record.regressed and vars(record.regressed),
        }
        for task_id, record in sorted(records.items())
    }
    return json.dumps({"version": RECORDS_VERSION, "records": items}, indent=2) + "\n"


def read_records(root: Path) -> dict[str, Record]:
    """Return every record of ``root``'s clone; none when nothing was ever recorded.

    Raises:
        StoreError: the records cannot be read or are not valid. A failed read is never
            "no records": that would turn every pass into ``todo``.

    """
    path = common_dir(root) / RECORDS
    try:
        return parse_records(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, tf.TaskFileError) as error:
        raise StoreError(f"the records in {path} cannot be read: {error}") from error


def update_record(root: Path, task_id: str, expected: Record, new: Record) -> bool:
    """Replace one task's record with ``new`` if it still is ``expected``; say whether it was.

    The check and the write happen under one lock, on the records as they are now, so a
    change made while a command ran is never undone. The file is replaced whole, by a
    rename: a reader, or an interruption, sees the old file or the new one.

    Raises:
        OSError: the file could not be written; the old file is as it was. When only
            the flush of its folder fails after the rename, the record is in place: that
            is a warning on stderr and a return of True, not an error.
        StoreError: the records there now cannot be read, or ``new`` would make them a
            file no read accepts (a record that is not valid, or a pull request another
            task already has); nothing was written.

    """
    path = common_dir(root) / RECORDS
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        records = read_records(root)
        if records.get(task_id, Record()) != expected:
            return False
        records[task_id] = new
        text = dump_records(records)
        try:
            parse_records(text)  # never write a file that no later read would accept
        except tf.TaskFileError as error:
            raise StoreError(
                f"recording {task_id} would leave records no read accepts: {error}"
            ) from error
        try:
            replace_file(path, text, mode=0o600, follow_links=False)
        except NotFlushed as error:  # the record is in place: it was recorded
            print(f"warning: {error}", file=sys.stderr)
    return True


def resolve(root: Path, rev: str) -> str:
    """Return the full id of the commit ``rev`` names; raise StoreError when it names none."""
    try:
        return plain_git(
            root, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}"
        ).strip()
    except subprocess.CalledProcessError as error:
        raise StoreError(f"{rev!r} is not a commit here: {error.stderr.strip()}") from error


def tasks_at(root: Path, commit: str) -> tuple[Task, ...]:
    """Return the tasks defined at ``commit``, read from git and never from the work tree.

    Raises:
        StoreError: the commit has no task file, it is not a regular file there (a link
            could point anywhere), or it is not valid UTF-8 text, as :func:`tf.read_tasks`
            requires of the work tree's file.

    """
    try:
        entry = plain_git(root, "ls-tree", commit, "--", tf.TASKS_FILE).strip()
        if not entry:
            raise StoreError(f"no {tf.TASKS_FILE} at {commit[:12]}")
        mode, kind, blob = entry.split("\t")[0].split()
        if kind != "blob" or not mode.startswith("100"):
            raise StoreError(f"{tf.TASKS_FILE} is not a regular file at {commit[:12]}")
        return tf.parse_tasks(git_bytes(root, "cat-file", "blob", blob).decode("utf-8"))
    except subprocess.CalledProcessError as error:
        raise StoreError(f"git cannot read {commit[:12]}: {error.stderr.strip()}") from error
    except UnicodeDecodeError as error:
        raise StoreError(f"{tf.TASKS_FILE} at {commit[:12]} is not UTF-8 text") from error
    except tf.TaskFileError as error:
        raise StoreError(f"{tf.TASKS_FILE} at {commit[:12]} is not valid: {error}") from error


def load(root: Path, rev: str | None = None) -> TaskFile:
    """Return the tasks (the work tree's, or those at ``rev``) joined with their records.

    A pass recorded on a commit outside ``HEAD``'s history (another worktree's branch, or
    one this clone does not have) reads as ``stale``: it says nothing about this history.
    A history git cannot read is a StoreError, never stale.

    Raises:
        FileNotFoundError, tf.TaskFileError: the work tree's file is missing or not valid.
        StoreError: ``rev``, its task file or the records cannot be read.

    """
    tasks = tf.read_tasks(root) if rev is None else tasks_at(root, resolve(root, rev))
    records = read_records(root)
    try:
        head = resolve(root, "HEAD")
    except StoreError:
        head = ""  # no commit yet: no pass is in this history
    elsewhere = frozenset(
        task_id
        for task_id, record in records.items()
        if record.passed_at is not None
        and not (head and pass_in_history(root, record.passed_at.commit, head))
    )
    return TaskFile(tasks, records, elsewhere)
