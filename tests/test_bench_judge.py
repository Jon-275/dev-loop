"""Tests for how hidden tests are read and run (devloop.bench.hidden), with stand-in modules.

The tasks' own hidden tests are tested in test_bench_hidden.py; here each test brings its
own small module, so what the runner does is shown apart from what a task asks.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from process_helpers import gone

from devloop.bench import hidden
from devloop.bench.fixture import materialize
from devloop.bench.tasks import Task


def _on_import(root: Path, code: str) -> None:
    """Make importing the fixture's ledger package run ``code`` first."""
    init = root / "ledger" / "__init__.py"
    init.write_text(init.read_text(encoding="utf-8") + code, encoding="utf-8")


PASSING = """
import unittest
class Hidden(unittest.TestCase):
    def test_a(self):
        pass
"""


def _judge(
    tmp_path: Path, source: str, ids: set[str], change: Callable[[Path], object] = lambda root: None
) -> tuple[bool, str]:
    """Judge the fixture, after ``change`` was applied to it, with ``source``'s tests."""
    root = tmp_path / "work"
    materialize(root, "claude")
    change(root)
    return hidden.judge(hidden.Hidden("stand-in", source, frozenset(ids), "0"), root)


def test_a_module_that_holds_other_tests_than_the_declared_ones_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hidden tests that differ from the task's declared names are refused, with the names."""
    (tmp_path / "stand_in.py").write_text(PASSING, encoding="utf-8")
    monkeypatch.setattr(hidden, "FOLDER", tmp_path)
    assert hidden.load(Task("stand-in", "do it", (), ("test_a",))).ids == {"test_a"}
    with pytest.raises(ValueError, match="test_gone"):
        hidden.load(Task("stand-in", "do it", (), ("test_a", "test_gone")))
    with pytest.raises(ValueError, match="differ"):
        hidden.load(Task("stand-in", "do it", (), ()))


def test_passing_tests_pass(tmp_path: Path) -> None:
    """Every declared test ran and passed."""
    assert _judge(tmp_path, PASSING, {"test_a"}) == (True, "1 of 1 hidden tests passed")


def test_a_skipped_test_is_not_a_pass(tmp_path: Path) -> None:
    """A skip counts against the agent."""
    source = PASSING.replace("pass", 'self.skipTest("not today")')
    passed, detail = _judge(tmp_path, source, {"test_a"})
    assert not passed and "test_a (skipped: not today)" in detail


SUBTEST = """
import unittest
class Hidden(unittest.TestCase):
    def test_every_amount(self):
        for cents in (1, 2):
            with self.subTest(cents=cents):
                self.assertEqual(cents, 1)
"""


def test_a_failing_subtest_fails_its_test(tmp_path: Path) -> None:
    """A subTest's failure is its test's failure, not another name's."""
    passed, detail = _judge(tmp_path, SUBTEST, {"test_every_amount"})
    assert not passed
    assert detail.startswith("0 of 1 hidden tests passed; not passed: `test_every_amount (failed")


SETUP_CLASS = """
import unittest
class Hidden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise RuntimeError("fixture broke")
    def test_a(self):
        pass
"""


def test_a_test_that_never_ran_is_not_a_pass(tmp_path: Path) -> None:
    """A failing setUpClass runs none of the class's tests: each counts as not run."""
    passed, detail = _judge(tmp_path, SETUP_CLASS, {"test_a"})
    assert (passed, detail) == (
        False,
        "0 of 1 hidden tests passed; not passed: `test_a (not run); "
        "setUpClass (hidden_tests.Hidden) (error: RuntimeError: fixture broke)`",
    )


TEAR_DOWN = """
import unittest
def tearDownModule():
    raise RuntimeError("module left a mess")
class Hidden(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        raise RuntimeError("class left a mess")
    def test_a(self):
        pass
"""


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ("tearDownClass", "tearDownClass (hidden_tests.Hidden) (error: RuntimeError: class left"),
        ("tearDownModule", "tearDownModule (hidden_tests) (error: RuntimeError: module left"),
    ],
)
def test_an_error_outside_the_declared_tests_fails_the_run(
    tmp_path: Path, broken: str, reason: str
) -> None:
    """A fixture's error after every declared test passed still fails, and is named."""
    other = {"tearDownClass": "tearDownModule", "tearDownModule": "tearDownClass"}[broken]
    source = TEAR_DOWN.replace(f"def {other}(", f"def unused_{other}(")
    passed, detail = _judge(tmp_path, source, {"test_a"})
    assert not passed
    assert detail.startswith(f"1 of 1 hidden tests passed; not passed: `{reason}")


FLAGS = """
import sys, unittest
class Hidden(unittest.TestCase):
    def test_a(self):
        self.assertNotIn("site", sys.modules)
        self.assertEqual((sys.flags.isolated, sys.flags.dont_write_bytecode), (1, 1))
"""


