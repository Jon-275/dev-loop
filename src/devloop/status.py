"""``devloop status``: one screen for an agent starting a session. It reads; it judges nothing.

Seven parts, each read on its own: the branch, the task to work on, the tasks' figures,
the branch's pull request, its review threads, its checks, and the newest hand-off note.
Each part has one state (:data:`STATES`):

- ``read``: the source was read, and the figures are what it said;
- ``absent``: the source was read and holds nothing (no task file, no pull request, no
  note): an answer, with its reason;
- ``not_read``: the source could not be read, with the reason. Its figures are ``None``,
  never a zero or an empty list, and the closing line names it (decision 0003).

The exit code is 0 when every part was read or is absent, and 3 when a part was not read
(the cli's "nothing failed but something could not be judged"). A failing check or task
does not change it: status reports, it does not gate.

Nothing is written and nothing is run but git: no gate, no acceptance command, no record
changed. GitHub is only read, through the one client and status's own budget
(``status_reads``, decision 0012), with ``GITHUB_TOKEN``. Text from outside (the task
file, GitHub, a note) is escaped by :func:`devloop.notes.visible` and cut at
:data:`TEXT_CAP` characters, with the cut counted; thread bodies and pull request titles
are never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import takewhile
from pathlib import Path

from devloop import notes as nt
from devloop import task_file as tf
from devloop import task_records as tr
from devloop import task_store as ts
from devloop.github_client import Budget, Http, status_http, status_reads, to_stderr

SCHEMA = 1
READ, ABSENT, NOT_READ = "read", "absent", "not_read"
STATES = (READ, ABSENT, NOT_READ)
#: Every figure each part has. A part that is not read has each of them, as ``None``.
FIELDS: Mapping[str, tuple[str, ...]] = {
    "branch": ("name", "detached", "head"),
    "task": (
        "kind",
        "id",
        "title",
        "chosen_because",
        "tier",
        "acceptance",
        "files",
        "waiting",
        "uncommitted",
    ),
    "tasks": ("total", "by_standing", "regressed", "stale", "orphans"),
    "pull_request": ("number", "pr_state", "draft", "head", "url", "found", "local_head"),
    "threads": ("total", "unresolved", "open"),
    "checks": ("head", "total", "passed", "failing", "pending", "other"),
    "note": ("warning", "total", "commit", "current", "time", "gates", "reported", "lines"),
}
PARTS = tuple(FIELDS)
#: The most characters of one text from outside that is printed; the rest is counted.
TEXT_CAP = 200
#: How many lines of each text of the note the screen shows (``--json`` has them all).
NOTE_LINES = 5
#: How many failing or pending checks, and open threads, the text lists (JSON lists all).
SHOWN = 5


@dataclass(frozen=True)
class Part:
    """One part of the screen: its state, why it is not ``read``, and its figures."""

    state: str
    reason: str | None = None
    data: Mapping[str, object] = field(default_factory=dict)

    def figures(self, name: str) -> dict[str, object]:
        """Return every figure of part ``name``: ``None`` for each one not read."""
        known = self.data if self.state == READ else {}
        return {key: known.get(key) for key in FIELDS[name]}


@dataclass(frozen=True)
class Status:
    """Every part, by name, in :data:`PARTS` order."""

    root: Path
    parts: Mapping[str, Part]

    def not_read(self) -> list[str]:
        """Return the names of the parts that were not read."""
        return [name for name in PARTS if self.parts[name].state == NOT_READ]

    def exit_code(self) -> int:
        """Return 3 when a part was not read, else 0."""
        return 3 if self.not_read() else 0


@dataclass
class Sources:
    """Where status reads from: the project, the environment, and GitHub's sender."""

    root: Path
    env: Mapping[str, str]
    send: Http = status_http
    budget: Budget = field(default_factory=status_reads)
    offline: bool = False
    repo: str | None = None
    remote: str = "origin"
    say: Callable[[str], None] = to_stderr


def safe(text: object) -> str:
    """Return ``text`` escaped and cut at :data:`TEXT_CAP` characters, the cut counted."""
    return cut(nt.visible(str(text)))


def cut(shown: str) -> str:
    """Return text already escaped, cut at :data:`TEXT_CAP` characters, the cut counted."""
    if len(shown) <= TEXT_CAP:
        return shown
    return f"{shown[:TEXT_CAP]}... ({len(shown) - TEXT_CAP} more characters not shown)"


def git_text(root: Path, *args: str) -> str:
    """Return git's output in ``root``, replace refs and grafts ignored."""
    return ts.plain_git(root, *args)


