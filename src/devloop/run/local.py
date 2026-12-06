"""The loop's clone: the trusted base, the tasks' branches and worktrees, records and notes.

Everything here is git on the owner's machine, and ``git push`` of a judged commit. The
rules (``devloop.toml`` and the role cards) and the tasks are read at the trusted commit,
never from a work tree an agent can write. Each task works in its own worktree,
``<git common dir>/devloop/run/worktrees/<id>``, on the branch ``run/<id>``.

A session runs as the owner, so it can change the git settings the loop's own commands
read. The loop's git commands therefore run with hooks, ``core.fsmonitor`` and the
attributes file off, with no system or global settings file, and with the owner's
system and global settings as they were when the run started, held in this process's
memory and passed in the environment (:meth:`Clone.snapshot`), never in a file a
session could write. The fetch refuses an ``origin`` that a setting rewrites, and
:meth:`Clone.fingerprint` covers the settings files the owner's git reads, the hooks,
the attributes files, grafts and alternates, so a change to them during a session stops
the run. A change made between runs is not seen: that needs sessions isolated from the
owner (decision 0017).

Every git process the loop starts here is bounded (:func:`_bounded`): ``fetch`` and
``push`` by ``devloop.git.NETWORK_TIMEOUT``, the rest by ``LOCAL_TIMEOUT``. A git that
does not answer raises :class:`~devloop.git.GitTimeout`, never a WorldError, so nothing
here reads it as an answer (a conflict, "no merge in progress"); the loop stops not
judged. A worktree or a merge a stopped git left unfinished is never used: that task
waits for the owner (:class:`~devloop.run.api.Unfinished`), with what to do.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path

from devloop import council, notes
from devloop import git as gitmod
from devloop.council import CouncilError, Rules
from devloop.git import GitTimeout
from devloop.run.api import Changes, Stop, Unfinished, UnknownCommit, WorldError
from devloop.run.judge import listed, locked, safe_python, stoppable
from devloop.task_file import Task, TaskFileError
from devloop.task_records import Record, TaskFile
from devloop.task_store import (
    StoreError,
    common_dir,
    in_history,
    known,
    load,
    read_records,
    update_record,
)
from devloop.task_verify import verify

DESIGNS = ".devloop/designs"
REVIEWERS = re.compile(r"^Reviewers:(.*)$", re.MULTILINE)
#: What each kind of stop asks of the owner, in the stop's note.
NEXT = {
    "done": "Nothing: every task is merged.",
    "budget": "Read the task's notes and logs; raise [run] in devloop.toml, or change the task.",
    "owner": "Your decision: act as the reason says, then run `devloop run` again.",
    "not_judged": "Fix what the reason names, then run `devloop run` again.",
}


#: Settings the loop's own git never takes from the owner's: they run programs or read
#: files a session can write.
_OFF = frozenset({"core.hookspath", "core.fsmonitor", "core.attributesfile"})
#: Keys git reads every value of, from every scope in order (system, global, the clone's
#: own), rather than the last one. As git does, the loop keeps all of them; any other
#: key the clone sets is the clone's alone. The first four come first: see below.
_MULTI = (
    "credential.helper",
    "credential.*.helper",
    "http.extraheader",
    "http.*.extraheader",
    "remote.*.fetch",
    "remote.*.push",
    "url.*.insteadof",
    "url.*.pushinsteadof",
)
#: Of those, the keys where an empty value clears the values before it: the loop can
#: then give git the exact order (a clear, the saved values, the clone's own again).
_CLEARED_BY_EMPTY = _MULTI[:4]


#: The loop's git commands that talk to origin, or can (a smudge filter such as git-lfs
#: downloads during a checkout or a merge): they get the network bound.
_NETWORK = frozenset({"fetch", "push", "worktree", "merge", "checkout"})


def _bounded(
    argv: list[str], env: Mapping[str, str], *, network: bool = False, cwd: Path | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run git's ``argv`` (git's exit not checked) within its bound; return what it gave.

    The bound is ``devloop.git.NETWORK_TIMEOUT`` when ``network`` (a command that talks to
    origin), else ``LOCAL_TIMEOUT``, read when git is called: it stops a git that hangs
    (a held lock, a prompt, a stalled network), not a slow one.

    Raises:
        GitTimeout: git did not answer within its bound; never an empty answer.

    """
    seconds = gitmod.NETWORK_TIMEOUT if network else gitmod.LOCAL_TIMEOUT
    try:
        return subprocess.run(
            argv, capture_output=True, check=False, env=env, cwd=cwd, timeout=seconds
        )
    except subprocess.TimeoutExpired:
        raise GitTimeout(argv[1:], seconds) from None