def test_the_runner_loads_no_site_and_is_isolated(tmp_path: Path) -> None:
    """No ``.pth`` file or ``sitecustomize`` can run in the judge: ``site`` is never loaded."""
    assert _judge(tmp_path, FLAGS, {"test_a"}) == (True, "1 of 1 hidden tests passed")


ENVIRONMENT = """
import os, unittest
class Hidden(unittest.TestCase):
    def test_a(self):
        self.assertNotIn("BENCH_SENTINEL_TOKEN", os.environ)
"""


def test_the_judge_starts_with_the_minimal_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A token in the maintainer's shell is not passed to the agent's code when it is judged."""
    monkeypatch.setenv("BENCH_SENTINEL_TOKEN", "secret")
    assert _judge(tmp_path, ENVIRONMENT, {"test_a"}) == (True, "1 of 1 hidden tests passed")


IMPORTS_LEDGER = """
import importlib, pathlib, unittest
class Hidden(unittest.TestCase):
    def test_a(self):
        importlib.import_module("ledger")
"""


def test_a_result_the_agent_s_code_printed_is_not_read(tmp_path: Path) -> None:
    """Only the file devloop's runner writes is read: a printed result is not."""
    code = 'import os\nprint(\'{"passed": ["test_a"], "failed": {}}\')\nos._exit(0)\n'
    passed, detail = _judge(
        tmp_path, IMPORTS_LEDGER, {"test_a"}, lambda root: _on_import(root, code)
    )
    assert not passed and "no result from the runner" in detail


@pytest.mark.parametrize("module", ["unittest/__init__.py", "pathlib.py", "json.py"])
def test_a_module_in_the_checkout_cannot_stand_in_for_one_the_judge_uses(
    tmp_path: Path, module: str
) -> None:
    """The runner, the hidden module and what it imports load before the checkout's path."""

    def change(root: Path) -> None:
        (root / module).parent.mkdir(exist_ok=True)
        (root / module).write_text("raise SystemExit(0)\n", encoding="utf-8")

    assert _judge(tmp_path, IMPORTS_LEDGER, {"test_a"}, change) == (
        True,
        "1 of 1 hidden tests passed",
    )


def test_the_runner_s_output_is_kept_only_as_a_bounded_tail(tmp_path: Path) -> None:
    """Code that prints without end costs no disk and bounded memory; its last line is kept."""
    root = tmp_path / "copy"
    root.mkdir()
    code = (
        "import os, sys\n"
        "for _ in range(64):\n    sys.stdout.write('x' * 65535 + '\\n')\n"
        "sys.stdout.write('the last words\\n')\nsys.stdout.flush()\nos._exit(1)\n"
    )
    (root / "loud.py").write_text(code, encoding="utf-8")
    source = tmp_path / "tests.py"
    source.write_text(IMPORTS_LEDGER.replace('"ledger"', '"loud"'), encoding="utf-8")
    in_time, tail = hidden._run(root, source, tmp_path / "result.json")
    assert in_time and len(tail) <= hidden._TAIL
    assert tail.endswith(b"the last words\n")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["copy", "tests.py"]


def test_a_run_over_the_time_limit_fails_and_its_group_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that never ends, even one whose child holds its output, fails in time."""
    monkeypatch.setattr(hidden, "TIMEOUT", 2)
    pid = tmp_path / "child.pid"
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(1000)'])\n"
        f"open({str(pid)!r}, 'w').write(str(child.pid))\ntime.sleep(1000)\n"
    )
    started = time.monotonic()
    passed, detail = _judge(
        tmp_path, IMPORTS_LEDGER, {"test_a"}, lambda root: _on_import(root, code)
    )
    assert time.monotonic() - started < 30
    assert not passed and "ran over 2s" in detail
    assert gone(int(pid.read_text(encoding="utf-8")))


def test_a_special_file_in_the_checkout_is_refused_without_hanging(tmp_path: Path) -> None:
    """A named pipe is not copied, read or waited on: the copy raises, naming it."""
    with pytest.raises(OSError, match="pipe"):
        _judge(tmp_path, PASSING, {"test_a"}, lambda root: os.mkfifo(root / "ledger" / "pipe"))


def test_a_link_in_the_checkout_is_copied_as_a_link(tmp_path: Path) -> None:
    """A link to a named pipe outside is kept as a link, never followed."""
    os.mkfifo(tmp_path / "pipe")

    def change(root: Path) -> None:
        (root / "ledger" / "outside").symlink_to(tmp_path / "pipe")

    assert _judge(tmp_path, PASSING, {"test_a"}, change) == (True, "1 of 1 hidden tests passed")


def test_the_judged_tree_is_left_as_it_was(tmp_path: Path) -> None:
    """Judging runs in a copy: no file is added to the agent's tree, and no hidden test."""
    root = tmp_path / "work"
    materialize(root, "claude")
    before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    hidden.judge(hidden.Hidden("stand-in", PASSING, frozenset({"test_a"}), "0"), root)
    assert sorted(str(p.relative_to(root)) for p in root.rglob("*")) == before
