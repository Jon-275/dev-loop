"""Judge a task's head: its acceptance command, then every local gate, on a clean tree.

A pass needs all of them to exit 0 at ``head`` with the tree unchanged. A command that
failed (exit 1 to 125) is a fail; anything else (a dirty tree, a moved ``HEAD``, a
command that could not start, timed out or was killed, a definition at ``head`` that
differs from the trusted one) is not judged. The acceptance command's text is read at
the trusted commit, so an agent cannot pass by rewriting it (``devloop tasks verify``).

Like ``devloop tasks verify``, the commands run with the caller's environment and files:
this is not a sandbox, and it never runs in GitHub Actions. They run with
``PYTHONSAFEPATH=1`` (:func:`safe_python`), so ``python -m pytest`` does not import a
module the change put beside it in place of pytest's own (``_pytest/``, ``pluggy/``),
and with ``PYTHONDONTWRITEBYTECODE=1``, so Python leaves no ``__pycache__`` in the tree:
otherwise a passing or failing test is not judged wherever the project does not ignore
those files, because the tree changed while it ran.

A pass is the commands' exit status, nothing more: code the change adds can set that
status itself (an ``atexit`` that calls ``os._exit(0)``). No rule here can see that;
the owner's typed yes rests on reading the change.

:func:`fresh` judges in a new checkout of the head that no session has had, so a file a
session left beside its work (an ignored ``.venv`` with its own ``pytest``, say) is not
what runs. The commands must bring what they need, as in CI (``uv run ...``).
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType

from devloop.git import failure
from devloop.run.api import WorldError
from devloop.stops import raise_stopped
from devloop.task_file import Task
from devloop.task_store import StoreError, plain_git
from devloop.task_verify import (
    STOPPING,
    Unreadable,
    forget_stops,
    note_stop,
    run_command,
    tree_state,
    verify,
)


def judge(
    root: Path, task: Task, trusted: str, head: str, gates: Sequence[str], seconds: int, logs: Path
) -> bool | None:
    """Return True if ``task`` passes at ``head`` in ``root``, False if it fails, else None.

    Raises:
        WorldError: the records or the task file at ``trusted`` cannot be read.
        Interrupted: a stop arrived (:func:`stoppable`); the running command is killed.

    """
    with safe_python():
        return stoppable(lambda: _judged(root, task, trusted, head, gates, seconds, logs))


class Interrupted(WorldError):
    """SIGTERM, SIGHUP or Ctrl-C arrived while judging: ``number`` is which.

    A WorldError, so the loop stops (not judged) and starts no session.
    """

    def __init__(self, number: int) -> None:
        """Keep the signal's number."""
        super().__init__(f"interrupted by {signal.Signals(number).name}")
        self.number = number


def stoppable[T](work: Callable[[], T]) -> T:
    """Return ``work()``; a stopping signal while it runs ends it with :class:`Interrupted`.

    The handler only notes the signal (also for :mod:`devloop.task_verify`, whose wait
    then kills the running command's process group and reaps it, and which starts
    nothing more): it never raises in the middle of starting or killing a command. Only
    a signal still at its default is taken: one the caller ignores stays ignored (under
    ``nohup``, a hangup does not stop the judge), and a caller's own handler keeps it.
    ``devloop run``'s own handler (:func:`~devloop.run.api.raise_stopped`) counts as a
    default: it raises, so the judge takes the signal from it and kills the command first.
    """
    if threading.current_thread() is not threading.main_thread():
        return work()  # only the main thread can set handlers
    noted: list[int] = []

    def note(number: int, frame: FrameType | None) -> None:
        """Note the stop; the running command sees it at its next look."""
        noted.append(number)
        note_stop(number)

    before = {number: signal.getsignal(number) for number in STOPPING}
    for number, handler in before.items():
        if _default(number, handler):
            signal.signal(number, note)
    try:
        try:
            result = work()
        except KeyboardInterrupt:  # the running command, killed for a stop noted here
            if not noted:
                raise
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)
        forget_stops()
    if noted:
        raise Interrupted(noted[0])
    return result


def _default(number: int, handler: object) -> bool:
    """Return whether ``handler`` is a default for ``number``, which :func:`stoppable` takes.

    SIG_DFL, Python's own Ctrl-C handler, and ``devloop run``'s handler that raises.
    """
    if number == signal.SIGINT:
        return handler is signal.default_int_handler
    return handler is signal.SIG_DFL or handler is raise_stopped