def _plain_env() -> dict[str, str]:
    """Return this process's environment without ``GIT_*``: git sees this clone only."""
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def branch(task_id: str) -> str:
    """Return the task's branch name."""
    return f"run/{task_id}"


@dataclass
class Clone:
    """The clone ``root`` is in, working towards the branch ``base`` on ``origin``."""

    root: Path
    base: str
    _rules: dict[str, Rules] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Find the clone's common folder, where the loop keeps its files."""
        try:
            self.home = common_dir(self.root) / "devloop" / "run"
        except subprocess.CalledProcessError as error:
            raise WorldError(f"{self.root} is not in a git clone: {error.stderr}") from error
        #: The owner's system and global settings as the run started, in memory only.
        self.settings: list[tuple[str, str]] = []
        #: The fingerprint when the run started (:meth:`snapshot`), to note stops by.
        self.at_start: str | None = None

    def snapshot(self) -> None:
        """Keep the owner's system and global git settings, as they are now, for the run.

        The loop's own git never reads the hooks, ``core.fsmonitor`` or the attributes
        file from them: those are left out, and set off on every command.

        Raises:
            GitTimeout: git did not answer; nothing is kept.

        """
        lines = []
        for scope in ("--system", "--global"):
            done = _bounded(
                ["git", "config", scope, "--includes", "--list", "-z"],
                {**_plain_env(), "LC_ALL": "C"},  # its messages in English, to match
                cwd=self.root,  # where an includeIf "gitdir:" is judged
            )
            missing = b"No such file" in done.stderr  # no settings file of this scope
            if done.returncode not in (0, 1) and not missing:
                said = done.stderr.decode(errors="replace").strip()
                raise WorldError(f"git {scope[2:]} settings cannot be read: {said}")
            lines += [item for item in done.stdout.split(b"\0") if item]
        self.settings = []
        for item in lines:
            key, valued, value = item.decode(errors="surrogateescape").partition("\n")
            if not valued:  # "[commit] gpgSign" with no "=": git reads it as true
                value = "true"
            folded = key.casefold()
            # An include's values are already listed (--includes); the include itself
            # would be read again, live, by every command, or fail when relative.
            if folded not in _OFF and not folded.startswith(("include.", "includeif.")):
                self.settings.append((key, value))
        self.at_start = self.fingerprint()

    def _local(self, cwd: Path) -> list[tuple[str, str]]:
        """Return the settings the clone's own files set for ``cwd`` (its own and worktree's).

        Git ranks them above system and global settings, so :meth:`_passed` drops a saved
        system or global value for one of their keys, unless git combines that key's values.
        """
        env = {**_plain_env(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        done = _bounded(
            ["git", "-C", str(cwd), "--no-replace-objects", "config", "--includes", "--list", "-z"],
            env,
        )
        if done.returncode not in (0, 1):  # 1: no settings at all
            said = done.stderr.decode(errors="replace").strip()[:500]
            raise WorldError(f"the clone's own git settings cannot be read: {said}")
        items = done.stdout.decode(errors="surrogateescape").split("\0")
        pairs = [item.partition("\n") for item in items if item]
        return [(key, value if valued else "true") for key, valued, value in pairs]

    def _passed(self, cwd: Path) -> list[tuple[str, str]]:
        """Return the saved settings to pass to git in ``cwd``, so it ranks them as its own.

        The environment ranks above the clone's own files, so a single-valued key the
        clone sets is not passed: the clone's value wins, as in git, however often the
        saved settings list it. A key git combines (:data:`_MULTI`) keeps every saved
        value. Where an empty value clears the list (:data:`_CLEARED_BY_EMPTY`), the
        clear, the saved values and the clone's own values again give git's exact order
        (saved first); for the other such keys the clone's values come first, then the
        saved ones.
        """
        if not self.settings:
            return []
        local = self._local(cwd)
        mine = {key for key, _ in local}
        passed: list[tuple[str, str]] = []
        done: set[str] = set()
        for key, value in self.settings:
            if key not in mine:
                passed.append((key, value))
            elif key in done:
                continue
            elif any(fnmatchcase(key, glob) for glob in _MULTI):
                done.add(key)
                saved = [(key, v) for k, v in self.settings if k == key]
                if any(fnmatchcase(key, glob) for glob in _CLEARED_BY_EMPTY):
                    passed += [(key, ""), *saved, *((k, v) for k, v in local if k == key)]
                else:
                    passed += saved
        return passed

    def _call(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
        """Run git in ``cwd`` with the run's settings and no hooks; return what it gave.

        The saved system and global settings are passed in the environment, ranked
        against the clone's own as git ranks them (:meth:`_passed`).

        Raises:
            GitTimeout: git did not answer within its bound (:func:`_bounded`).

        """
        env = {**_plain_env(), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        passed = self._passed(cwd)
        env["GIT_CONFIG_COUNT"] = str(len(passed))
        for number, (key, value) in enumerate(passed):
            env[f"GIT_CONFIG_KEY_{number}"], env[f"GIT_CONFIG_VALUE_{number}"] = key, value
        hardened = [
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.attributesFile=/dev/null",
        ]
        return _bounded(
            ["git", "-C", str(cwd), "--no-replace-objects", *hardened, *args],
            env,
            network=args[0] in _NETWORK,
        )

    def _run(self, cwd: Path, *args: str) -> str:
        """Run git in ``cwd`` as :meth:`_call` does; return its output.

        Raises:
            WorldError: git exited non-zero, with its words.
            GitTimeout: git did not answer within its bound.

        """
        done = self._call(cwd, *args)
        if done.returncode:
            said = done.stderr.decode(errors="replace").strip()[:500]
            raise WorldError(f"git {args[0]} failed: {said}")
        return done.stdout.decode(errors="surrogateescape")

    def git(self, cwd: Path, *args: str) -> str:
        """Run git in ``cwd`` as :meth:`_run` does; a failure is a WorldError.

        A git that does not answer raises GitTimeout.
        """
        return self._run(cwd, *args)

    def worktree(self, task_id: str) -> Path:
        """Return where the task's worktree is kept."""
        return self.home / "worktrees" / task_id

    def trusted(self) -> str:
        """Fetch the base from ``origin`` and return its commit.

        A setting that rewrites ``origin``'s address (``url.<x>.insteadOf``) is refused:
        the loop fetches only from the address the clone's own ``remote.origin.url`` names.
        """
        named = self.git(self.root, "config", "--local", "--get", "remote.origin.url").strip()
        used = self.git(self.root, "ls-remote", "--get-url", "origin").strip()
        if used != named:
            raise WorldError(f"origin's address {named!r} is rewritten to {used!r} by a setting")
        ref = f"refs/remotes/origin/{self.base}"
        self.git(self.root, "fetch", "-q", "origin", f"+refs/heads/{self.base}:{ref}")
        return self.git(self.root, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()

    def rules(self, trusted: str) -> Rules:
        """Return ``devloop.toml`` and the role cards at ``trusted``."""
        if trusted not in self._rules:
            try:
                self._rules[trusted] = council.rules_at(self.root, trusted, exact=True)
            except CouncilError as error:
                raise WorldError(str(error)) from error
        return self._rules[trusted]

    def tasks(self, trusted: str) -> TaskFile:
        """Return the tasks defined at ``trusted``, with their records."""
        try:
            return load(self.root, trusted)
        except (StoreError, TaskFileError, subprocess.CalledProcessError) as error:
            raise WorldError(f"the tasks at {trusted[:12]} cannot be read: {error}") from error

    def _checkout(self, path: Path, *args: str) -> None:
        """Make the worktree at ``path`` (``git worktree add`` with ``args``) if it is not there.

        A folder already there must be a finished worktree (:meth:`_finished`).
        """
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            self.git(self.root, "worktree", "add", "-q", *args)
            return
        self._finished(path)

    def _finished(self, path: Path) -> None:
        """Raise Unfinished unless the worktree at ``path`` is one git lists and has not locked.

        ``git worktree add`` locks it ("initializing") until it is done, so a stopped add
        leaves it locked, half checked out; the owner can lock it too. Either case is
        :class:`~devloop.run.api.Unfinished`, naming the commands that clear it; never a
        session there.
        """
        name, quoted = path.name, shlex.quote(str(path))
        release = f"then `devloop run --release {name}`"
        fields = self._listed(path)
        if fields is not None:
            lock = locked(fields)
            if lock is None:
                return
            raise Unfinished(
                f"the worktree of {branch(name)} is locked ({lock[7:] or 'no reason'}): "
                "if `git worktree add` stopped (reason initializing), remove it with "
                f"`git worktree remove -f -f {quoted}`; if you locked it, "
                f"`git worktree unlock {quoted}`; {release}"
            )
        raise Unfinished(
            f"the worktree of {branch(name)} is not finished: git does not list {path} as a "
            f"worktree; delete {path}, run `git worktree prune`, {release}"
        )

    def _listed(self, path: Path) -> list[str] | None:
        """Return git's porcelain fields for the worktree at ``path``, or None if not listed."""
        return listed(self.git(self.root, "worktree", "list", "--porcelain", "-z"), path)

    def verify_merged(self, trusted: str, ids: list[str]) -> None:
        """Run the merged tasks' acceptance commands at ``trusted``, in a fresh checkout.

        The checkout is the loop's own, made again each time: a lock a stopped
        ``git worktree add`` left on it is lifted, since ``prune`` keeps a locked entry
        and every later add would refuse it.
        """
        path = self.home / "base"
        if path.exists():
            shutil.rmtree(path)
        fields = self._listed(path)
        if fields is not None and locked(fields) is not None:
            self.git(self.root, "worktree", "unlock", str(path))
        self.git(self.root, "worktree", "prune")
        self._checkout(path, "--detach", str(path), trusted)
        try:
            with safe_python():  # a stop interrupts the run (Interrupted), as in judging
                report = stoppable(lambda: verify(path, rev=trusted, ids=ids))
        except StoreError as error:
            raise WorldError(f"the merged tasks cannot be checked: {error}") from error
        unjudged = [f"{o.id} ({o.cause})" for o in report.outcomes if o.verdict == "not judged"]
        if unjudged:  # its old record would stand for a check that did not happen
            raise WorldError(f"merged work not judged at {trusted[:12]}: {'; '.join(unjudged)}")

    def design(self, task: Task, trusted: str) -> str | None:
        """Return why the task has no design naming its reviewers at ``trusted``, or None.

        The design is ``.devloop/designs/<id>.md`` at ``trusted``. Its ``Reviewers:`` line
        must name only role cards there, and every role the council summons for the
        task's ``files`` at its tier (``devloop council plan``, read for patterns as paths).
        """
        where = f"{DESIGNS}/{task.id}.md"
        there = self.git(self.root, "ls-tree", "--name-only", trusted, "--", where).strip()
        text = self.git(self.root, "show", f"{trusted}:{where}") if there else ""
        found = REVIEWERS.search(text)  # read with no replacement objects (:meth:`_run`)
        if found is None:
            return f"{where} with a 'Reviewers:' line is not at {trusted[:12]}"
        named = {name.strip() for name in found.group(1).split(",") if name.strip()}
        cards = self.rules(trusted).cards
        unknown = sorted(named - set(cards))
        if unknown:
            return f"{where} names {', '.join(unknown)}, which no role card is"
        needed = {card.name for card in council.plan(cards, task.files, task.tier).roles}
        missing = sorted(needed - named)
        if missing:
            return f"{where} does not name {', '.join(missing)}, which the council summons"
        return None

    def prepare(self, task: Task, trusted: str) -> str:
        """Make the task's worktree on ``run/<id>`` (new from ``trusted``); return its head.

        A new worktree is part of the fingerprint: the one the run started with is moved
        on to include it, unless the settings had already changed (then it stays apart).
        So is a half-made one an add that failed or stopped left, so the run never reports
        its own folder as settings changed during the run. A merge left in progress in it
        is :class:`~devloop.run.api.Unfinished`, as in :meth:`catch_up`.
        """
        path, name = self.worktree(task.id), branch(task.id)
        unchanged = self.at_start is not None and self.fingerprint() == self.at_start
        try:
            if self.git(self.root, "branch", "--list", name).strip():
                self._checkout(path, str(path), name)
            else:
                self._checkout(path, "-b", name, str(path), trusted)
        except BaseException:
            if unchanged and path.exists():
                with suppress(GitTimeout):  # the add's own error is the one raised
                    self.at_start = self.fingerprint()
            raise
        if unchanged:
            self.at_start = self.fingerprint()
        self._no_merge_left(task.id, path)  # a session never starts on a half-done merge
        return self.head(task)

    def ready(self, task: Task) -> None:
        """Raise Unfinished when the task's worktree is locked, not listed, or mid-merge.

        A review turn reaches here without :meth:`prepare`: this checks what it checks.
        """
        path = self.worktree(task.id)
        if not path.exists():  # git may still list it, locked: unlocked, prune clears it
            # No -f: git still refuses a branch checked out elsewhere (the unlock fails,
            # harmlessly, on a worktree that is not locked).
            quoted = shlex.quote(str(path))
            add = (
                f"git worktree unlock {quoted}; git worktree prune && "
                f"git worktree add {quoted} {branch(task.id)}"
            )
            why = f"the worktree of {branch(task.id)} is missing: `{add}`"
            raise Unfinished(f"{why}, then `devloop run --release {task.id}`")
        self._finished(path)
        self._no_merge_left(task.id, path)

    def head(self, task: Task) -> str:
        """Return the head of the task's worktree."""
        return self.git(self.worktree(task.id), "rev-parse", "--verify", "HEAD").strip()

    def progressed(self, before: str, after: str) -> bool:
        """Return whether ``after`` is a new commit whose tree differs from ``before``'s."""
        trees = [self.git(self.root, "rev-parse", f"{c}^{{tree}}").strip() for c in (before, after)]
        return after != before and trees[0] != trees[1]

    def fingerprint(self) -> str:
        """Return a hash of every git setting and hook the owner's git would use here.

        The settings are what ``git config --list --includes`` shows, with each value's
        file, read with the owner's own settings from the clone and from each task's
        worktree (a worktree has its own ``config.worktree``, and ``includeIf`` can
        depend on the folder): system, global, ``XDG_CONFIG_HOME``, the clone's and the
        files they include. The default hooks folder, ``info/attributes``,
        ``info/grafts``, ``objects/info/alternates``, git's default attributes file and
        the replacement refs are hashed too; a ``core.hooksPath`` or
        ``core.attributesFile`` elsewhere is hashed as a setting, not as files.

        Raises:
            GitTimeout: git did not answer: never hashed, so two stalls never match.

        """
        common = self.home.parent.parent
        digest = hashlib.sha256()
        places = [self.root, *sorted((self.home / "worktrees").glob("*"))]
        for place in places:
            done = _bounded(
                ["git", "-C", str(place), "config", "--list", "--show-origin", "--includes", "-z"],
                _plain_env(),
            )
            digest.update(str(place).encode() + b"\0" + done.stdout + done.stderr)
        replaced = _bounded(  # replacement objects change what a commit reads as
            ["git", "-C", str(self.root), "for-each-ref", "refs/replace/"], _plain_env()
        )
        digest.update(b"replace\0" + replaced.stdout + replaced.stderr)
        xdg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        files = [
            common / "info" / "attributes",
            common / "info" / "grafts",
            common / "objects" / "info" / "alternates",
            xdg / "git" / "attributes",
            *sorted((common / "hooks").glob("*")),
        ]
        for path in files:
            digest.update(str(path).encode() + b"\0")
            digest.update(path.read_bytes() if path.is_file() else b"-")
        return digest.hexdigest()

    def changes(self, trusted: str, head: str) -> Changes:
        """Return what ``head`` changes against its merge base with ``trusted``.

        Renames are not detected, so a move names both of its paths; a submodule pointer
        is a changed entry of mode 160000 on either side.
        """
        listing = self.git(
            self.root,
            "diff",
            "--raw",
            "--no-renames",
            "--ignore-submodules=none",  # diff.ignoreSubmodules cannot hide a pointer
            "-z",
            f"{trusted}...{head}",
        )
        fields = listing.split("\0")
        paths, added, submodules = [], set(), set()
        for meta, path in zip(fields[0::2], fields[1::2], strict=False):
            if not meta.startswith(":"):
                continue
            old_mode, new_mode, _, _, status = meta[1:].split(" ")
            paths.append(path)
            if status == "A":
                added.add(path)
            if "160000" in (old_mode, new_mode):
                submodules.add(path)
        return Changes(tuple(paths), frozenset(added), frozenset(submodules))

    def contains(self, head: str, commit: str) -> bool:
        """Return whether ``commit`` is in ``head``'s history (false when git says it is not).

        A commit this clone does not have raises :class:`~devloop.run.api.UnknownCommit`;
        a git that cannot tell otherwise (a corrupt repository) WorldError, and one that
        does not answer :class:`~devloop.git.GitTimeout`: the run never catches up
        (merges) from a read that failed.
        """
        try:
            return in_history(self.root, commit, head)
        except StoreError as error:
            try:
                missing = [c for c in (head, commit) if not known(self.root, c)]
            except StoreError as unread:
                raise WorldError(f"{error}; {unread}") from error
            if missing:
                lacks = f"{', '.join(c[:12] for c in missing)} not in this clone"
                raise UnknownCommit(f"{error} ({lacks})", tuple(missing)) from error
            raise WorldError(str(error)) from error

    def catch_up(self, task: Task, trusted: str) -> str | None:
        """Merge ``trusted`` into the task's branch; None (and nothing left) on a conflict.

        A merge that fails otherwise (at the commit step: signing, say, or no identity)
        is not a conflict: it is a WorldError with git's own message, the merge undone.
        ``--ff`` makes the merge commit it needs whatever the owner's ``merge.ff`` says.

        A merge already in progress (one a stopped git or a session left) is
        :class:`~devloop.run.api.Unfinished`, never read as this merge's conflict, and is
        not aborted. A git that does not answer, in the
        merge or in any read after it, raises GitTimeout: never a conflict.
        """
        path = self.worktree(task.id)
        self._no_merge_left(task.id, path)
        try:
            self._run(path, "merge", "-q", "--ff", "--no-edit", trusted)
        except WorldError as error:
            conflicted = self.git(
                path, "diff", "--name-only", "--diff-filter=U", "--ignore-submodules=none"
            ).strip()
            if self._merging(path):
                self.git(path, "merge", "--abort")
            if conflicted:
                return None
            raise WorldError(
                f"the base could not be merged into {branch(task.id)}: {error}"
            ) from error
        return self.head(task)

    def _no_merge_left(self, task_id: str, path: Path) -> None:
        """Raise Unfinished when a merge is in progress in the task's worktree at ``path``."""
        if self._merging(path):
            raise Unfinished(
                f"a merge is in progress in {branch(task_id)}'s worktree, which this run did "
                f"not start: in {path}, commit it or run `git merge --abort`, then "
                f"`devloop run --release {task_id}`"
            )

    def _merging(self, path: Path) -> bool:
        """Return whether a merge is in progress in the worktree at ``path``.

        Only git's own "no" (``rev-parse --verify`` exit 1) is no; any other failure is a
        WorldError and a stall a GitTimeout.
        """
        done = self._call(path, "rev-parse", "-q", "--verify", "MERGE_HEAD")
        if done.returncode not in (0, 1):
            said = done.stderr.decode(errors="replace").strip()[:500]
            raise WorldError(f"git rev-parse failed: {said}")
        return done.returncode == 0

    def push(self, task: Task, head: str) -> None:
        """Push ``head`` itself to ``run/<id>`` on ``origin``, never forced.

        Only that branch, whatever the owner's ``push`` settings say: no tags
        (``followTags``), no submodule (``recurseSubmodules``) and no signed push
        (``gpgSign``), which GitHub refuses.
        """
        self.git(
            self.root,
            "push",
            "-q",
            "--no-follow-tags",
            "--recurse-submodules=no",
            "--no-signed",
            "origin",
            f"{head}:refs/heads/{branch(task.id)}",
        )

    def dirty(self) -> list[str]:
        """Return what is not committed in the main checkout (porcelain lines).

        A changed submodule counts, whatever ``diff.ignoreSubmodules`` says.
        """
        listing = self.git(
            self.root,
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
            "--ignore-submodules=none",
        )
        return [line for line in listing.split("\0") if line]

    def record(self, task: Task, pr: int, merged: bool) -> None:
        """Record the task's pull request, and ``merged``; a no-op when it is recorded.

        Compare-and-set on the records as they are now: tried once more after a change
        made meanwhile, then it is a WorldError.
        """
        for _ in range(2):
            try:
                old = read_records(self.root).get(task.id, Record())
                new = replace(old, pr=pr, state="merged" if merged else old.state)
                if new == old or update_record(self.root, task.id, old, new):
                    return
            except (StoreError, OSError) as error:
                raise WorldError(f"{task.id}'s pull request cannot be recorded: {error}") from error
        raise WorldError(f"{task.id}'s record kept changing while it was written")

    def note(self, task_id: str | None, stop: Stop) -> None:
        """Add the stop to the notes of the task's branch, or of the main checkout's.

        Not when the git settings or hooks changed since the run started: noting runs
        the owner's git (``git status``), which would use them. The stop says so instead.
        """
        try:
            changed = self.at_start is not None and self.fingerprint() != self.at_start
        except GitTimeout as error:  # the stop is still returned, with this as its note error
            raise WorldError(f"not noted: {error}") from error
        if changed:
            raise WorldError("not noted: the git settings or hooks changed during the run")
        path = self.worktree(task_id) if task_id is not None else self.root
        waits = "; ".join(stop.waiting)
        tried = f"devloop run stopped ({stop.kind}): {stop.reason}"
        if waits:
            tried += f". Waiting for you: {waits}"
        if len(tried) > notes.TEXT_CAP:
            tried = tried[: notes.TEXT_CAP - 30] + " (cut; see the run ledger)"
        try:
            notes.append(
                path if path.exists() else self.root, tried=tried, next_step=NEXT[stop.kind]
            )
        except notes.NotesError as error:
            raise WorldError(f"the stop could not be noted: {error}") from error
