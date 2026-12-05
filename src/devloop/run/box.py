"""Boxes: where an agent session, a judgment or a gate runs, and the states each goes through.

A box is one run of untrusted work (decision 0023; design in ``docs/isolation.md``). The
loop gives it a bundle of the head to work on and data files, runs one command in it,
takes its work back as a bundle under a byte cap, then reaps and destroys it:

    absent -> recorded -> prepared -> running -> ended -> exported -> reaped -> destroyed
    any state but destroyed -> failed -> destroyed

:class:`Box` is what a backend does; :class:`Boxes` is the loop's side, which records
every move in the run ledger and refuses any other. ``recorded`` is on disk before the
backend first sees a box, and every other move is recorded after the backend made it,
so a loop killed at any point leaves the box named, and the next start's sweep
destroys it. A backend error makes a box ``failed``: its work is not judged.

:class:`Plain` is today's behaviour and is not isolated: the work runs as the owner.
"""

from __future__ import annotations

import hashlib
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Protocol, TypeVar

from devloop.run.api import Ended
from devloop.run.ledger import BOX_ID, BOX_KINDS, BoxSeen, Ledger

T = TypeVar("T")
_LINE = ("recorded", "prepared", "running", "ended", "exported", "reaped", "destroyed")
#: Every move a box may make. ``destroyed -> recorded`` uses the same slot again, for
#: example a judgment retried after a crash.
MOVES: frozenset[tuple[str, str]] = frozenset(
    {("absent", "recorded"), ("destroyed", "recorded"), ("failed", "destroyed")}
    | set(zip(_LINE, _LINE[1:], strict=False))
    | {(state, "failed") for state in _LINE[:-1]}
)
#: A data file's name: one plain name, never a path.
_FILE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
#: The most passes Plain makes to unlock and remove a box; it stops sooner when a pass
#: reaches exactly the paths the one before did. Only a tree that churns forever nears it.
_PASSES = 1000
#: How long one git command in a box may take.
_GIT_SECONDS = 600.0
#: The most bytes of tree status a box may hand back.
MAX_STATUS = 1 << 20


class BoxError(Exception):
    """A backend could not do what it was asked for a box."""


class BoxFailed(Exception):
    """A box failed: its work is not judged, and the run stops (exit 3)."""


@dataclass(frozen=True)
class Ran:
    """How the command in a box ended, and its exit status when it exited."""

    how: Ended
    code: int | None


@dataclass(frozen=True)
class Exported:
    """What a box hands back: its new commits as a bundle (None: none), and its tree status."""

    bundle: bytes | None
    status: str


class Box(Protocol):
    """A box backend: the launcher's verbs. Each raises :class:`BoxError` when it cannot."""

    name: str
    #: Whether the work runs apart from the owner; a backend that is not says so on start.
    isolated: bool

    def prepare(self, box: str, bundle: bytes, given: str, files: Mapping[str, bytes]) -> None:
        """Make ``box``: a clone of ``bundle`` at ``given``, with ``files`` beside it."""

    def run(self, box: str, argv: Sequence[str], seconds: float) -> Ran:
        """Run ``argv`` in the box, stopping it after ``seconds``."""

    def export(self, box: str, cap: int) -> Exported:
        """Return the box's commits since ``given`` and its tree status, refusing over ``cap``."""

    def reap(self, box: str) -> None:
        """Stop every process the box started; raise BoxError if any is left."""

    def destroy(self, box: str) -> None:
        """Remove the box; a box already gone is no error."""

    def present(self) -> list[str]:
        """Return the id of every box the backend holds."""


def box_id(clone: str, task: str | None, n: int, kind: str) -> str:
    """Return the id of the box for ``kind`` of session ``n`` of ``task`` in ``clone``."""
    if kind not in BOX_KINDS:
        raise ValueError(f"unknown box kind {kind!r}")
    key = "\0".join((clone, task or "", str(n), kind)).encode()
    return f"{kind}-{hashlib.sha256(key).hexdigest()[:40]}"


