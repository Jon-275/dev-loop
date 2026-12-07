"""The merge gate's rules: which lane a pull request is in, and whether it may merge.

Nothing here reads a file or the network.

States. A pull request is in the **light** lane only when every changed path is a
document ``gate.light`` names; anything else is **strict**, and a change to a control
file is flagged.

Invariants:

1. Adding a file never makes a strict pull request light, or a flagged one unflagged.
2. A path no rule names is strict. Every doubt (a list that is not complete, an odd
   path, a file that is not a regular file, a rename from elsewhere) is strict.
3. A control file is never a document, whatever ``gate.light`` says, and configuration
   can add control files but never remove a built-in one.
4. A strict pull request passes only when every needed signal passed. A signal that is
   missing is waited for, never a pass.
5. A change to a control file by an author who is not trusted never passes.
6. A check bound to its workflow (``gate.checks`` with ``workflow``) counts only from
   the default branch's run for this pull request (:func:`judged_for`); its run for
   another pull request on the same head is left aside, and any other check run of its
   name fails it in both lanes (decision 0032).
7. With ``gate.base_check``, both lanes also need this pull request's ``Base check`` to
   be a success recorded at the base tip the gate read, with fewer than
   :data:`MAX_STATUSES` of them on the head (:func:`base_signal`), and the base job's
   newest run to have succeeded and none to be still going (decision 0033).
"""

from __future__ import annotations

import dataclasses
import enum
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Any

from devloop.base_marks import CONTEXT as BASE_CHECK
from devloop.base_marks import ours, read
from devloop.config import Config, Gate, GateCheck
from devloop.review.model import BOT_LOGIN, TRUSTED_ASSOCIATIONS

#: A longer path is read as strict.
MAX_PATH = 200
#: The most characters of a commit status description GitHub shows.
MAX_DESCRIPTION = 140
#: Folders devloop reads its rules from. Compared without regard to case.
CONTROL_FOLDERS = ("devloop",)
#: Single control files, from the root. Compared without regard to case.
CONTROL_FILES = ("devloop.toml", "uv.lock", "mkdocs.yml", "docker-compose.yml")
#: Control files by their name in any folder: instructions an agent reads, and settings
#: a check or a build picks up from the folder it runs in. Compared without regard to case.
#: The pytest names are every file pytest reads its settings from by name (``.pytest.ini``
#: and ``.pytest.toml`` too, though :func:`is_control`'s hidden-file rule, which test
#: selection also follows, already makes them control files).
CONTROL_NAMES = (
    "agents.*",
    "claude.*",
    "agent.md",
    "gemini.md",
    "skill.md",
    "codeowners",
    "conftest.py",
    "sitecustomize.py",
    "usercustomize.py",
    "*.pth",
    "dockerfile",
    "dockerfile.*",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "mypy.ini",
    "pytest.ini",
    ".pytest.ini",
    "pytest.toml",
    ".pytest.toml",
    "tox.ini",
    "ruff.toml",
    "uv.toml",
)
#: The characters a document's path may be made of.
PLAIN = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")
#: The kinds of change the gate understands.
KNOWN_CHANGES = ("added", "modified", "removed", "renamed")
#: A regular file that cannot be run: the only kind a document may be.
REGULAR = "100644"


class Signal(enum.Enum):
    """Where one review stands on the head."""

    PASSED = "passed"
    FAILED = "failed"
    WAITING = "waiting"


@dataclass(frozen=True)
class ChangedFile:
    """One changed file of a pull request.

    Attributes:
        path: Its path now, as GitHub wrote it.
        status: The kind of change: added, modified, removed or renamed.
        previous: Its path before a rename.
        mode: Its git mode on the head (``100644`` for a regular file); None when it
            was removed or the mode could not be read.

    """

    path: str
    status: str
    previous: str | None
    mode: str | None


@dataclass(frozen=True)
class Lane:
    """The lane of a pull request.

    Attributes:
        light: True only when every changed path is a document ``gate.light`` names.
        control: True when a changed path is a control file.
        reason: Why, in a few words, with no file name in it.

    """

    light: bool
    control: bool
    reason: str


@dataclass(frozen=True)
class Verdict:
    """What the gate posts: a commit status state and its one-line description."""

    state: str
    description: str