def read_branch(root: Path) -> Part:
    """Read the branch checked out and its commit (``None`` before the first commit)."""
    try:
        name = git_text(root, "branch", "--show-current").strip()
    except (subprocess.CalledProcessError, OSError) as error:
        return Part(NOT_READ, f"git cannot read the branch: {reason_of(error)}")
    try:
        head: str | None = git_text(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    except subprocess.CalledProcessError:
        head = None  # no commit yet
    except OSError as error:
        return Part(NOT_READ, f"git cannot read HEAD: {reason_of(error)}")
    return Part(READ, data={"name": name or None, "detached": not name, "head": head})


def reason_of(error: BaseException) -> str:
    """Return one line saying why a read failed."""
    if isinstance(error, subprocess.CalledProcessError):
        said = str(error.stderr or "").strip().splitlines()
        return safe(said[0] if said else f"git exited {error.returncode}")
    if isinstance(error, tf.TaskFileError):
        return safe("; ".join(error.problems))
    return safe(error)


def read_tasks(root: Path) -> tuple[Part, Part]:
    """Read the task to work on and the tasks' figures, from the work tree's task file.

    Only a task file that does not exist is ``absent``. Anything else that stops the read
    (git, the file, the records) leaves both parts not read.
    """
    path = root / tf.TASKS_FILE
    if not root.is_dir():
        why = f"cannot read the tasks: {safe(root)} is not a folder"
        return Part(NOT_READ, why), Part(NOT_READ, why)
    try:
        file = ts.load(root)
        seen = git_text(root, "--no-optional-locks", "status", "--porcelain", "--", tf.TASKS_FILE)
        uncommitted = bool(seen.strip())  # the option: status never rewrites .git/index
    except FileNotFoundError as error:
        if error.filename == str(path):
            return _no_task_file(root)
        why = f"cannot read the tasks: {reason_of(error)}"
        return Part(NOT_READ, why), Part(NOT_READ, why)
    except (OSError, subprocess.CalledProcessError, tf.TaskFileError, ts.StoreError) as error:
        why = f"cannot read the tasks: {reason_of(error)}"
        return Part(NOT_READ, why), Part(NOT_READ, why)
    return _task(file, uncommitted), _tasks(file)


def _no_task_file(root: Path) -> tuple[Part, Part]:
    """Return the two task parts when there is no task file: the records are still named.

    With no task file every record has no task. They are not counted as figures (there
    is no total to count them against) but named in the reason, so none is hidden; if
    the records cannot be read, the tasks' part is not read.
    """
    why = f"no {tf.TASKS_FILE}"
    try:
        records = ts.read_records(root)
    except (OSError, subprocess.CalledProcessError, ts.StoreError) as error:
        return Part(ABSENT, why), Part(NOT_READ, f"{why}, and {reason_of(error)}")
    if not records:
        return Part(ABSENT, why), Part(ABSENT, f"{why}, and no task records")
    ids = ", ".join(safe(key) for key in sorted(records))
    held = f"{why}, so no figures; {len(records)} task record(s) have no task: {ids}"
    return Part(ABSENT, why), Part(ABSENT, held)


def _task(file: tr.TaskFile, uncommitted: bool) -> Part:
    """Return the task part for ``file``: the chosen task, done, or stuck."""
    chosen = tr.next_task(file)
    data: dict[str, object] = {"uncommitted": uncommitted, "waiting": {}, "files": []}
    if isinstance(chosen, tr.Choice):
        task = chosen.task
        data |= {
            "kind": "choice",
            "id": task.id,
            "title": task.title,
            "chosen_because": chosen.reason,
            "tier": task.tier,
            "acceptance": task.acceptance,
            "files": list(task.files),
        }
    elif isinstance(chosen, tr.Done):
        data["kind"] = "done"
    else:
        data |= {"kind": "stuck", "waiting": {k: list(v) for k, v in chosen.waiting.items()}}
    return Part(READ, data=data)


def _tasks(file: tr.TaskFile) -> Part:
    """Return the tasks' figures: every standing counted, and the ids needing attention."""
    found = tr.summary(file)
    counts = {state: found.by_standing.get(state, 0) for state in (*tr.STATES, "stale")}
    data = {
        "total": found.total,
        "by_standing": counts,
        "regressed": list(found.regressed),
        "stale": list(found.stale),
        "orphans": list(found.orphans),
    }
    return Part(READ, data=data)


def read_note(root: Path, head: object) -> Part:
    """Read the branch's newest hand-off note: data from a file anyone can edit."""
    try:
        found = nt.read(root, limit=1)
    except (nt.NotesError, OSError) as error:
        return Part(NOT_READ, f"cannot read the notes: {reason_of(error)}")
    data: dict[str, object] = {
        "warning": nt.WARNING,
        "total": found.total,
        "lines": nt.render(found),
        "gates": [],
        "reported": [],
    }
    if found.newest_damaged:
        return Part(NOT_READ, "the newest line of the notes is damaged: the last note is unknown")
    if not found.notes and found.unread_bytes:
        why = f"no note in the file's last {nt.READ_CAP} bytes, and {found.unread_bytes} before"
        return Part(NOT_READ, f"{why} them were not read: an older note may be there")
    if not found.notes:
        return Part(ABSENT, "no note for this branch", data)
    note = found.notes[0]
    data |= {
        "commit": note.commit,
        "current": note.commit is not None and note.commit == head,
        "time": note.time,
        "gates": [{"name": g.name, "exit": g.exit} for g in note.gates],
        "reported": [{"name": r.name, "result": r.result} for r in note.reported],
    }
    return Part(READ, data=data)


def read_github(src: Sources, branch: Part) -> tuple[Part, Part, Part]:
    """Read the branch's pull request, its review threads and its head's checks."""
    from devloop import status_github

    return status_github.read_github(src, branch)


def collect(src: Sources) -> Status:
    """Read every part; each failure is kept as that part not read."""
    branch = read_branch(src.root)
    task, tasks = read_tasks(src.root)
    pull, threads, checks = read_github(src, branch)
    note = read_note(src.root, branch.data.get("head") if branch.state == READ else None)
    parts = {
        "branch": branch,
        "task": task,
        "tasks": tasks,
        "pull_request": pull,
        "threads": threads,
        "checks": checks,
        "note": note,
    }
    return Status(src.root, parts)


def to_json(status: Status) -> dict[str, object]:
    """Return the record ``--json`` prints: every part with every figure, ``None`` if not read."""
    return {
        "schema": SCHEMA,
        "root": str(status.root),
        "exit": status.exit_code(),
        "not_read": status.not_read(),
        "parts": {
            name: {"state": part.state, "reason": part.reason, **part.figures(name)}
            for name, part in status.parts.items()
        },
    }


def _branch_lines(part: Part) -> list[str]:
    """Return the branch's line."""
    head = part.data.get("head")
    at = f"at {head}" if head else "with no commit yet"
    if part.data.get("detached"):
        return [f"Branch: none, HEAD is detached {at}"]
    return [f"Branch: {safe(part.data.get('name'))} {at}"]


def _task_lines(part: Part) -> list[str]:
    """Return the task's lines: the chosen one and its acceptance command, done, or stuck."""
    data = part.data
    if data["kind"] == "done":
        lines = ["Task: none to do; every task is merged"]
    elif data["kind"] == "stuck":
        waiting = data["waiting"]
        assert isinstance(waiting, dict)
        why = "; ".join(
            f"{safe(k)} waits for {', '.join(safe(d) for d in v)}" for k, v in waiting.items()
        )
        lines = [f"Task: none can start: {why or 'the rest are blocked or waiting to merge'}"]
    else:
        lines = [
            f'Task: {data["id"]}, "{safe(data["title"])}" '
            f"({data['chosen_because']}, tier {data['tier']})",
            "  acceptance command, from the task file (status did not run it):",
            f"    | {safe(data['acceptance'])}",
        ]
    if data["uncommitted"]:
        lines.append(f"  {tf.TASKS_FILE} has uncommitted changes: this is the work tree's text")
    return lines


def _tasks_lines(part: Part) -> list[str]:
    """Return the tasks' figures: every standing counted, and the ids needing attention."""
    data = part.data
    counts = data["by_standing"]
    assert isinstance(counts, dict)
    each = ", ".join(f"{state} {count}" for state, count in counts.items())
    lines = [f"Tasks: {counts['passed']} of {data['total']} passed ({each})"]
    for label in ("regressed", "stale", "orphans"):
        ids = data[label]
        assert isinstance(ids, list)
        if ids:
            name = "records with no task" if label == "orphans" else label
            lines.append(f"  {name}: {', '.join(safe(i) for i in ids)}")
    return lines


_TITLES = {
    "branch": "Branch",
    "task": "Task",
    "tasks": "Tasks",
    "pull_request": "Pull request",
    "threads": "Review threads",
    "checks": "Checks",
    "note": "Hand-off note",
}
_LINES: Mapping[str, Callable[[Part], list[str]]] = {
    "branch": _branch_lines,
    "task": _task_lines,
    "tasks": _tasks_lines,
}
#: The parts GitHub answers (:mod:`devloop.status_github`).
GITHUB_PARTS = ("pull_request", "threads", "checks")


def _lines_of(name: str) -> Callable[[Part], list[str]]:
    """Return the function that prints part ``name`` once it was read."""
    if name in GITHUB_PARTS:
        from devloop import status_github

        return status_github.LINES[name]
    return _LINES[name]


def render(status: Status) -> list[str]:
    """Return the screen: one block per part, then the parts that were not read."""
    lines = [f"devloop status for {safe(status.root)}"]
    head = status.parts["branch"].data.get("head")
    for name, part in status.parts.items():
        title = _TITLES[name]
        if part.state == NOT_READ:
            lines.append(f"{title}: not read: {part.reason}")
        elif part.state == ABSENT and name != "note":
            lines.append(f"{title}: none: {part.reason}")
        elif name == "note":
            lines += _note_lines(part, head)
        else:
            lines += _lines_of(name)(part)
    missing = status.not_read()
    lines.append(
        f"Not read ({len(missing)} of {len(PARTS)} parts, so exit 3): {', '.join(missing)}. "
        "What was not read is unknown, not fine."
        if missing
        else f"All {len(PARTS)} parts were read."
    )
    return lines


_GATE_LINES = ("    gates run by devloop: ", "    gate results reported: ")


def _gates(line: str, data: Mapping[str, object]) -> str:
    """Return a note's gate line cut by item, never by character: every gate not passed named."""
    ran = line.startswith(_GATE_LINES[0])
    items = data["gates" if ran else "reported"]
    assert isinstance(items, list)
    said = (
        [(g["name"], f"exit {g['exit']}", g["exit"] == 0) for g in items]
        if ran
        else [(r["name"], r["result"], r["result"] == "passed") for r in items]
    )
    shown = [f"{name}: {what}" for name, what, ok in said if not ok]
    passed = [f"{name}: {what}" for name, what, ok in said if ok]
    more = f", and {len(passed) - SHOWN} more that passed" if len(passed) > SHOWN else ""
    listed = ", ".join(safe(text) for text in shown + passed[:SHOWN]) + more
    return f"{line[: line.index(':') + 2]}{listed}" if said else line


def _note_lines(part: Part, head: object) -> list[str]:
    """Return the note as ``devloop notes show`` prints it, and whether its commit is HEAD's."""
    rendered = part.data.get("lines")
    assert isinstance(rendered, list)
    lines = ["Hand-off note:"]
    run = 0  # lines of the caller's text in a row: each text is shown to NOTE_LINES lines
    for number, line in enumerate(rendered):
        run = run + 1 if line.startswith("    | ") else 0
        if run == NOTE_LINES + 1:
            rest = len(list(takewhile(lambda x: x.startswith("    | "), rendered[number:])))
            lines.append(f"      | ({rest} more lines not shown; devloop notes show prints them)")
        elif line.startswith(_GATE_LINES) and part.state == READ:
            lines.append(f"  {_gates(line, part.data)}")
        elif run <= NOTE_LINES:
            lines.append(f"  {cut(line)}" if line else "")
    commit = part.data.get("commit")
    if part.state == READ and commit is None:
        lines.append("  The note records no commit.")
    elif part.state == READ and commit != head:
        lines.append(f"  The note was written at commit {commit}; HEAD is now {head}.")
    return lines


def main(
    argv: Sequence[str], environ: Mapping[str, str] | None = None, send: Http = status_http
) -> int:
    """Run ``devloop status``: 0 when every part was read, 3 when one was not."""
    parser = argparse.ArgumentParser(prog="devloop status", description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    parser.add_argument("--json", action="store_true", help="print one JSON record")
    parser.add_argument("--repo", metavar="OWNER/NAME", help="the GitHub repository")
    parser.add_argument("--remote", default="origin", help="the remote naming the repository")
    parser.add_argument("--offline", action="store_true", help="do not ask GitHub")
    args = parser.parse_args(list(argv))
    env = os.environ if environ is None else environ
    root = args.root.resolve()
    src = Sources(root, env, send, offline=args.offline, repo=args.repo, remote=args.remote)
    status = collect(src)
    if args.json:
        print(json.dumps(to_json(status), indent=2, ensure_ascii=True))
    else:
        print("\n".join(render(status)))
    return status.exit_code()
