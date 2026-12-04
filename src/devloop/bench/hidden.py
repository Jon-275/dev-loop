"""The benchmark's hidden tests: whether the agent's change is correct, not only conforming.

Each task has a module of tests under ``hidden_tests/`` that is never in the agent's
working copy. :func:`load` reads it once, before any agent starts, and checks that it
holds exactly the tests the task declares. :func:`judge` runs it after the agent stopped:

- in a copy of the agent's checkout (no ``.git``, no worktrees), so the tree the agent
  left is not changed and the tests never land in it;
- with devloop's own command, ``python -I -S -B``, in a new process group that is killed
  when they end or at the time limit (a process that put itself in a new session is not
  in the group and is not stopped), and with the minimal environment, so no token in the
  maintainer's shell reaches the agent's code;
- the runner loads the hidden module before the copy goes on ``sys.path``, and writes its
  result to a file in a fresh folder outside the copy; what the code prints is not read.
  There is no nonce: the agent's code runs in the runner's process and could read one,
  so it would prove nothing a fresh folder does not.

The check passes only when every declared test ran and passed. It is not proof against an
agent that games the judge on purpose: the agent's code runs in the judging process, and
the agent can read any file the maintainer can, this package included, during its run.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from devloop import session

from .tasks import Task

FOLDER = Path(__file__).resolve().parent / "hidden_tests"
#: Seconds the hidden tests may take.
TIMEOUT = 120
#: The longest reason shown for one failed test.
_REASON = 200
#: Bytes of the runner's output kept, from its end: the last line is the reason it failed.
_TAIL = 8192
#: Seconds between checks that the runner has ended, while it is quiet.
_POLL = 0.05
#: Bytes read from the runner's output at a time, and how many reads drain what it left.
_CHUNK = 65536
_LEFT = 16
#: Folders of the agent's checkout that are not copied: git's, and other worktrees.
_SKIP = (".git", ".worktrees", "__pycache__")
#: The interpreter's flags for the runner: isolated (no cwd, user site or PYTHON*
#: variables on the path), no ``site`` (no ``.pth`` file or ``sitecustomize`` runs) and
#: no bytecode written into the copy.
FLAGS = ("-I", "-S", "-B")
#: Run by ``python -I -S -B -c``: argv is the copy, the tests' file and the result file.
#: The hidden module, and every standard module it imports, is loaded before the copy
#: goes on ``sys.path``, so a module in the checkout cannot stand in for one of them. A
#: test is named by its method, also for a subTest's failure, so a failing subTest fails
#: its test. The module is registered as ``hidden_tests`` so its module fixtures run; a
#: fixture's error keeps its description, which no declared test has, and fails the run.
RUNNER = """
import json, sys, unittest
from collections.abc import Iterator
copy, source, out = sys.argv[1:4]
module = type(sys)("hidden_tests")
sys.modules["hidden_tests"] = module
with open(source, encoding="utf-8") as handle:
    exec(compile(handle.read(), "hidden_tests", "exec"), module.__dict__)
sys.path.insert(0, copy)
suite = unittest.defaultTestLoader.loadTestsFromModule(module)