#: What :func:`safe_python` sets while the commands run.
SAFE_PYTHON = {"PYTHONSAFEPATH": "1", "PYTHONDONTWRITEBYTECODE": "1"}


@contextmanager
def safe_python() -> Iterator[None]:
    """Run the commands inside with :data:`SAFE_PYTHON` set, then put the variables back.

    Python then leaves the working folder off the front of ``sys.path``, so a module the
    change adds there cannot stand in for one the test runner imports; and it writes no
    bytecode, so running the tests does not change the tree being judged.
    """
    before = {name: os.environ.get(name) for name in SAFE_PYTHON}
    os.environ.update(SAFE_PYTHON)
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                del os.environ[name]
            else:
                os.environ[name] = value


def _judged(
    root: Path, task: Task, trusted: str, head: str, gates: Sequence[str], seconds: int, logs: Path
) -> bool | None:
    """Judge as :func:`judge` says, in the environment it set."""
    try:
        report = verify(root, rev=trusted, ids=[task.id])
    except StoreError as error:
        raise WorldError(f"{task.id} cannot be judged: {error}") from error
    (outcome,) = report.outcomes
    if report.head != head or outcome.verdict not in ("passed", "failed", "regressed"):
        return None
    if outcome.verdict != "passed":
        return False
    for number, gate in enumerate(gates, start=1):
        check = Task(f"gate-{number}", gate, 3, ("*",), gate, timeout=seconds)
        ran = run_command(check, root, logs / f"{task.id}.{head[:12]}.gate-{number}.log")
        if isinstance(ran, str) or not 0 <= ran <= 125 or not _unchanged(root, head):
            return None
        if ran:
            return False
    return True


def _unchanged(root: Path, head: str) -> bool:
    """Return whether ``root`` is still clean at ``head`` (false when git cannot tell)."""
    try:
        return tree_state(root) == (head, [])
    except (subprocess.CalledProcessError, Unreadable):
        return False


def fresh(
    clone: Path,
    place: Path,
    task: Task,
    trusted: str,
    head: str,
    gates: Sequence[str],
    seconds: int,
    logs: Path,
) -> bool | None:
    """Judge ``head`` as :func:`judge` does, in a new detached checkout of it at ``place``.

    Whatever was at ``place`` is removed first, and the checkout is removed after.

    Raises:
        WorldError: the checkout cannot be made (git failed or did not answer in time),
            or the records cannot be read.

    """
    _remove(clone, place)
    try:
        place.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise WorldError(f"the judging folder cannot be made: {error.strerror or error}") from error
    try:
        plain_git(clone, "worktree", "add", "-q", "--detach", str(place), head)
    except (OSError, subprocess.CalledProcessError) as error:  # a GitTimeout is an OSError
        raise WorldError(f"{head[:12]} cannot be checked out to judge: {failure(error)}") from error
    try:
        return judge(place, task, trusted, head, gates, seconds, logs)
    finally:
        _remove(clone, place)


def _remove(clone: Path, place: Path) -> None:
    """Remove the checkout at ``place``, and git's note of it, if there is one.

    The checkout is the loop's own: a lock on it (``initializing``, left by a stopped
    ``git worktree add``) is lifted, since ``prune`` keeps a locked entry and every later
    add would refuse it. So a half-made checkout is never judged and never strands a judge.
    A git that does not answer raises its :class:`~devloop.git.GitTimeout`, which the loop
    names as it is.
    """
    if place.exists():
        shutil.rmtree(place)
    try:
        fields = listed(plain_git(clone, "worktree", "list", "--porcelain", "-z"), place)
        if fields is not None and locked(fields) is not None:
            plain_git(clone, "worktree", "unlock", str(place))
        plain_git(clone, "worktree", "prune")
    except subprocess.CalledProcessError as error:
        raise WorldError(f"the judging checkout cannot be cleared: {failure(error)}") from error


def listed(listing: str, path: Path) -> list[str] | None:
    """Return the fields of the worktree at ``path`` in ``listing``, or None if not there.

    ``listing`` is what ``git worktree list --porcelain -z`` printed.
    """
    where = path.resolve()
    for entry in listing.split("\0\0"):
        fields = entry.strip("\0").split("\0")
        if fields[0].startswith("worktree ") and Path(fields[0][9:]).resolve() == where:
            return fields
    return None


def locked(fields: list[str]) -> str | None:
    """Return a listed worktree's ``locked`` field (``locked <reason>``), or None."""
    return next((f for f in fields if f == "locked" or f.startswith("locked ")), None)
