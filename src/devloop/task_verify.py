"""``devloop tasks verify``: run each task's acceptance command and record what it saw.

The command text is read from a commit (never the work tree), and runs only on a clean
work tree whose ``HEAD`` is the same before and after. Exit 0 is a pass, 1 to 125 a fail,
and everything else is *not judged*: a dirty tree, a git command that failed, a command
that could not start or was killed, a timeout, an interruption. A run that was not judged
writes nothing.

An acceptance command is arbitrary shell that runs the project's code with the caller's
environment and files. This is not a sandbox, and it does not run in GitHub Actions.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

from devloop import task_records as tr
from devloop.task_file import Task
from devloop.task_records import Failed, Passed, Record, TaskFile
from devloop.task_store import (
    StoreError,
    common_dir,
    in_history,
    load,
    plain_git,
    read_records,
    resolve,
    tasks_at,
    update_record,
)

LOGS = "devloop/task-logs"
#: The most of a command's output a log keeps; the rest is read and thrown away.
LOG_CAP = 8 * 1024 * 1024
VERDICTS = ("passed", "failed", "regressed", "not judged", "not run")
#: What a runner returns: the command's exit code, or why there is none.
Ran = int | str
Runner = Callable[[Task, Path, Path], Ran]


def tree_state(root: Path) -> tuple[str, list[str]]:
    """Return ``HEAD``'s full id and every path that keeps the work tree from being clean.

    A path is listed when git's status names it (changed, staged or untracked), when it is
    marked assume-unchanged or skip-worktree (which hides a change from the status), or
    when it is untracked and only a rule outside the commit hides it: ``.git/info/exclude``,
    ``core.excludesFile``, or a ``.gitignore`` that is itself untracked. Files that the
    committed ``.gitignore`` files ignore are not looked at. File modes are compared even
    when ``core.fileMode`` is false, and replace refs are ignored.

    Raises:
        subprocess.CalledProcessError: a git command failed, so the tree was not read.

    """
    head = plain_git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    strict = [
        part
        for setting in (
            "core.fsmonitor=false",
            "core.untrackedCache=false",
            "core.fileMode=true",
            "core.checkStat=default",
            "core.trustctime=true",
        )
        for part in ("-c", setting)
    ]
    status = plain_git(
        root, *strict, "status", "--porcelain=v1", "-z", "-uall", "--ignore-submodules=none"
    )
    listed = plain_git(root, *strict, "ls-files", "-v", "-z")
    per_directory = ("--exclude-per-directory=.gitignore", "-z")
    untracked = plain_git(root, *strict, "ls-files", "-o", *per_directory)
    ignored = plain_git(root, *strict, "ls-files", "-o", "-i", "--directory", *per_directory)
    paths = [entry[3:] for entry in status.split("\0") if entry]
    paths += [f"{entry[2:]} (hidden)" for entry in listed.split("\0") if entry[:1] not in ("", "H")]
    paths += [f"{entry} (excluded locally)" for entry in untracked.split("\0") if entry]
    paths += [
        f"{entry} (an untracked .gitignore)"
        for entry in ignored.split("\0")
        if entry.rsplit("/", 1)[-1] == ".gitignore"
    ]
    return head, sorted(set(paths) - {f"{p} (excluded locally)" for p in _untracked(status)})


def _untracked(status: str) -> list[str]:
    """Return the untracked paths a ``status --porcelain -z`` output names."""
    return [entry[3:] for entry in status.split("\0") if entry.startswith("?? ")]


def worktree_name(root: Path) -> str:
    """Return a name for ``root``'s worktree, unique within the clone: ``main`` or its own."""
    own = Path(plain_git(root, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    return "main" if own == common_dir(root) else own.name


def _paths(paths: Sequence[str]) -> str:
    """Return ``paths`` for a message: their number, and the first twenty by name."""
    more = f", and {len(paths) - 20} more" if len(paths) > 20 else ""
    return f"{len(paths)} path(s): {', '.join(paths[:20])}{more}"


def _environment() -> dict[str, str]:
    """Return the caller's environment without ``GIT_*``: the command sees this clone only."""
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def _copy(source: int, sink: int, cap: int) -> None:
    """Copy ``source`` to ``sink`` until end of file, keeping at most ``cap`` bytes.

    What comes after the cap is read and thrown away, so the command never blocks on a
    full pipe; one line at the cap says so. Both descriptors are closed at the end.
    """
    kept = 0
    with open(source, "rb", buffering=0) as pipe, open(sink, "wb") as log:
        try:
            while chunk := pipe.read(65536):
                if kept < cap:
                    part = chunk[: cap - kept]
                    log.write(part)
                    kept += len(part)
                    if kept == cap:
                        note = (
                            f"\n[devloop: the log stops at {cap} bytes; the rest was discarded]\n"
                        )
                        log.write(note.encode())
        except OSError:
            pass  # the log stops here; the command's exit code is still what is judged


def run_command(task: Task, root: Path, log: Path) -> Ran:
    """Run ``task``'s acceptance command in ``root``; return its exit code, or why none.

    It runs under ``/bin/sh`` with no input, in its own process group, which is killed at
    the task's timeout and whenever this returns or is interrupted, so nothing it started
    is left running (a child that starts its own session escapes this). The first
    :data:`LOG_CAP` bytes of its output go to ``log``.
    """
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        sink = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        return f"its log cannot be written: {error}"
    source, pipe = os.pipe()
    try:
        child = subprocess.Popen(
            ["/bin/sh", "-c", task.acceptance],
            cwd=root,
            env=_environment(),
            stdin=subprocess.DEVNULL,
            stdout=pipe,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except (OSError, ValueError) as error:  # ValueError: a NUL in the command
        for descriptor in (source, sink):
            os.close(descriptor)
        return f"the command could not start: {error}"
    finally:
        os.close(pipe)
    copier = threading.Thread(target=_copy, args=(source, sink, LOG_CAP), daemon=True)
    copier.start()
    try:
        return child.wait(timeout=task.timeout)
    except subprocess.TimeoutExpired:
        return f"timed out after {task.timeout} s"
    finally:  # kill first, then reap: also on an interruption
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        child.wait()
        copier.join(timeout=5)  # a child in its own session may hold the pipe open


@contextmanager
def _interruptible() -> Iterator[None]:
    """Turn SIGTERM and SIGHUP into KeyboardInterrupt, so the command's group is killed."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(number: int, frame: FrameType | None) -> None:
        """Raise the interruption in the main thread."""
        raise KeyboardInterrupt

    before = {number: signal.signal(number, stop) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


@dataclass(frozen=True)
class Outcome:
    """What verify saw of one task: a verdict, and for anything but a pass, the cause."""

    id: str
    verdict: str
    cause: str = ""
    exit: int | None = None
    log: Path | None = None
    seconds: float = 0.0


@dataclass(frozen=True)
class Report:
    """One verify: the commit the definitions came from, ``HEAD``, and every selected task."""

    definitions: str
    head: str
    outcomes: tuple[Outcome, ...]

    def count(self, verdict: str) -> int:
        """Return how many tasks got ``verdict``."""
        return sum(outcome.verdict == verdict for outcome in self.outcomes)

    @property
    def exit_code(self) -> int:
        """Return 1 when a judged task failed, else 3 unless every task passed, else 0."""
        if self.count("failed") or self.count("regressed"):
            return 1
        return 0 if self.outcomes and self.count("passed") == len(self.outcomes) else 3

    def lines(self) -> list[str]:
        """Return one line per task and a last line whose counts sum to their number."""
        lines = []
        for outcome in self.outcomes:
            cause = f": {outcome.cause}" if outcome.cause else ""
            log = f" (log: {outcome.log})" if outcome.log and outcome.verdict != "passed" else ""
            lines.append(f"{outcome.verdict:<10} {outcome.id}{cause}{log}")
        counts = ", ".join(f"{self.count(verdict)} {verdict}" for verdict in VERDICTS)
        return [*lines, f"{len(self.outcomes)} task(s): {counts}"]


def _judge(root: Path, task: Task, head: str, run: Runner, log: Path) -> Outcome:
    """Run one task on the clean tree at ``head`` and record the result; return its outcome.

    The command is project code and can write the records file. If any other task's
    record is not the same after the run as before, this run is not judged, and what
    changed is reported.

    Raises:
        KeyboardInterrupt: the run was interrupted; nothing was written.
        _TreeChanged: the tree or ``HEAD`` is not as it was; nothing was written.
        _OthersChanged: another task's record changed during the run; nothing was written.
        StoreError: the records cannot be read; nothing was written.

    """
    before = read_records(root)
    record = before.get(task.id, Record())
    if record.state == "blocked":
        return Outcome(task.id, "not run", "blocked")
    started = time.monotonic()
    ran = run(task, root, log)
    seconds = time.monotonic() - started
    after = read_records(root)
    changed = sorted(
        key
        for key in set(before) | set(after)
        if key != task.id and before.get(key) != after.get(key)
    )
    if changed:
        raise _OthersChanged(task.id, changed)
    try:
        tree = tree_state(root)
    except subprocess.CalledProcessError as error:
        raise _TreeChanged(task.id, f"git failed after it ran: {error.stderr.strip()}") from error
    if tree != (head, []):
        what = _paths(tree[1]) if tree[1] else f"HEAD moved to {tree[0][:12]}"
        raise _TreeChanged(task.id, f"the work tree changed while it ran ({what})")
    if isinstance(ran, str):
        return Outcome(task.id, "not judged", ran, None, log, seconds)
    if not 0 <= ran <= 125:
        cause = f"exit {ran}: the command could not run or was killed"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    new = tr.move(task, record, Passed(head) if ran == 0 else Failed(head, ran))
    verdict = "passed" if ran == 0 else "failed" if new is record else "regressed"
    done = Outcome(task.id, verdict, "" if ran == 0 else f"exit {ran}", ran, log, seconds)
    if new == record:
        return done
    passed_at = record.passed_at
    if ran and passed_at is not None and not in_history(root, passed_at.commit, head):
        cause = f"exit {ran}, but its pass at {passed_at.commit[:12]} is not in this history"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    try:
        if not update_record(root, task.id, record, new):
            cause = "its record changed while the command ran"
            return Outcome(task.id, "not judged", cause, ran, log, seconds)
    except OSError as error:
        cause = f"its record could not be written: {error}"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    return done


class _OthersChanged(Exception):
    """Other tasks' records changed while a task's command ran: the command wrote them."""

    def __init__(self, task_id: str, changed: Sequence[str]) -> None:
        """Keep the task whose run it was and the ids whose records changed."""
        cause = f"the record(s) of {', '.join(changed)} changed while it ran, and were kept"
        super().__init__(cause)
        self.task_id, self.cause = task_id, cause


class _TreeChanged(Exception):
    """The work tree or ``HEAD`` changed during a task's run, so nothing more is judged."""

    def __init__(self, task_id: str, cause: str) -> None:
        """Keep the task whose run it was and what was seen."""
        super().__init__(cause)
        self.task_id, self.cause = task_id, cause


def verify(
    root: Path, *, rev: str, ids: Sequence[str] | None = None, run: Runner = run_command
) -> Report:
    """Run the acceptance commands of the tasks defined at ``rev`` and record the results.

    ``rev`` has no default: a loop passes the commit it trusted before an agent's session,
    so the agent cannot pass a task by rewriting its command. ``ids`` selects tasks (all
    when None). Tasks that passed or merged run first, so a regression is seen before
    anything new. Every selected task is in the report exactly once.

    Raises:
        StoreError: ``rev``, the task file at it or the records cannot be read.
        tr.UnknownTask: an id in ``ids`` is not a task at ``rev``.

    """
    commit = resolve(root, rev)
    file = TaskFile(tasks_at(root, commit), read_records(root))
    chosen = file.tasks if ids is None else tuple(file.task(i) for i in dict.fromkeys(ids))
    first = [t for t in chosen if file.record(t.id).state in ("passed", "merged")]
    order = first + [t for t in chosen if t not in first]
    logs = common_dir(root) / LOGS
    worktree = worktree_name(root)
    try:
        head, dirty = tree_state(root)
    except subprocess.CalledProcessError as error:
        cause = f"git could not read the work tree: {error.stderr.strip()}"
        return Report(commit, "", tuple(Outcome(t.id, "not judged", cause) for t in order))
    if dirty:
        cause = f"the work tree is not clean ({_paths(dirty)})"
        return Report(commit, head, tuple(Outcome(t.id, "not judged", cause) for t in order))
    differs: set[str] = set()
    if head != commit:
        try:
            here = {task.id: tr.definition_hash(task) for task in tasks_at(root, head)}
        except StoreError:
            here = {}
        differs = {t.id for t in order if here.get(t.id) != tr.definition_hash(t)}
    outcomes: list[Outcome] = []
    stopped = ""
    with _interruptible():
        for task in order:
            if stopped:
                outcomes.append(Outcome(task.id, "not judged", f"not run: {stopped}"))
            elif task.id in differs:
                cause = f"its definition at HEAD differs from the one at {commit[:12]}"
                outcomes.append(Outcome(task.id, "not judged", cause))
            else:
                log = logs / f"{task.id}.{worktree}.log"
                try:
                    outcomes.append(_judge(root, task, head, run, log))
                except KeyboardInterrupt:
                    stopped = "interrupted"
                    outcomes.append(Outcome(task.id, "not judged", stopped))
                except _TreeChanged as error:
                    stopped = f"the work tree changed while {error.task_id} ran"
                    outcomes.append(Outcome(task.id, "not judged", error.cause))
                except _OthersChanged as error:
                    stopped = f"other records changed while {error.task_id} ran"
                    outcomes.append(Outcome(task.id, "not judged", error.cause, log=log))
                except StoreError as error:
                    stopped = "the records cannot be read"
                    outcomes.append(Outcome(task.id, "not judged", str(error), log=log))
    return Report(commit, head, tuple(outcomes))


def command(root: Path, rev: str, ids: Sequence[str], environ: Mapping[str, str]) -> int:
    """Run ``devloop tasks verify`` and print its report; return the exit code.

    2 it could not start, else 1 a judged task failed, else 3 something was not judged or
    not run, else 0: every selected task passed.
    """
    if environ.get("GITHUB_ACTIONS") == "true":
        print(
            "devloop tasks verify: acceptance commands run on your own machine only, "
            "not in GitHub Actions (docs/tasks.md)",
            file=sys.stderr,
        )
        return 2
    try:
        orphans = tr.summary(load(root, rev)).orphans
        report = verify(root, rev=rev, ids=ids or None)
    except (StoreError, tr.UnknownTask, subprocess.CalledProcessError) as error:
        reason = error.args[0] if isinstance(error, KeyError) else error
        print(f"devloop tasks verify: {reason}", file=sys.stderr)
        return 2
    own = " (this branch's own text)" if report.definitions == report.head else ""
    print(f"Definitions from {report.definitions[:12]}{own}; HEAD {report.head[:12] or 'unread'}.")
    print("Acceptance commands run with your environment and files: this is not a sandbox.")
    print("\n".join(report.lines()))
    if orphans:
        print(f"{len(orphans)} record(s) for ids no task has, kept: {', '.join(orphans)}")
    return report.exit_code