def rules(config: Config) -> Gate:
    """Return ``config.gate`` with the files devloop itself reads added to its control files.

    These are the project's skills, lenses and council roles, the folders skills are
    rendered to, the lessons seed and page, the file the lessons' rules go in, and the
    review's feedback and patterns files. A folder set to the repository root (``.``)
    makes every path a control file.
    """
    folders = (
        config.skills.project,
        *config.agents.skills_targets,
        config.review.lenses_dir,
        config.council.roles_dir,
    )
    lessons, review = config.lessons, config.review
    files = (lessons.seed, lessons.doc, lessons.agents, review.feedback, review.lessons)
    managed: list[str] = []
    for folder in folders:
        name = PurePosixPath(folder).as_posix()
        managed += ["**"] if name == "." else [name, f"{name}/**"]
    managed += [name for name in files if name]
    return dataclasses.replace(config.gate, control=(*config.gate.control, *managed))


@cache
def _pattern(glob: str) -> re.Pattern[str]:
    """Compile a path glob: ``*`` and ``?`` stay inside one folder, ``**`` crosses folders."""
    parts = glob.split("/")
    out: list[str] = []
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "**":
            out.append(".+" if last else "(?:[^/]+/)*")
            continue
        out += ["[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in part]
        out.append("" if last else "/")
    return re.compile("".join(out))


def matches(path: str, globs: Sequence[str]) -> bool:
    """Return whether one of ``globs`` matches the whole of ``path``."""
    return any(_pattern(glob).fullmatch(path) for glob in globs)


def is_control(path: str, extra: Sequence[str] = ()) -> bool:
    """Return whether ``path`` is a control file, whatever its case.

    Built in: a hidden file or folder anywhere (tools read their settings from these:
    ``.github``, ``.claude``, ``.gitattributes``, ``.vscode``), devloop's own folder and
    file, and the agent instructions and tool settings of :data:`CONTROL_NAMES`.
    ``extra`` globs add to them.
    """
    lowered = path.casefold()
    parts = lowered.split("/")
    return (
        parts[0] in CONTROL_FOLDERS
        or any(part.startswith(".") for part in parts)
        or lowered in CONTROL_FILES
        or matches(parts[-1], CONTROL_NAMES)
        or matches(lowered, [glob.casefold() for glob in extra])
    )


def _is_plain(path: str) -> bool:
    """Return whether ``path`` is an ordinary relative path with nothing hidden in it."""
    if not path or len(path) > MAX_PATH or not set(path) <= PLAIN:
        return False
    # No empty, "." or ".." part, no hidden file or folder, no name a shell reads as an option.
    return all(part and part[0] not in ".-" for part in path.split("/"))


def is_document(path: str, gate: Gate) -> bool:
    """Return whether ``gate.light`` names ``path``, in exactly this spelling."""
    return _is_plain(path) and not is_control(path, gate.control) and matches(path, gate.light)


def lane(
    files: Sequence[ChangedFile], *, expected: int, known: Collection[str], gate: Gate
) -> Lane:
    """Return the lane of a pull request that changes ``files``.

    Light only when the list is complete (``expected`` files, as the pull request
    reports, each path once), not empty, no longer than ``gate.max_light_files``, and
    every file is a regular document under each name it has or had. Anything else, and
    every doubt, is strict. A list that is empty or not complete may hide a control
    file, so it is flagged as one.

    Args:
        files: The changed files.
        expected: How many files the pull request says it changes.
        known: The paths on the default branch. A name a file has or had that differs
            from one of them, or from another such name, only by case is strict: on
            some systems one replaces the other.
        gate: The rules, from :func:`rules`.

    """
    if isinstance(known, str) or isinstance(expected, bool):
        raise TypeError("known is a collection of paths and expected a whole number")
    names = [name for file in files for name in (file.path, file.previous) if name is not None]
    paths = [file.path for file in files]
    if not files:
        return Lane(False, True, "no changed file could be read")
    if len(files) != expected or len(set(paths)) != len(paths):
        return Lane(False, True, "the list of changed files is not complete")
    if any(is_control(name, gate.control) for name in names):
        return Lane(False, True, "control files change")
    if len({name.casefold() for name in names}) != len(names):
        return Lane(False, False, "two changed paths differ only by case")
    if len(files) > gate.max_light_files:
        return Lane(False, False, f"more than {gate.max_light_files} files change")
    folded = {name.casefold(): name for name in known}
    for file in files:
        if file.status not in KNOWN_CHANGES:
            return Lane(False, False, "a kind of change the gate does not know")
        if (file.status == "renamed") != bool(file.previous):
            return Lane(False, False, "a rename and its earlier name do not agree")
        mine = [name for name in (file.path, file.previous) if name is not None]
        if not all(is_document(name, gate) for name in mine):
            return Lane(False, False, "files other than documents change")
        if file.status != "removed" and file.mode != REGULAR:
            return Lane(False, False, "a document that is not a regular file")
        if any(folded.get(name.casefold(), name) != name for name in mine):
            return Lane(False, False, "a path that differs from an existing one only by case")
    return Lane(True, False, "documents only")


def _line(start: str, names: Sequence[str]) -> str:
    """Return ``start`` and the names, or their count when the names would not fit."""
    line = f"{start} {', '.join(names)}"
    if len(line) <= MAX_DESCRIPTION:
        return line
    return f"{start} {len(names)} reviews (the run's log names each)"


#: No bound check.
_NO_SIGNALS: Mapping[str, Signal] = MappingProxyType({})


def decide(
    found: Lane,
    *,
    trusted: bool,
    needed: Mapping[str, Signal],
    blocking: Mapping[str, Signal],
    bound: Mapping[str, Signal] = _NO_SIGNALS,
) -> Verdict:
    """Return the verdict for a pull request in lane ``found``.

    Args:
        found: The pull request's lane.
        trusted: The author is one :func:`is_trusted` names.
        needed: Every signal the strict lane needs (``gate.statuses`` and
            ``gate.checks``), by name.
        blocking: The ``gate.light_blocks`` statuses, by name: a failed one fails the
            light lane too.
        bound: The checks bound to their workflow, by name (also in ``needed``): a failed
            one fails the light lane too, and one waited for keeps it pending.

    """
    if found.control and not trusted:
        return Verdict(
            "failure", f"Not judged ({found.reason}): a maintainer re-opens it from a branch here"
        )
    if found.light:
        signals = {**blocking, **bound}
        failed = [name for name, signal in signals.items() if signal is Signal.FAILED]
        if failed:
            return Verdict("failure", _line("Light lane: failed:", failed))
        waiting = [name for name, signal in bound.items() if signal is Signal.WAITING]
        if waiting:
            return Verdict("pending", _line("Light lane: waiting for", waiting))
        return Verdict("success", "Light lane (documents only): no outside review needed")
    failed = [name for name, signal in needed.items() if signal is Signal.FAILED]
    if failed:
        return Verdict("failure", _line(f"Strict lane ({found.reason}): failed:", failed))
    waiting = [name for name, signal in needed.items() if signal is Signal.WAITING]
    if waiting:
        return Verdict("pending", _line(f"Strict lane ({found.reason}): waiting for", waiting))
    if not needed:  # the configuration refuses this; nothing to wait for is never a pass
        return Verdict("pending", f"Strict lane ({found.reason}): no review is configured")
    return Verdict("success", f"Strict lane ({found.reason}): reviews complete")


def is_trusted(pull: Mapping[str, Any], repo: str, trusted_bots: Sequence[str]) -> bool:
    """Return whether the author's pull requests are judged as the owner's are.

    GitHub's own word on the author: the owner, a member or a collaborator. Or a bot,
    one in ``trusted_bots`` or the repository's own workflow account, whose pull request
    comes from a branch of ``repo`` itself: the same login on a fork's head is not trusted.
    Repository names are compared without regard to case, as GitHub does.
    """
    if pull.get("author_association") in TRUSTED_ASSOCIATIONS:
        return True
    user = pull.get("user") or {}
    head_repo = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
    named = user.get("login") in (BOT_LOGIN, *trusted_bots)
    same = isinstance(head_repo, str) and head_repo.casefold() == repo.casefold()
    return user.get("type") == "Bot" and named and same


def status_signal(statuses: Sequence[Mapping[str, Any]], context: str) -> Signal:
    """Return the newest status named ``context`` that the workflow account posted, as a signal.

    A status from any other account is as if it were missing.
    """
    own = [
        status
        for status in statuses
        if status.get("context") == context
        and (status.get("creator") or {}).get("login") == BOT_LOGIN
    ]
    if not own:
        return Signal.WAITING
    state = max(own, key=lambda status: int(status.get("id") or 0)).get("state")
    if state == "success":
        return Signal.PASSED
    return Signal.WAITING if state == "pending" else Signal.FAILED


def check_signal(runs: Sequence[Mapping[str, Any]], check: GateCheck, *, trusted: bool) -> Signal:
    """Return the newest run of ``check``, as a signal.

    Only a run of that name made by the check's own app counts. A run the app skipped
    passes for a trusted author, as a required check does; for any other author it is
    not a review, so the gate keeps waiting.
    """
    own = [
        run
        for run in runs
        if run.get("name") == check.name and (run.get("app") or {}).get("id") == check.app
    ]
    if not own:
        return Signal.WAITING
    newest = max(own, key=lambda run: int(run.get("id") or 0))
    if newest.get("status") != "completed":
        return Signal.WAITING
    conclusion = newest.get("conclusion")
    if conclusion == "success":
        return Signal.PASSED
    if conclusion in ("neutral", "skipped"):
        return Signal.PASSED if trusted else Signal.WAITING
    return Signal.FAILED


@dataclass(frozen=True)
class CheckRun:
    """One check run on the head, as the gate read it.

    Attributes:
        id: Its id; a higher one is newer.
        name: Its name.
        app: The id of the app that made it.
        head_sha: The commit it is on.
        suite: The id of its check suite: for a workflow's job, that run's suite.
        status: ``queued``, ``in_progress`` or ``completed``.
        conclusion: How it ended, or None while it has not.

    """

    id: int
    name: str
    app: int
    head_sha: str
    suite: int
    status: str
    conclusion: str | None


@dataclass(frozen=True)
class WorkflowRun:
    """One workflow run on the head, as the gate read it.

    Attributes:
        suite: The id of its check suite.
        path: The workflow file it ran.
        event: The event that started it.
        head_sha: The commit it ran for.
        title: Its ``display_title``: what its ``run-name`` says.
        refs: The ref of each workflow it called.
        status: ``queued``, ``in_progress`` or ``completed``.

    """

    suite: int
    path: str
    event: str
    head_sha: str
    title: str
    refs: tuple[str, ...]
    status: str = "completed"


#: What :func:`judged_for` answers for a run that is the default branch's in every way it
#: can yet tell, but is still going and lists no called workflow: no pull request has
#: number 0.
NOT_YET = 0
#: The number a bound workflow's ``run-name`` ends with: ``#`` and a pull request's number.
_NUMBER = re.compile(r"#([1-9][0-9]*)", re.ASCII)


def judged_for(
    found: CheckRun, runs: Sequence[WorkflowRun], check: GateCheck, *, head: str, default: str
) -> int | None:
    """Return the pull request a run of ``check``'s workflow on the default branch judged.

    None when ``found`` is not such a run, and :data:`NOT_YET` for one that would be but
    is still going and lists no called workflow yet. It must be the check's app's, on ``head``, and
    its check suite exactly one workflow run: started by ``pull_request_target`` (GitHub
    runs that event from the default branch, for a pull request into any branch), of the
    configured file exactly, on ``head``, every workflow it calls (at least one) taken
    from the default branch, and its ``run-name`` ``"<title> #<number>"``.
    """
    mine = [run for run in runs if run.suite == found.suite]
    if found.app != check.app or found.head_sha != head or len(mine) != 1:
        return None
    run = mine[0]
    prefix = f"{check.title} "
    number = _NUMBER.fullmatch(run.title[len(prefix) :]) if run.title.startswith(prefix) else None
    trusted = (
        run.event == "pull_request_target"
        and of_workflow(run.path, f".github/workflows/{check.workflow}")
        and run.head_sha == head
        and all(ref == f"refs/heads/{default}" for ref in run.refs)
    )
    if not trusted or not number:
        return None
    if not run.refs:
        return NOT_YET if run.status != "completed" else None
    return int(number.group(1))


def origin_signal(
    found: Sequence[CheckRun],
    runs: Sequence[WorkflowRun],
    check: GateCheck,
    *,
    head: str,
    number: int,
    default: str,
) -> tuple[Signal, str]:
    """Return the signal of a check bound to its workflow, and why, in a few words.

    Any check run of the check's name that is not the default branch's run
    (:func:`judged_for`) fails it, whatever it concluded. The default branch's run for
    another pull request on the same head is left aside: anyone can open one, so it
    neither passes nor fails this one. With no failure, this pull request's newest run
    decides: waiting while there is none or it has not ended, a pass only for
    ``success``. A skipped or neutral run fails, even for a trusted author: it measured
    nothing.
    """
    named = [run for run in found if run.name == check.name]
    judged = {run.id: judged_for(run, runs, check, head=head, default=default) for run in named}
    foreign = [run for run in named if judged[run.id] is None]
    ours = [run for run in named if judged[run.id] == number]
    early = [run for run in named if judged[run.id] == NOT_YET]
    if foreign:
        first = min(foreign, key=lambda run: run.id)
        made = [run for run in runs if run.suite == first.suite]
        source = f"{made[0].path} {made[0].event}" if len(made) == 1 else f"app {first.app}"
        return Signal.FAILED, f"a check run from {source}"
    if early:
        return Signal.WAITING, "a run has not yet listed the workflows it calls"
    if not ours:
        return Signal.WAITING, "no run yet"
    newest = max(ours, key=lambda run: run.id)
    if newest.status != "completed":
        return Signal.WAITING, "running"
    if newest.conclusion == "success":
        return Signal.PASSED, "passed"
    return Signal.FAILED, f"{newest.conclusion or 'no conclusion'}"


#: How many runs for one pull request, head and tree may be started before the gate
#: stops starting new ones and says so: a run that never finishes, or that never names
#: what it tested, is not started again for ever.
MAX_FULL_STARTS = 2


@dataclass(frozen=True)
class FullRun:
    """One run of the full-checks workflow, as the gate read it.

    Attributes:
        id: The run's id.
        title: Its ``display_title``: what it says it tested.
        path: The workflow file it ran.
        event: The event that started it.
        branch: The branch it ran from.
        on_default: Its commit is on the default branch (the default branch contains it).
        same_file: The workflow file at its commit is the default branch's copy now.
        bind: How its bind job ended, or ``None`` while it has not.
        test: How its test job ended, or ``None`` while it has not.

    """

    id: int
    title: str
    path: str
    event: str
    branch: str
    on_default: bool
    same_file: bool
    bind: str | None
    test: str | None


@dataclass(frozen=True)
class FullAnswer:
    """What the full run says for a head: a signal, whether to start one, and why."""

    signal: Signal
    start: bool
    reason: str


def of_workflow(run_path: object, path: str) -> bool:
    """Return whether a run's ``path`` is the configured workflow file ``path``, exactly.

    No prefix, suffix or case match: a run of any other file, or of an older name of this
    one, is not the configured workflow. The reader's filter and :func:`verified` both
    use this, so they cannot drift apart.
    """
    return isinstance(run_path, str) and run_path == path


def verified(run: FullRun, *, title: str, path: str, default: str) -> bool:
    """Return whether ``run`` is a full run the gate trusts for ``title``.

    Started by ``workflow_dispatch`` from the default branch, of the configured workflow
    file, at a commit the default branch contains whose copy of that file is the default
    branch's copy now, and naming exactly this pull request, head and test-merge tree. A
    status of the same name proves none of this.
    """
    return (
        run.title == title
        and of_workflow(run.path, path)
        and run.event == "workflow_dispatch"
        and run.branch == default
        and run.on_default
        and run.same_file
    )


def full_signal(
    runs: Sequence[FullRun], *, title: str, path: str, default: str, started: int = 0
) -> FullAnswer:
    """Return the full run's signal for the head and tree ``title`` names.

    Judged by the run's bind and test jobs, not by the run's own conclusion, so a later
    job (the one that wakes the gate) can neither fail a passed run nor keep it running.
    A verified run whose two jobs passed passes. One whose bind passed and whose test has
    not ended waits. Otherwise the newest verified run that is not stale (its bind job
    failed: the pull request had moved on) decides: a test that failed, timed out or was
    cancelled fails, and no new run is started: a person re-runs its failed jobs, so a
    flaky test stays visible. With none, the gate starts one, until ``started`` (every run
    named for this pull request, head and tree, verified or not) reaches
    :data:`MAX_FULL_STARTS`.
    """
    ours = [run for run in runs if verified(run, title=title, path=path, default=default)]
    if any(run.bind == "success" and run.test == "success" for run in ours):
        return FullAnswer(Signal.PASSED, False, "full checks passed")
    if any(run.bind in (None, "success") and run.test is None for run in ours):
        return FullAnswer(Signal.WAITING, False, "full checks running")
    judged = [run for run in ours if run.bind == "success"]
    if judged:
        newest = max(judged, key=lambda run: run.id)
        how = newest.test or "no conclusion"
        return FullAnswer(Signal.FAILED, False, f"full checks {how} (run {newest.id}); re-run it")
    if started >= MAX_FULL_STARTS:
        return FullAnswer(
            Signal.FAILED, False, f"full checks did not finish cleanly in {started} runs"
        )
    return FullAnswer(Signal.WAITING, True, "full checks started")


#: GitHub keeps at most this many statuses of one name on a commit; past it no post is
#: taken, so the one that stands may be stale.
MAX_STATUSES = 1000


def base_signal(statuses: Sequence[Mapping[str, Any]], number: int, tip: str) -> tuple[Signal, str]:
    """Return what ``Base check`` says for pull request ``number`` at base tip ``tip``, and why.

    Every ``Base check`` status on the head, from any account, counts toward
    :data:`MAX_STATUSES`: at that many, FAILED. Then the newest (by id) that the workflow
    account posted and that is this pull request's (:func:`devloop.base_marks.ours`) or
    carries no record or mark at all decides; another pull request's is left aside. Only
    a success whose record is ``tip`` passes. A success at another tip waits: it judged an
    older base. A bare status or a mark follows its state, and is never a pass.
    """
    named = [status for status in statuses if status.get("context") == BASE_CHECK]
    if len(named) >= MAX_STATUSES:
        return Signal.FAILED, f"{MAX_STATUSES:,} statuses on this head: push a new commit"
    own = [
        status
        for status in named
        if (status.get("creator") or {}).get("login") == BOT_LOGIN
        and (ours(status, number) is not None or read(str(status.get("description") or "")) is None)
    ]
    if not own:
        return Signal.WAITING, "no Base check for this pull request yet"
    newest = max(own, key=lambda status: int(status.get("id") or 0))
    state, record = newest.get("state"), ours(newest, number)
    if state == "pending":
        return Signal.WAITING, "Base check is pending: see its status"
    if state != "success":
        return Signal.FAILED, "Base check failed: see its status"
    if record is None or record.kind != "tip":
        return Signal.FAILED, "a Base check success with no record of its base"
    if record.tip != tip:
        return Signal.WAITING, (
            f"Base check judged base {record.tip[:7]}, the base is now {tip[:7]}: "
            "re-run Base status"
        )
    return Signal.PASSED, "passed"


def running(
    runs: Sequence[WorkflowRun],
    check: GateCheck,
    *,
    head: str,
    number: int,
    seen: Collection[int],
) -> bool:
    """Return whether a run of ``check``'s bound workflow for pull request ``number`` is going.

    A run waiting in its queue may have no check run yet, so its check runs alone do not
    show it: one of the configured file, started by ``pull_request_target`` on ``head``,
    named for this pull request, not completed, and whose check suite has no check run of
    the check's name (``seen``: the suites that have one) keeps the check waiting. A run
    whose check run exists is judged by that check run (:func:`origin_signal`); so is the
    run whose last job is the gate reading it now.
    """
    return any(
        run.status != "completed"
        and run.suite not in seen
        and run.event == "pull_request_target"
        and of_workflow(run.path, f".github/workflows/{check.workflow}")
        and run.head_sha == head
        and run.title == f"{check.title} #{number}"
        for run in runs
    )