def flat(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    \"\"\"Yield every test in ``suite``, its nested suites opened.\"\"\"
    for test in suite:
        yield from (flat(test) if isinstance(test, unittest.TestSuite) else [test])

def name(test: object) -> str:
    \"\"\"Return a test's method name, also for a subTest's failure.

    A class or module fixture's error is not a test: it keeps its description, such as
    ``tearDownClass (hidden_tests.Hidden)``, which is never a declared name.
    \"\"\"
    test = getattr(test, "test_case", test)
    if isinstance(test, unittest.TestCase):
        return test.id().rsplit(".", 1)[-1]
    return str(test)

ids = [name(test) for test in flat(suite)]
result = unittest.TestResult()
suite.run(result)
bad = {}
for kind, found in (("failed", result.failures), ("error", result.errors)):
    for test, trace in found:
        lines = trace.strip().splitlines() or [kind]
        bad[name(test)] = f"{kind}: {lines[-1]}"
for test, why in result.skipped:
    bad[name(test)] = f"skipped: {why}"
for test, _ in result.expectedFailures:
    bad[name(test)] = "an expected failure"
for test in result.unexpectedSuccesses:
    bad[name(test)] = "an unexpected success"
if result.testsRun != len(ids):
    bad.update({test: "not run" for test in ids if test not in bad})
passed = [test for test in ids if test not in bad]
with open(out, "w", encoding="utf-8") as handle:
    json.dump({"passed": passed, "failed": bad}, handle)
"""


@dataclass(frozen=True)
class Hidden:
    """One task's hidden tests, as read before any agent started."""

    task: str
    source: str
    ids: frozenset[str]
    sha256: str


def _path(task: str) -> Path:
    """Return the file of ``task``'s hidden tests."""
    return FOLDER / f"{task.replace('-', '_')}.py"


def _ids(source: str, name: str) -> frozenset[str]:
    """Return the test method names the module ``source`` holds, without running them."""
    module = ModuleType(f"hidden_{name}")
    exec(compile(source, str(_path(name)), "exec"), module.__dict__)
    found: set[str] = set()
    pending: list[unittest.TestSuite | unittest.TestCase] = [
        unittest.defaultTestLoader.loadTestsFromModule(module)
    ]
    while pending:
        item = pending.pop()
        if isinstance(item, unittest.TestSuite):
            pending.extend(item)
        else:
            found.add(item.id().rsplit(".", 1)[-1])
    return frozenset(found)


def load(task: Task) -> Hidden:
    """Read ``task``'s hidden tests and check they are exactly the tests it declares.

    Raises ValueError when the module's tests differ from the declared ones, and OSError
    when it cannot be read: either is devloop's own fault, found before any agent starts.
    """
    name, declared = task.name, frozenset(task.hidden)
    source = _path(name).read_text(encoding="utf-8")
    found = _ids(source, name)
    if found != declared or not declared:
        missing = sorted(declared - found)
        extra = sorted(found - declared)
        raise ValueError(
            f"{name}: the hidden tests differ from the declared ones "
            f"(declared, not in the module: {', '.join(missing) or 'none'}; "
            f"in the module, not declared: {', '.join(extra) or 'none'})"
        )
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return Hidden(name, source, declared, digest)


def _copy(root: Path, dest: Path) -> None:
    """Copy the agent's checkout to ``dest``: links as links, without git or worktrees.

    A named pipe or a socket is never opened for reading: shutil refuses it, and the error
    (an OSError, naming the file) fails the check with its reason.
    """
    shutil.copytree(root, dest, symlinks=True, ignore=shutil.ignore_patterns(*_SKIP))


def _one_line(text: str) -> str:
    """Return ``text`` as one short line that cannot break out of a code span."""
    return " ".join(text.split())[:_REASON].replace("`", "'")


def _stop(group: int) -> None:
    """Kill the process group ``group``; it may be gone already."""
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return


def _drain(pipe: int, runner: subprocess.Popen[bytes]) -> tuple[bool, bytes]:
    """Read the runner's output until it ends; return whether it ended in time, and a tail.

    Only the last ``_TAIL`` bytes are kept, so code that prints without end fills neither
    the disk nor the memory. Once the runner has ended, what it left in the pipe is read
    (at most ``_LEFT`` reads) and nothing more: a process it left behind that still
    writes does not hold the judge.
    """
    deadline = time.monotonic() + TIMEOUT
    tail = b""
    while runner.poll() is None:
        left = deadline - time.monotonic()
        if left <= 0:
            return False, tail
        if not select.select([pipe], [], [], min(left, _POLL))[0]:
            continue
        chunk = os.read(pipe, _CHUNK)
        if not chunk:  # every writer closed the pipe: only the runner's end is left to wait for
            try:
                runner.wait(timeout=max(left, 0))
            except subprocess.TimeoutExpired:
                return False, tail
        tail = (tail + chunk)[-_TAIL:]
    for _ in range(_LEFT):
        chunk = os.read(pipe, _CHUNK) if select.select([pipe], [], [], 0)[0] else b""
        if not chunk:
            break
        tail = (tail + chunk)[-_TAIL:]
    return True, tail


def _run(copy: Path, source: Path, out: Path) -> tuple[bool, bytes]:
    """Run the hidden tests in ``copy``; return whether they ended in time, and their output's tail.

    Their process group is killed when they end or run over. A process that put itself
    in a new session is not in the group and is not stopped.
    """
    command = [sys.executable, *FLAGS, "-c", RUNNER, str(copy), str(source), str(out)]
    pipe, sink = os.pipe()
    try:
        runner = subprocess.Popen(
            command,
            cwd=copy,
            env=dict(session.minimal_env().values),
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        os.close(sink)
    try:
        return _drain(pipe, runner)
    finally:
        _stop(runner.pid)
        runner.wait()
        os.close(pipe)


def judge(tests: Hidden, root: Path) -> tuple[bool, str]:
    """Run ``tests`` against the agent's checkout at ``root``; return passed and why.

    Fails closed: a run over the time limit, no result from devloop's runner, any
    declared test that did not run and pass, or any error outside the declared tests (a
    class or module fixture's ``tearDown``, say) is a failure, with the reason.
    """
    total = len(tests.ids)
    with tempfile.TemporaryDirectory(prefix="devloop-hidden-") as scratch:
        copy, judge_dir = Path(scratch) / "copy", Path(scratch) / "judge"
        judge_dir.mkdir()
        _copy(root, copy)
        source, out = judge_dir / "tests.py", judge_dir / "result.json"
        source.write_text(tests.source, encoding="utf-8")
        in_time, tail = _run(copy, source, out)
        if not in_time:
            return False, f"0 of {total} hidden tests passed: they ran over {TIMEOUT}s"
        try:
            data = json.loads(out.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            lines = tail.decode("utf-8", errors="replace").strip().splitlines()
            last = _one_line(lines[-1]) if lines else "no output"
            return False, f"0 of {total} hidden tests passed: no result from the runner: `{last}`"
    passed = data.get("passed") if isinstance(data, dict) else None
    failed = data.get("failed") if isinstance(data, dict) else None
    if not isinstance(passed, list) or not isinstance(failed, dict):
        return False, f"0 of {total} hidden tests passed: the runner's result is not readable"
    ok = tests.ids & {name for name in passed if isinstance(name, str)}
    outside = sorted(str(name) for name in failed if name not in tests.ids)
    detail = f"{len(ok)} of {total} hidden tests passed"
    if ok == tests.ids and not outside:
        return True, detail
    reasons = [
        f"{name} ({_one_line(str(failed.get(name, 'not run')))})"
        for name in [*sorted(tests.ids - ok), *outside]
    ]
    return False, f"{detail}; not passed: `{'; '.join(reasons)}`"