class Boxes:
    """The loop's boxes: every move checked against :data:`MOVES` and recorded in the ledger."""

    def __init__(
        self, ledger: Ledger, backend: Box, clone: str, warn: Callable[[str], None]
    ) -> None:
        """Run boxes of ``clone`` on ``backend``, recording them in ``ledger``."""
        self.ledger, self.backend, self.clone, self.warn = ledger, backend, clone, warn

    def _seen(self, box: str) -> BoxSeen:
        """Return what the ledger says of ``box``; it must name it."""
        seen = self.ledger.boxes().get(box)
        if seen is None:
            raise BoxFailed(f"box {box} is not in the run ledger")
        return seen

    def _record(self, seen: BoxSeen, box: str, state: str, **fields: object) -> None:
        """Record that ``box`` is now in ``state``, if the move is a legal one."""
        if (seen.state, state) not in MOVES:
            raise BoxFailed(f"box {box} cannot go from {seen.state} to {state}")
        self.ledger.append(
            "box", seen.task, n=seen.n, box=box, kind=seen.kind, state=state, **fields
        )

    def _step(self, box: str, state: str, act: Callable[[], T]) -> T:
        """Have the backend ``act`` on ``box``, then record ``state``; a failure fails the box."""
        seen = self._seen(box)
        if (seen.state, state) not in MOVES:
            raise BoxFailed(f"box {box} cannot go from {seen.state} to {state}")
        try:
            result = act()
        except BoxError as error:
            self._fail(box, seen, str(error))
        self._record(seen, box, state)
        return result

    def _fail(self, box: str, seen: BoxSeen, why: str) -> NoReturn:
        """Mark ``box`` failed, reap and destroy it, and stop: its work is not judged.

        A box that cannot be reaped or destroyed stays ``failed``, for the next sweep.
        """
        self._record(seen, box, "failed")
        try:
            self.backend.reap(box)
            self.backend.destroy(box)
        except BoxError as error:
            raise BoxFailed(f"box {box} failed ({why}) and cannot be removed: {error}") from error
        self._record(self._seen(box), box, "destroyed")
        raise BoxFailed(f"box {box} failed: {why}")

    def start(self) -> None:
        """Begin a run: say if boxes are not isolated, then sweep what a last run left."""
        if not self.backend.isolated:
            self.warn(
                f"Sessions are not isolated: the {self.backend.name} box runs them as you, "
                "and they can change anything you can."
            )
        self.sweep()

    def sweep(self) -> None:
        """Reap and destroy every box not destroyed, named in the ledger or not.

        A box the ledger names becomes ``failed`` first: its work is not judged. One it
        does not name is destroyed and named in a warning. A box that cannot be reaped
        or destroyed stops the run.
        """
        named = self.ledger.boxes()
        try:
            held = set(self.backend.present())
        except BoxError as error:
            raise BoxFailed(f"the boxes left by a run cannot be listed: {error}") from error
        for box in sorted(held | {b for b, s in named.items() if s.state != "destroyed"}):
            seen = named.get(box)
            if seen is None:
                self.warn(f"Box {box} was not named by the run ledger; it is destroyed.")
            elif seen.state == "destroyed":
                self.warn(
                    f"Box {box} was destroyed in the run ledger but is still held; "
                    "it is destroyed again."
                )
            elif seen.state != "failed":
                self._record(seen, box, "failed")
            try:
                self.backend.reap(box)
                self.backend.destroy(box)
            except BoxError as error:
                raise BoxFailed(f"box {box} left by a run cannot be removed: {error}") from error
            if seen is not None and seen.state != "destroyed":
                self._record(self._seen(box), box, "destroyed")

    def open(self, task: str | None, n: int, kind: str) -> str:
        """Record a new box for ``kind`` of session ``n`` of ``task``; return its id."""
        box = box_id(self.clone, task, n, kind)
        was = self.ledger.boxes().get(box)
        self._record(was or BoxSeen(task, n, kind, "absent"), box, "recorded")
        return box

    def prepare(self, box: str, bundle: bytes, given: str, files: Mapping[str, bytes]) -> None:
        """Make the box, with a clone of ``bundle`` at ``given`` and the data ``files``."""
        self._step(box, "prepared", lambda: self.backend.prepare(box, bundle, given, files))

    def run(self, box: str, argv: Sequence[str], seconds: float) -> Ran:
        """Run ``argv`` in the box for at most ``seconds``; return how it ended.

        ``running`` is recorded before the command starts, so a crash while it runs
        leaves the box for the next sweep.
        """
        self._record(self._seen(box), box, "running")
        seen = self._seen(box)
        try:
            ran = self.backend.run(box, argv, seconds)
        except BoxError as error:
            self._fail(box, seen, str(error))
        self._record(seen, box, "ended", how=ran.how)
        return ran

    def finish(self, box: str, cap: int) -> Exported:
        """Take the box's work back, under ``cap`` bytes, and reap it; return the work.

        The work is returned only once the box is reaped, so nothing it started still runs
        when the loop looks at it.
        """
        out = self._step(box, "exported", lambda: _capped(self.backend.export(box, cap), cap))
        self._step(box, "reaped", lambda: self.backend.reap(box))
        return out

    def destroy(self, box: str) -> None:
        """Remove a reaped box."""
        self._step(box, "destroyed", lambda: self.backend.destroy(box))


