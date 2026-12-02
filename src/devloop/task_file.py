"""The task file: a plan's tasks, as people define them.

``.devloop/tasks.json`` holds for each task an id, a title, a tier, the files it may
touch, an acceptance command and the tasks it depends on. People write it, in a reviewed
commit; devloop reads it and never writes it. This module says what a valid file is
(:func:`parse_tasks`) and is ``devloop tasks check``.

This is not the benchmark's task list (``devloop.bench.tasks``).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devloop import job_log

TASKS_FILE = ".devloop/tasks.json"
#: The schema this devloop reads and writes. Any change to the schema raises it.
VERSION = 1
DEFAULT_TIMEOUT = 600
MAX_TIMEOUT = 3600
ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_REQUIRED = ("id", "title", "tier", "files", "acceptance")
_OPTIONAL = ("depends_on", "timeout")


class TaskFileError(Exception):
    """The task file is not valid; ``problems`` names every reason."""

    def __init__(self, problems: Sequence[str]) -> None:
        """Keep every problem, and show them all."""
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True)
class Task:
    """One task's definition, as a person wrote it."""

    id: str
    title: str
    tier: int
    files: tuple[str, ...]
    acceptance: str
    depends_on: tuple[str, ...] = ()
    timeout: int = DEFAULT_TIMEOUT


class _Twice(ValueError):
    """A JSON object wrote one key twice."""


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing a key written twice (the last would silently win)."""
    counts = Counter(key for key, _ in pairs)
    twice = [key for key, count in counts.items() if count > 1]
    if twice:
        raise _Twice(f"{twice[0]!r} is written twice")
    return dict(pairs)


def read_json(text: str) -> object:
    """Parse ``text`` as JSON; raise :class:`TaskFileError` when it is not, or repeats a key."""
    try:
        return json.loads(text, object_pairs_hook=_pairs)
    except _Twice as error:
        raise TaskFileError([str(error)]) from error
    except ValueError as error:
        raise TaskFileError([f"not JSON: {error}"]) from error


def is_int(value: object, low: int, high: int) -> bool:
    """Return whether ``value`` is an integer (never a boolean) from ``low`` to ``high``."""
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _is_text(value: object) -> bool:
    """Return whether ``value`` is a string that is not blank."""
    return isinstance(value, str) and bool(value.strip())


def _strings(value: object, least: int) -> bool:
    """Return whether ``value`` is a list of at least ``least`` distinct, non-blank strings."""
    return (
        isinstance(value, list)
        and len(value) >= least
        and all(isinstance(item, str) and item.strip() for item in value)
        and len(set(value)) == len(value)
    )


def version_problems(data: Mapping[str, Any]) -> list[str]:
    """Return what is wrong with a file's ``version``: missing, not a number, or newer."""
    version = data.get("version")
    if not isinstance(version, int) or not is_int(version, 1, sys.maxsize):
        return ["'version' must be a whole number, 1 or more"]
    if version > VERSION:
        return [f"written for version {version}; this devloop reads up to {VERSION}"]
    return []


def _task_problems(number: int, data: object) -> list[str]:
    """Return the problems of the ``number``-th task alone, each starting with its name.

    The name is the task's id, or ``task <number>`` when the id is not valid; a bad id
    does not stop the other fields being checked.
    """
    if not isinstance(data, dict):
        return [f"task {number}: must be an object"]
    task_id = data.get("id")
    valid_id = isinstance(task_id, str) and ID.fullmatch(task_id) is not None
    found: list[str] = []
    if "id" in data and not valid_id:
        found.append(f"id {task_id!r} must be lower-case letters, digits and hyphens, at most 64")
    found += [f"unknown key {key!r}" for key in data if key not in _REQUIRED + _OPTIONAL]
    found += [f"{key!r} is missing" for key in _REQUIRED if key not in data]
    rules: tuple[tuple[str, str, Callable[[object], bool]], ...] = (
        ("title", "must be text", _is_text),
        ("tier", "must be 1, 2 or 3", lambda v: is_int(v, 1, 3)),
        ("files", "must list at least one path pattern, each once", lambda v: _strings(v, 1)),
        (
            "acceptance",
            "must be a shell command, with no NUL",
            lambda v: _is_text(v) and "\0" not in str(v),
        ),
        ("depends_on", "must list task ids, each once", lambda v: _strings(v, 0)),
        ("timeout", f"must be seconds, 1 to {MAX_TIMEOUT}", lambda v: is_int(v, 1, MAX_TIMEOUT)),
    )
    found += [
        f"{key!r} {rule}" for key, rule, valid in rules if key in data and not valid(data[key])
    ]
    name = task_id if valid_id else f"task {number}"
    return [f"{name}: {problem}" for problem in found]


