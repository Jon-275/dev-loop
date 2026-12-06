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

import hashlib
import os
import signal
import stat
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
from devloop.git import GitTimeout
from devloop.task_file import Task
from devloop.task_records import Failed, Passed, Record, TaskFile
from devloop.task_store import (
    HistoryError,
    StoreError,
    common_dir,
    load,
    pass_in_history,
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
#: The signals that stop a run, unless the caller ignores them.
STOPPING = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
#: Seconds between looks, while a command runs, for a stopping signal noted meanwhile.
SLICE = 0.1
#: The stopping signals noted while ``verify`` runs (see :func:`_noting`).
_stops: list[int] = []
#: The stops a caller's own handler noted (:func:`note_stop`): kept until the caller
#: forgets them, so a stop noted before ``verify`` began still starts nothing.
_held: list[int] = []
#: What a runner returns: the command's exit code, or why there is none.
Ran = int | str
Runner = Callable[[Task, Path, Path], Ran]


class Unreadable(Exception):
    """The tree cannot be judged: git reads another folder, or it holds a submodule."""


#: Why a path that only the byte-for-byte compare sees is not clean.
RAW_ONLY = (
    "bytes differ from HEAD: converted on checkout by .gitattributes (eol, LFS, filter),"
    " or a stale index"
)


def tree_state(root: Path) -> tuple[str, list[str]]:
    """Return ``HEAD``'s full id and every path that keeps the work tree from being clean.

    A path is listed when its bytes or mode differ from ``HEAD``'s (:func:`changed_files`,
    which trusts no index, attribute or filter; tagged when git's status does not see it),
    when git's status names it (changed, staged or untracked), when it is marked
    assume-unchanged or skip-worktree, or when it is untracked and only a rule outside the
    commit hides it: ``.git/info/exclude``, ``core.excludesFile``, or a ``.gitignore`` that
    is itself untracked. Files that the committed ``.gitignore`` files ignore are not looked
    at. Replace refs and grafts are ignored.

    Raises:
        subprocess.CalledProcessError: a git command failed, so the tree was not read.
        Unreadable: git's work tree is not ``root`` (``core.worktree``, or a bare clone),
            or ``HEAD`` holds a submodule, which is not verified.

    """
    top = plain_git(root, "rev-parse", "--show-toplevel").removesuffix("\n")
    if Path(top).resolve() != root.resolve():
        raise Unreadable(f"git's work tree here is {top}, not {root} (core.worktree?)")
    head = plain_git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    settings = ("fsmonitor=false", "untrackedCache=false", "fileMode=true", "checkStat=default")
    strict = [arg for one in (*settings, "trustctime=true") for arg in ("-c", f"core.{one}")]
    status = plain_git(
        root, *strict, "status", "--porcelain=v1", "-z", "-uall", "--ignore-submodules=none"
    )
    listed = plain_git(root, *strict, "ls-files", "-v", "-z")
    per_directory = ("--exclude-per-directory=.gitignore", "-z")
    untracked = plain_git(root, *strict, "ls-files", "-o", *per_directory)
    ignored = plain_git(root, *strict, "ls-files", "-o", "-i", "--directory", *per_directory)
    entries = _status_entries(status)
    seen = [path for _, path in entries]
    hidden = [entry[2:] for entry in listed.split("\0") if entry[:1] not in ("", "H")]
    raw = changed_files(root, head)
    paths = [path if path in seen + hidden else f"{path} ({RAW_ONLY})" for path in raw]
    paths += seen + [f"{path} (hidden)" for path in hidden]
    paths += [f"{entry} (excluded locally)" for entry in untracked.split("\0") if entry]
    paths += [_ignore_file(entry) for entry in ignored.split("\0") if entry]
    paths = [path for path in paths if path]
    untracked_here = {f"{path} (excluded locally)" for code, path in entries if code == "??"}
    return head, sorted(set(paths) - untracked_here)


def _ignore_file(path: str) -> str:
    """Return how to report ``path`` if it is an untracked ``.gitignore``, else ``""``.

    Tools such as pytest, mypy, ruff and uv write ``<cache>/.gitignore`` holding ``*``, which
    hides the cache from git. The cure is a committed ignore line for that cache.
    """
    folder, _, name = path.rpartition("/")
    if name != ".gitignore":
        return ""
    if not folder:
        return f"{path} (an untracked .gitignore: commit it or remove it)"
    advice = f"if a tool wrote it, commit a line '{folder}/' to .gitignore"
    return f"{path} (an untracked .gitignore; {advice})"


def changed_files(root: Path, head: str) -> list[str]:
    """Return every path ``head`` tracks whose bytes or mode in ``root`` are not ``head``'s.

    Each file is read and hashed as git hashes a blob, with no index, attribute or filter
    involved, so neither a stale index nor a clean filter can make a change look committed.
    A file that git converts on checkout (line endings, Git LFS, a smudge filter) therefore
    reads as changed. A path under a symbolic link to a folder reads as changed.
    Cost: every tracked file is read in full, each time.

    Raises:
        subprocess.CalledProcessError: git could not list ``head``'s tree.
        Unreadable: ``head`` holds a submodule (a ``160000`` entry), whose own index could
            hide a change: it is not read.

    """
    algorithm = plain_git(root, "rev-parse", "--show-object-format").strip()
    real = root.resolve()
    changed, submodules = [], []
    for entry in plain_git(root, "ls-tree", "-r", "-z", "--full-tree", head).split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, kind, blob = meta.split()
        if mode == "160000":
            submodules.append(path)
        elif kind == "blob" and _blob_id(real, path, algorithm) != (mode, blob):
            changed.append(path)
    if submodules:
        raise Unreadable(f"submodules are not verified ({_paths(submodules)})")
    return changed


def _blob_id(real: Path, path: str, algorithm: str) -> tuple[str, str] | None:
    """Return the git mode and blob id of ``real / path`` as it is now; None if it has none.

    The file is opened without following a link and without waiting, so a FIFO swapped in
    never blocks the read, and it is read only if the opened file is a regular file.
    """
    file = real / path
    try:
        if Path(os.path.realpath(file.parent)) != file.parent:
            return None  # a folder on the way is a link: the bytes are elsewhere
        if stat.S_ISLNK(os.lstat(file).st_mode):
            target = os.fsencode(os.readlink(file))
            digest = hashlib.new(algorithm, b"blob %d\0%s" % (len(target), target))
            return "120000", digest.hexdigest()
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with open(os.open(file, flags), "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            digest = hashlib.new(algorithm, b"blob %d\0" % info.st_size)
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
    except OSError:
        return None
    return ("100755" if info.st_mode & 0o100 else "100644"), digest.hexdigest()


def _status_entries(status: str) -> list[tuple[str, str]]:
    """Return each ``(XY, path)`` that a ``status --porcelain=v1 -z`` output names, in order.

    The old path of a rename or copy is a field of its own with no ``XY `` prefix; it is
    taken whole, with the same ``XY``.
    """
    fields, entries = iter(status.split("\0")), []
    for entry in fields:
        if entry:
            entries.append((entry[:2], entry[3:]))
            if {"R", "C"} & set(entry[:2]):
                entries.append((entry[:2], next(fields, "")))
    return [(code, path) for code, path in entries if path]


def log_name(root: Path, task_id: str) -> str:
    """Return the log's file name for ``task_id`` in ``root``'s worktree, unique in the clone.

    The main worktree's is ``<id>.log``; a linked one's is ``<id>.<its name>.log``, so a
    linked worktree named ``main`` never shares the main worktree's log.
    """
    own = Path(
        plain_git(root, "rev-parse", "--path-format=absolute", "--git-dir").removesuffix("\n")
    )
    return f"{task_id}.log" if own == common_dir(root) else f"{task_id}.{own.name}.log"


def _paths(paths: Sequence[str]) -> str:
    """Return ``paths`` for a message: their number, and the first twenty by name."""
    more = f", and {len(paths) - 20} more" if len(paths) > 20 else ""
    return f"{len(paths)} path(s): {', '.join(paths[:20])}{more}"


def _environment() -> dict[str, str]:
    """Return the caller's environment without ``GIT_*``: the command sees this clone only."""
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def _copy(source: int, sink: int, cap: int) -> None:
    """Copy ``source`` to ``sink`` until end of file, keeping at most ``cap`` bytes.

    What comes after the cap, or after the log cannot be written, is read and thrown away,
    so the command never blocks on a full pipe; one line at the cap says so. Both
    descriptors are closed at the end.
    """
    kept = 0
    with open(source, "rb", buffering=0) as pipe, open(sink, "wb", buffering=0) as log:
        while chunk := pipe.read(65536):
            if kept >= cap:
                continue
            part = chunk[: cap - kept]
            try:
                kept += log.write(part) or 0
                if kept >= cap:
                    note = f"\n[devloop: the log stops at {cap} bytes; the rest was discarded]\n"
                    log.write(note.encode())
            except OSError:
                kept = cap  # the log stops here; the exit code is still what is judged


def run_command(task: Task, root: Path, log: Path) -> Ran:
    """Run ``task``'s acceptance command in ``root``; return its exit code, or why none.

    It runs under ``/bin/sh`` with no input, in its own process group, which is killed at
    the task's timeout and whenever this returns or is interrupted, so nothing it started
    is left running (a child that starts its own session escapes this). The first
    :data:`LOG_CAP` bytes of its output go to ``log``. A stop noted already starts nothing.
    """
    _stop_if_noted()
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        sink = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        return f"its log cannot be written: {error}"
    source, pipe = os.pipe()
    try:
        _stop_if_noted()  # noted during the setup above: still nothing is started
        child = _start(task, root, pipe)
    except (OSError, ValueError) as error:  # ValueError: a NUL in the command
        for descriptor in (source, sink):
            os.close(descriptor)
        return f"the command could not start: {error}"
    except KeyboardInterrupt:
        for descriptor in (source, sink):
            os.close(descriptor)
        raise
    finally:
        os.close(pipe)
    copier = threading.Thread(target=_copy, args=(source, sink, LOG_CAP), daemon=True)
    try:
        copier.start()
        return _wait(child, task.timeout)
    except RuntimeError as error:  # only start raises it: no thread, so the run is not judged
        for descriptor in (source, sink):
            os.close(descriptor)
        return f"its output could not be copied: {error}"
    except subprocess.TimeoutExpired:
        return f"timed out after {task.timeout} s"
    finally:  # kill first, then reap: also on an interruption
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        child.wait()
        if copier.ident is not None:
            copier.join(timeout=5)  # a child in its own session may hold the pipe open


def _start(task: Task, root: Path, output: int) -> subprocess.Popen[bytes]:
    """Start ``task``'s command under ``/bin/sh`` in its own process group, output to ``output``."""
    return subprocess.Popen(
        ["/bin/sh", "-c", task.acceptance],
        cwd=root,
        env=_environment(),
        stdin=subprocess.DEVNULL,
        stdout=output,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def note_stop(number: int) -> None:
    """Note a stopping signal from a caller's own handler (``devloop run``'s judge).

    The running command's group is killed at its next look, and nothing more is
    started, until the caller calls :func:`forget_stops`. Unlike :func:`_noting`'s own
    stops, these are not cleared when ``verify`` begins or ends.
    """
    _held.append(number)


def forget_stops() -> None:
    """Forget the stops a caller's own handler noted, once the caller has acted on them."""
    _held.clear()


def _stopped() -> bool:
    """Return whether a stop is noted, by :func:`_noting` or by a caller's own handler."""
    return bool(_stops or _held)


def _stop_if_noted() -> None:
    """Raise KeyboardInterrupt if a stop is noted, so nothing more is started."""
    if _stopped():
        raise KeyboardInterrupt


def _wait(child: subprocess.Popen[bytes], timeout: float) -> int:
    """Wait for ``child`` up to ``timeout`` seconds, in slices; return its exit code.

    Call it inside the ``try`` whose ``finally`` kills the child's group. Raises
    KeyboardInterrupt once a stop is noted (:func:`_noting`), at any point so far, and
    subprocess.TimeoutExpired at the time limit.
    """
    deadline = time.monotonic() + timeout
    while not _stopped():
        try:
            code = child.wait(timeout=max(0.0, min(SLICE, deadline - time.monotonic())))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise
            continue
        _stop_if_noted()  # a stop noted while it ended: an interrupted run is not judged
        return code
    raise KeyboardInterrupt


@contextmanager
def _noting() -> Iterator[list[int]]:
    """Note SIGTERM, SIGHUP and Ctrl-C in ``_stops``; the run stops at the next safe point.

    A handler that raised could land anywhere: inside ``Popen`` or before the ``try`` whose
    ``finally`` kills the command's group, which then kept running. Noted instead, a stop
    ends :func:`_wait` inside that ``try`` (so the group is killed); ``tasks verify`` and
    ``devloop verify`` then leave what is not yet run as not run. A signal the caller
    ignores stays ignored. A caller's own handler (``devloop run``'s judge) is restored on
    the way out and the first stop is delivered to it again then, at a safe point, as
    ``session.launch`` does. Yields a list that holds, once the block ends, every stop
    noted in it.
    """
    _stops.clear()
    noted: list[int] = []
    if threading.current_thread() is not threading.main_thread():
        yield noted
        return

    def note(number: int, frame: FrameType | None) -> None:
        """Remember the signal; the run looks for it at its next safe point."""
        _stops.append(number)

    before = {number: signal.getsignal(number) for number in STOPPING}
    for number, handler in before.items():
        if handler != signal.SIG_IGN:
            signal.signal(number, note)
    try:
        yield noted
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
        noted.extend(_stops)  # read after the handlers are back, so no stop is lost
        _stops.clear()
        # Only a function the caller set is its own handler: SIG_DFL, and Python's
        # default_int_handler for Ctrl-C, are defaults, and this run reports the stop.
        caller = {
            int(n) for n, h in before.items() if callable(h) and h is not signal.default_int_handler
        }
        own = [n for n in noted if n in caller]
        if own:  # the caller's own handler gets its stop, now the group is killed
            signal.raise_signal(own[0])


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
    changed is reported; if this task's own record changed, this run is not judged.

    Raises:
        KeyboardInterrupt: the run was interrupted; nothing was written.
        _TreeChanged: the tree or ``HEAD`` is not as it was; nothing was written.
        _OthersChanged: another task's record changed during the run; nothing was written.
        StoreError: the records, or the history of the pass a failure rests on, cannot be
            read; nothing was written.
        GitTimeout: git did not answer; nothing was written.

    """
    before = read_records(root)
    record = before.get(task.id, Record())
    if tr.blocked(record):
        return Outcome(task.id, "not run", "blocked")
    started = time.monotonic()
    ran = run(task, root, log)
    seconds = time.monotonic() - started
    try:
        after = read_records(root)
    except subprocess.CalledProcessError as error:  # the command moved or removed .git
        raise StoreError(f"the records cannot be read after it ran: {_why(error)}") from error
    own_changed = after.get(task.id, Record()) != record
    changed = sorted(k for k in {*before, *after} - {task.id} if before.get(k) != after.get(k))
    if changed:
        raise _OthersChanged(task.id, changed)
    try:
        tree = tree_state(root)
    except (subprocess.CalledProcessError, Unreadable) as error:
        cause = f"the tree could not be read after it ran: {_why(error)}"
        raise _TreeChanged(task.id, cause) from error
    if tree != (head, []):
        what = _paths(tree[1]) if tree[1] else f"HEAD moved to {tree[0][:12]}"
        raise _TreeChanged(task.id, f"the work tree changed while it ran ({what})")
    if isinstance(ran, str):
        return Outcome(task.id, "not judged", ran, None, log, seconds)
    if own_changed:  # the command, or another verify, wrote this task's record
        cause = "its record changed while the command ran"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    if not 0 <= ran <= 125:
        cause = f"exit {ran}: the command could not run or was killed"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    new = tr.move(task, record, Passed(head) if ran == 0 else Failed(head, ran))
    verdict = "passed" if ran == 0 else "failed" if new is record else "regressed"
    done = Outcome(task.id, verdict, "" if ran == 0 else f"exit {ran}", ran, log, seconds)
    passed_at = record.passed_at
    depends = new != record or record.regressed is not None  # the outcome rests on that pass
    if ran and passed_at and depends and not pass_in_history(root, passed_at.commit, head):
        cause = f"exit {ran}, but its pass at {passed_at.commit[:12]} is not in this history"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    if new == record:
        return done
    try:
        if not update_record(root, task.id, record, new):
            cause = "its record changed while the command ran"
            return Outcome(task.id, "not judged", cause, ran, log, seconds)
    except GitTimeout:  # nothing was written: verify stops at it, as at any other
        raise
    except OSError as error:
        cause = f"its record could not be written: {error}"
        return Outcome(task.id, "not judged", cause, ran, log, seconds)
    return done


def _why(error: subprocess.CalledProcessError | Unreadable | GitTimeout) -> str:
    """Return what git said, or why its view was not trusted, or that it did not answer."""
    if isinstance(error, Unreadable | GitTimeout):
        return str(error)
    return str(error.stderr).strip()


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
        GitTimeout: git did not answer before any task ran (once one has run, the task is
            not judged with git's words and the rest are not run).
        tr.UnknownTask: an id in ``ids`` is not a task at ``rev``.

    """
    commit = resolve(root, rev)
    file = TaskFile(tasks_at(root, commit), read_records(root))
    chosen = file.tasks if ids is None else tuple(file.task(i) for i in dict.fromkeys(ids))
    first = [t for t in chosen if file.record(t.id).state in ("passed", "merged")]
    order = first + [t for t in chosen if t not in first]
    logs = common_dir(root) / LOGS
    try:
        head, dirty = tree_state(root)
    except (subprocess.CalledProcessError, Unreadable, GitTimeout) as error:
        cause = f"the work tree cannot be judged: {_why(error)}"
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
    with _noting():
        for task in order:
            if _stopped() and not stopped:  # noted between commands: nothing more is run
                stopped = "interrupted"
            if stopped:
                outcomes.append(Outcome(task.id, "not judged", f"not run: {stopped}"))
            elif task.id in differs:
                cause = f"its definition at HEAD differs from the one at {commit[:12]}"
                outcomes.append(Outcome(task.id, "not judged", cause))
            else:
                log: Path | None = None
                try:  # the log's name asks git too: a timeout there stops here, named
                    log = logs / log_name(root, task.id)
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
                except HistoryError as error:
                    stopped = "git cannot read a history"
                    outcomes.append(Outcome(task.id, "not judged", str(error), log=log))
                except StoreError as error:
                    stopped = "the records cannot be read"
                    outcomes.append(Outcome(task.id, "not judged", str(error), log=log))
                except GitTimeout as error:  # nothing was recorded from it
                    stopped = "git did not answer"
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
    except (StoreError, tr.UnknownTask, subprocess.CalledProcessError, GitTimeout) as error:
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