def _capped(out: Exported, cap: int) -> Exported:
    """Return ``out`` if within ``cap`` and :data:`MAX_STATUS` bytes; raise BoxError if not."""
    if len(out.bundle or b"") > cap:
        raise BoxError(f"the box handed back a bundle over the cap ({cap} bytes)")
    if len(out.status.encode()) > MAX_STATUS:
        raise BoxError(f"the box handed back a tree status over the cap ({MAX_STATUS} bytes)")
    return out


def _env(folder: Path) -> dict[str, str]:
    """Return the environment a box gets: a path, a language, and its own home and temp."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "LANG": "C.UTF-8"}
    env.update(HOME=str(folder / "home"), TMPDIR=str(folder / "tmp"))
    return env


def _git(
    folder: Path, cwd: Path, *args: str, off: Sequence[tuple[str, str]] = (), pin: bool = False
) -> bytes:
    """Run git in ``cwd`` of box ``folder``, with the box's environment; return its output.

    No system or global settings, no hooks, no fsmonitor, and the settings in ``off``.
    They go through ``GIT_CONFIG_KEY_<n>``, which carries any key whole; ``-c`` would
    split a key holding ``=``. With ``pin``, git uses ``cwd`` and its ``.git`` whatever
    the clone's settings say (``core.worktree`` is read before any override).
    """
    env = {**_env(folder), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    if pin:
        env.update(GIT_DIR=str(cwd / ".git"), GIT_WORK_TREE=str(cwd))
    settings = [("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"), *off]
    env["GIT_CONFIG_COUNT"] = str(len(settings))
    for number, (key, value) in enumerate(settings):
        env[f"GIT_CONFIG_KEY_{number}"], env[f"GIT_CONFIG_VALUE_{number}"] = key, value
    command = ["git", "-C", str(cwd), "--no-replace-objects", *args]
    try:
        return _run_git(command, env, args[0])
    except OSError as error:  # the temporary file, the read or the wait: a disk or pipe error
        raise BoxError(f"git {args[0]} cannot run in the box: {error}") from error


def _run_git(command: list[str], env: dict[str, str], verb: str) -> bytes:
    """Run git's ``command``, its output under the cap and its time under the limit.

    The read itself keeps the limit, so a process that left git's group (``setsid``)
    and holds its output cannot outlast it. Once its output ends, git has until the limit
    to exit; then its group is killed in this thread, for anything it left there, and it
    is reaped. On a timeout, the cap or an error the kill comes before the reap. After a
    clean exit it comes after. A group id is not reused while any member lives, so it
    reaches what git left; if git left nothing, the system could in principle have given
    the id to a new group by then, the limit Plain's export and reap already have.
    """
    with tempfile.TemporaryFile() as said:
        try:
            child = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=said,
                env=env,
                start_new_session=True,  # its group is killed whole
            )
        except OSError as error:  # git itself cannot be started
            raise BoxError(f"git cannot run for the box: {error}") from error
        deadline = time.monotonic() + _GIT_SECONDS
        try:
            out = _bounded(child, verb, deadline)
            try:  # its output is closed: let it finish, not kill it mid-exit
                child.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as error:
                raise BoxError(f"git {verb} took more than {_GIT_SECONDS} s in the box") from error
        finally:
            _stop(child)  # git, and anything it left in its group
            child.wait()
            if child.stdout is not None:
                child.stdout.close()
        if child.returncode:
            said.seek(0)
            text = said.read(500).decode(errors="replace").strip()
            raise BoxError(f"git {verb} failed in the box: {text}")
    return out


def _bounded(child: subprocess.Popen[bytes], verb: str, deadline: float) -> bytes:
    """Read ``child``'s output to its end, under :data:`MAX_STATUS` bytes and by ``deadline``."""
    if child.stdout is None:  # not so: Popen was given stdout=PIPE
        raise BoxError("git's output cannot be read")
    chunks: list[bytes] = []
    total = 0
    with selectors.DefaultSelector() as ready:  # not select(): any descriptor number works
        ready.register(child.stdout, selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not ready.select(left):
                raise BoxError(f"git {verb} took more than {_GIT_SECONDS} s in the box")
            chunk = os.read(child.stdout.fileno(), 1 << 16)
            if not chunk:
                return b"".join(chunks)
            total += len(chunk)
            if total > MAX_STATUS:
                raise BoxError(f"git {verb} wrote more than {MAX_STATUS} bytes in the box")
            chunks.append(chunk)


def _stop(child: subprocess.Popen[bytes]) -> None:
    """Kill ``child``'s process group; it is not reaped yet, so its pid is still its own."""
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # the group is empty already (macOS says EPERM for a group of zombies)


def _unfiltered(folder: Path, work: Path) -> list[tuple[str, str]]:
    """Return settings that turn off the filter drivers the box's clone names now."""
    named = _git(folder, work, "config", "--name-only", "--list", "-z", pin=True).split(b"\0")
    keys = [key.decode(errors="surrogateescape") for key in named]
    drivers = sorted({key.rpartition(".")[0] for key in keys if key.startswith("filter.")})
    off = [(f"{d}.{key}", "") for d in drivers for key in ("clean", "smudge", "process")]
    return off + [(f"{d}.required", "false") for d in drivers]


def _unlock(folder: Path) -> frozenset[Path]:
    """Clear the flags and give the owner every right, on ``folder`` and all under it.

    Return the paths it reached: a folder it may not list hides what is under it. A path
    that goes while it walks (a process may still be changing the box) is passed over.
    """
    reached: set[Path] = set()
    _open(folder, reached)  # before the walk, which cannot list a folder it may not read
    for top, folders, names in os.walk(folder):  # a folder is opened after its mode
        for path in [Path(top), *(Path(top) / n for n in folders + names)]:
            _open(path, reached)
    return frozenset(reached)


def _open(path: Path, reached: set[Path]) -> None:
    """Clear ``path``'s flags and give the owner every right on it, unless it is a link."""
    try:
        if not path.is_symlink():
            if hasattr(os, "chflags"):
                os.chflags(path, 0)
            path.chmod(stat.S_IRWXU)
    except FileNotFoundError:
        return  # gone already, as rmtree takes a path that goes
    reached.add(path)


class Plain:
    """Today's behaviour: a box is a folder under the clone's common dir, run as the owner.

    It is not isolated. The work can change anything the owner can, and reap kills only
    the process group the box started, so a process that left it (``setsid``), or one
    left by a loop killed with SIGKILL, lives on. Every start says so (:meth:`Boxes.start`).

    Export kills the box's process group first, then runs git as the owner with the
    box's environment, no submodules, and, as a best effort, the hooks, fsmonitor and
    the filter drivers the box's settings name turned off. It is not a boundary: a
    process that left the group (``setsid``) can change the settings during the read,
    and a session may find another route to run a command as the owner. The user
    backend (isolation-6 and 7, not built yet) is planned to close them, by running the box,
    and git in it, as another user.

    Export and reap kill the group by the pid the command started with, which the
    system could in principle have given to another group by then.
    """

    name = "plain"
    isolated = False

    def __init__(self, root: Path) -> None:
        """Keep boxes under ``root``: ``<git common dir>/devloop/run/boxes``.

        The root is made absolute here: git runs with ``-C`` in the box, and a relative
        ``GIT_DIR``, bundle path or ``HOME`` would be read from there.
        """
        self.root = Path(os.path.abspath(root))
        self._groups: dict[str, int] = {}

    def folder(self, box: str) -> Path:
        """Return the box's folder; a name that is not a box id is refused."""
        if not BOX_ID.fullmatch(box):
            raise BoxError(f"{box!r} is not a box id")
        return self.root / box

    def prepare(self, box: str, bundle: bytes, given: str, files: Mapping[str, bytes]) -> None:
        """Make the box: the clone in ``work``, the data files in ``data``, its own home."""
        folder = self.folder(box)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            folder.mkdir(mode=0o700)
            for part in ("data", "home", "tmp"):
                (folder / part).mkdir()
            (folder / "given.bundle").write_bytes(bundle)
            (folder / "given").write_text(given)
            for name, data in files.items():
                if not _FILE.fullmatch(name):
                    raise BoxError(f"{name!r} is not a plain file name")
                (folder / "data" / name).write_bytes(data)
        except OSError as error:
            raise BoxError(f"box {box} cannot be made: {error}") from error
        _git(folder, folder, "clone", "-q", "--no-hardlinks", "given.bundle", "work")
        _git(folder, folder / "work", "checkout", "-q", "--detach", given)
        _git(folder, folder / "work", "remote", "remove", "origin")

    def run(self, box: str, argv: Sequence[str], seconds: float) -> Ran:
        """Run ``argv`` in the box's clone, in a group of its own, with the box's home."""
        folder = self.folder(box)
        env = _env(folder)
        try:
            with open(folder / "log", "ab") as log:
                child = subprocess.Popen(
                    argv,
                    cwd=folder / "work",
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as error:
            raise BoxError(f"the command cannot start in box {box}: {error}") from error
        self._groups[box] = child.pid
        try:
            code = child.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            try:
                self._kill(box)
            except BoxError:
                if child.poll() is None:  # still running, and it cannot be stopped
                    raise
            child.wait()  # an EPERM above was a group of one zombie: it has exited
            self._groups.pop(box, None)  # its pid is free now; nothing may kill by it later
            return Ran("timed_out", None)
        return Ran("signalled", None) if code < 0 else Ran("exited", code)

    def export(self, box: str, cap: int) -> Exported:
        """Return the commits since the given head as a bundle, and the tree status."""
        folder = self.folder(box)
        work, out = folder / "work", folder / "out.bundle"
        self._kill(box)  # nothing left in the box's group changes it while git reads it
        try:
            given = (folder / "given").read_text()
            for path in (work, work / ".git"):
                if path.is_symlink() or not path.is_dir():
                    raise BoxError(f"box {box}'s {path.name} is not a folder of its own")
            off = [*_unfiltered(folder, work), ("submodule.recurse", "false")]
            off.append(("diff.ignoreSubmodules", "all"))
            raw = _git(
                folder,
                work,
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignore-submodules=all",
                off=off,
                pin=True,
            )
            status = raw.decode(errors="replace")
            if _git(folder, work, "rev-parse", "HEAD", off=off, pin=True).decode().strip() == given:
                return Exported(None, status)
            _git(
                folder,
                work,
                "bundle",
                "create",
                "-q",
                str(out),
                "HEAD",
                f"^{given}",
                off=off,
                pin=True,
            )
            if out.stat().st_size > cap:
                raise BoxError(f"box {box} handed back more than the cap ({cap} bytes)")
            return Exported(out.read_bytes(), status)
        except OSError as error:
            raise BoxError(f"box {box}'s work cannot be read: {error}") from error

    def _kill(self, box: str) -> None:
        """Kill the process group the box's command started, if it is still there."""
        group = self._groups.get(box)
        if group is not None:
            try:
                os.killpg(group, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as error:
                raise BoxError(f"box {box}'s processes cannot be stopped: {error}") from error

    def reap(self, box: str) -> None:
        """Kill the box's process group; Plain cannot see a process that left it."""
        self._kill(box)
        self._groups.pop(box, None)

    def destroy(self, box: str) -> None:
        """Remove the box's folder, clearing the flags and modes a session may have set."""
        folder = self.folder(box)
        try:
            if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
                folder.unlink()  # a link or a file the session left in the box's place
                return
            if not folder.exists():
                return
            before: frozenset[Path] = frozenset()
            for _ in range(_PASSES):  # each pass reaches what the one before unlocked
                reached = _unlock(folder)
                if sys.platform == "darwin":  # strip the ACLs (a "deny delete" among them)
                    command = ["/bin/chmod", "-R", "-N", str(folder)]
                    subprocess.run(command, check=False, capture_output=True, timeout=600)
                try:
                    shutil.rmtree(folder)
                    return
                except OSError as error:
                    left = error
                if reached == before:  # this pass changed nothing: the next would not either
                    break
                before = reached
            raise left
        except (OSError, subprocess.TimeoutExpired) as error:
            raise BoxError(f"box {box} cannot be removed: {error}") from error

    def present(self) -> list[str]:
        """Return every box under the root; anything else there is refused."""
        try:
            names = sorted(p.name for p in self.root.iterdir()) if self.root.exists() else []
        except OSError as error:
            raise BoxError(f"{self.root} cannot be read: {error}") from error
        strays = [n for n in names if not BOX_ID.fullmatch(n)]
        if strays:
            raise BoxError(f"{self.root} holds what is not a box: {', '.join(strays)}")
        return names