def _cycle(tasks: Mapping[str, Sequence[str]]) -> str:
    """Return the first dependency cycle as ``a -> b -> a``, or ``""`` when there is none."""
    # Depth first with an explicit stack, so a long chain cannot exhaust Python's recursion.
    done: set[str] = set()
    for start in tasks:
        if start in done:
            continue
        path = [start]
        on_path = {start}
        pending = [iter(tasks[start])]
        while pending:
            dependency = next(pending[-1], None)
            if dependency is None:
                finished = path.pop()
                on_path.discard(finished)
                done.add(finished)
                pending.pop()
            elif dependency in on_path:
                return " -> ".join([*path[path.index(dependency) :], dependency])
            elif dependency in tasks and dependency not in done:
                path.append(dependency)
                on_path.add(dependency)
                pending.append(iter(tasks[dependency]))
    return ""


def parse_tasks(text: str) -> tuple[Task, ...]:
    """Return the tasks ``text`` defines, in file order.

    Raises:
        TaskFileError: the file is not valid; every problem is named, not only the first.

    """
    data = read_json(text)
    if not isinstance(data, dict):
        raise TaskFileError(["the file must be an object with 'version' and 'tasks'"])
    problems = version_problems(data)
    problems += [f"unknown key {key!r}" for key in data if key not in ("version", "tasks")]
    items = data.get("tasks")
    if not isinstance(items, list) or not items:
        raise TaskFileError([*problems, "'tasks' must list at least one task"])
    for number, item in enumerate(items, 1):
        problems += _task_problems(number, item)
    # The checks across tasks read only what is well formed, so one bad task hides nothing.
    named = [i for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)]
    counts = Counter(item["id"] for item in named)
    graph: dict[str, list[str]] = {
        i["id"]: i.get("depends_on", []) for i in named if _strings(i.get("depends_on", []), 0)
    }
    problems += [f"id {key!r} is used by {n} tasks" for key, n in counts.items() if n > 1]
    for task_id, depends_on in graph.items():
        unknown = [d for d in depends_on if d not in counts]
        problems += [f"{task_id}: depends on unknown task {d!r}" for d in unknown]
    cycle = _cycle(graph)
    if cycle:
        problems.append(f"dependency cycle: {cycle}")
    if problems:
        raise TaskFileError(problems)
    return tuple(
        Task(
            item["id"],
            item["title"],
            item["tier"],
            tuple(item["files"]),
            item["acceptance"],
            tuple(item.get("depends_on", [])),
            item.get("timeout", DEFAULT_TIMEOUT),
        )
        for item in items
    )


def read_tasks(root: Path) -> tuple[Task, ...]:
    """Return the tasks of ``root``'s work-tree file.

    Raises:
        FileNotFoundError: there is no task file.
        OSError: it cannot be read (no permission, a directory, ...).
        TaskFileError: it is not valid, or not UTF-8 text.

    """
    try:
        text = (root / TASKS_FILE).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise TaskFileError([f"not UTF-8 text: {error}"]) from error
    return parse_tasks(text)


def check(root: Path) -> int:
    """Run ``devloop tasks check``: 0 valid, 1 with every problem named, 2 no file or unreadable."""
    try:
        tasks = read_tasks(root)
    except FileNotFoundError:
        print(f"devloop tasks: no {TASKS_FILE} in {root}", file=sys.stderr)
        return 2
    except TaskFileError as error:
        for problem in error.problems:
            print(job_log.error("Task file", problem), file=sys.stderr)
        print(f"devloop tasks: {len(error.problems)} problem(s) in {TASKS_FILE}", file=sys.stderr)
        return 1
    except OSError as error:
        reason = error.strerror or str(error)
        print(f"devloop tasks: cannot read {TASKS_FILE} in {root}: {reason}", file=sys.stderr)
        return 2
    print(f"devloop tasks: {len(tasks)} task(s) valid.")
    return 0


def main(argv: Sequence[str]) -> int:
    """Run ``devloop tasks``."""
    parser = argparse.ArgumentParser(prog="devloop tasks", description=__doc__.split("\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    sub = actions.add_parser("check", help=f"validate {TASKS_FILE} and name every problem")
    sub.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    sub = actions.add_parser("verify", help="run acceptance commands and record the results")
    sub.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    sub.add_argument(
        "--tasks-from",
        metavar="REV",
        default="HEAD",
        help="read the tasks from this revision, so a branch is not judged by commands it changed",
    )
    sub.add_argument("--task", action="append", default=[], help="a task id (repeatable)")
    args = parser.parse_args(list(argv))
    if args.action == "verify":
        from devloop.task_verify import command

        return command(args.root.resolve(), args.tasks_from, args.task, os.environ)
    return check(args.root.resolve())
