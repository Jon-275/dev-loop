"""The workflow-step tests run each step in the shell GitHub's runner uses for it.

Invariants.

1. A step with no shell set anywhere runs as ``bash -e``: no ``pipefail``, no ``-u``.
   So a step whose pipe hides a failure exits 0 in the tests, as on the runner, and a
   test that expects the failure fails.
2. The shell is the step's, else the job's default, else the workflow's default.
3. An unknown or custom shell, a missing or repeated step, a ``set -`` line the step
   does not hold, or a working directory the test does not name: the helper refuses.
4. No test outside the helper spells its own shell command line, except the files
   named in EXEMPT, each with its reason and still in use.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import SHELLS, UNSET, WORKFLOWS, runner_argv, shell_of

TESTS = Path(__file__).resolve().parent
#: Shell command lines a test may spell itself, because they run no workflow step.
EXEMPT = {
    "runner_shell.py": "the helper itself",
    "test_runner_shell.py": "spells GitHub's table, to check the helper against it",
    "test_run_box.py": "runs sh inside the sandbox it tests, not a workflow step",
    "test_sync_permissions.py": "runs the Claude hook command as Claude Code does (/bin/sh -c)",
}
SHELL_WORDS = {"bash", "sh", "/bin/bash", "/bin/sh", "/usr/bin/bash", "/usr/bin/sh"}


def _plant(root: Path, run: str, **keys: dict[str, Any]) -> None:
    """Write ``planted.yml`` in ``root``: one job, one step ``Planted`` running ``run``.

    ``keys`` may hold ``step``, ``job`` and ``flow``: extra keys for each level.
    """
    step = {"name": "Planted", "run": run, **keys.get("step", {})}
    job = {"runs-on": "ubuntu-24.04", "steps": [step], **keys.get("job", {})}
    flow = {"on": "push", "jobs": {"job": job}, **keys.get("flow", {})}
    (root / "planted.yml").write_text(yaml.safe_dump(flow), encoding="utf-8")


def _shell(name: str) -> dict[str, Any]:
    """Return a ``defaults`` block that sets the shell ``name``."""
    return {"defaults": {"run": {"shell": name}}}


def _run_planted(root: Path) -> subprocess.CompletedProcess[str]:
    """Run the planted step with a ``failing`` command on PATH that exits 1."""
    tools = root / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "failing").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (tools / "failing").chmod(0o755)
    env = {"PATH": f"{tools}:/usr/bin:/bin"}
    argv = runner_argv("planted.yml", "job", "Planted", root=root)
    return subprocess.run(argv, env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({}, ["bash", "-e"]),
        ({"step": {"shell": "bash"}}, ["bash", "--noprofile", "--norc", "-eo", "pipefail"]),
        ({"step": {"shell": "sh"}}, ["sh", "-e"]),
        ({"job": _shell("bash")}, ["bash", "--noprofile", "--norc", "-eo", "pipefail"]),
        ({"flow": _shell("bash")}, ["bash", "--noprofile", "--norc", "-eo", "pipefail"]),
        ({"flow": _shell("bash"), "job": _shell("sh")}, ["sh", "-e"]),
        ({"job": _shell("bash"), "step": {"shell": "sh"}}, ["sh", "-e"]),
    ],
    ids=["unset", "step", "step-sh", "job", "workflow", "job-over-workflow", "step-over-job"],
)
def test_the_shell_is_the_steps_then_the_jobs_then_the_workflows(
    tmp_path: Path, keys: dict[str, Any], expected: list[str]
) -> None:
    _plant(tmp_path, "true\n", **keys)
    assert runner_argv("planted.yml", "job", "Planted", root=tmp_path) == [
        *expected,
        "-c",
        "true\n",
    ]


def test_a_pipe_that_hides_a_failure_passes_in_the_runners_shell(tmp_path: Path) -> None:
    """The runner's ``bash -e`` without pipefail: ``sort`` decides, and the step goes on."""
    _plant(tmp_path, "failing | sort\necho went on\n")
    done = _run_planted(tmp_path)
    assert (done.returncode, done.stdout) == (0, "went on\n")
    _plant(tmp_path, "failing | sort\necho went on\n", step={"shell": "bash"})
    done = _run_planted(tmp_path)
    assert (done.returncode, done.stdout) == (1, "")


def test_an_unset_variable_is_empty_in_the_runners_shell(tmp_path: Path) -> None:
    """No ``-u`` on the runner: a step that names an unset variable reads it as empty."""
    _plant(tmp_path, 'echo "url=${NOT_SET}"\n')
    done = _run_planted(tmp_path)
    assert (done.returncode, done.stdout) == (0, "url=\n")


INNER = """
import subprocess
from pathlib import Path

from runner_shell import runner_argv

ROOT = Path({root!r})


def test_the_planted_step_fails() -> None:
    argv = runner_argv("planted.yml", "job", "Planted", root=ROOT)
    env = {{"PATH": f"{{ROOT / 'bin'}}:/usr/bin:/bin"}}
    assert subprocess.run(argv, env=env, check=False).returncode != 0
"""


@pytest.mark.parametrize(("shell", "code"), [(None, 1), ("bash", 0)], ids=["unset", "bash"])
def test_a_test_that_expects_a_planted_failing_pipe_to_fail_fails(
    tmp_path: Path, shell: str | None, code: int
) -> None:
    """A test of a step written like the harnesses: with no shell set, it must fail.

    It passes only where the step asks for ``pipefail`` itself (``shell: bash``).
    """
    _plant(tmp_path, "failing | sort\n", step={"shell": shell} if shell else {})
    _run_planted(tmp_path)  # writes the failing command
    (tmp_path / "test_planted.py").write_text(INNER.format(root=str(tmp_path)), "utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(TESTS), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTEST_ADDOPTS", None)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist"]
    command += ["-c", str(tmp_path / "pytest.ini"), "--rootdir", str(tmp_path), "test_planted.py"]
    done = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
    assert done.returncode == code, done.stdout + done.stderr
    assert ("1 failed" if code else "1 passed") in done.stdout


@pytest.mark.parametrize(
    ("keys", "said"),
    [
        ({"step": {"shell": "pwsh"}}, "a shell the tests do not know: 'pwsh'"),
        ({"job": _shell("bash -euo pipefail {0}")}, "a custom shell the tests do not know"),
    ],
)
def test_a_shell_the_helper_does_not_know_is_refused(
    tmp_path: Path, keys: dict[str, Any], said: str
) -> None:
    _plant(tmp_path, "true\n", **keys)
    with pytest.raises(ValueError, match=said):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)


def test_a_missing_or_repeated_step_is_refused(tmp_path: Path) -> None:
    _plant(tmp_path, "true\n")
    with pytest.raises(LookupError, match="0 steps called 'Other'"):
        runner_argv("planted.yml", "job", "Other", root=tmp_path)
    step = {"name": "Planted", "run": "true\n"}
    flow = {"on": "push", "jobs": {"job": {"runs-on": "x", "steps": [step, step]}}}
    (tmp_path / "planted.yml").write_text(yaml.safe_dump(flow), encoding="utf-8")
    with pytest.raises(LookupError, match="2 steps called 'Planted'"):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)


def test_a_step_is_found_by_its_id_too(tmp_path: Path) -> None:
    _plant(tmp_path, "true\n", step={"id": "it"})
    assert runner_argv("planted.yml", "job", "it", root=tmp_path)[-1] == "true\n"


def test_the_test_may_change_the_text_but_not_add_flags(tmp_path: Path) -> None:
    _plant(tmp_path, "set -e\ntrue\n")
    argv = runner_argv("planted.yml", "job", "Planted", "set -e\nfalse\n", root=tmp_path)
    assert argv == ["bash", "-e", "-c", "set -e\nfalse\n"]
    with pytest.raises(ValueError, match="the test adds 'set -o pipefail'"):
        runner_argv("planted.yml", "job", "Planted", "set -o pipefail\ntrue\n", root=tmp_path)


def test_a_working_directory_must_be_named_by_the_test(tmp_path: Path) -> None:
    _plant(tmp_path, "true\n", step={"working-directory": "pr"})
    with pytest.raises(ValueError, match="runs in 'pr', the test says None"):
        runner_argv("planted.yml", "job", "Planted", root=tmp_path)
    assert runner_argv("planted.yml", "job", "Planted", working_directory="pr", root=tmp_path)
    _plant(tmp_path, "true\n")
    with pytest.raises(ValueError, match="runs in None, the test says 'pr'"):
        runner_argv("planted.yml", "job", "Planted", working_directory="pr", root=tmp_path)


def test_no_shared_workflow_sets_a_shell_today() -> None:
    """A fact about today, so a step that sets one is a choice made here, with its tests."""
    chosen = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for name, job in flow["jobs"].items():
            for step in job.get("steps", []):
                if "run" in step and shell_of(flow, job, step) != UNSET:
                    chosen.append((path.name, name, step.get("name")))
    assert chosen == [] and set(SHELLS) == {"bash", "sh"}


def _own_shells(path: Path) -> int:
    """Count the list or tuple literals in ``path`` that spell a shell and a flag."""
    found = 0
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, (ast.List, ast.Tuple)) or not node.elts:
            continue
        words = [e.value for e in node.elts if isinstance(e, ast.Constant)]
        if (
            words[:1]
            and words[0] in SHELL_WORDS
            and any(isinstance(w, str) and w.startswith("-") for w in words[1:])
        ):
            found += 1
    return found


def test_no_test_spells_its_own_shell_for_a_workflow_step() -> None:
    """Every harness takes its command line from runner_argv; the exemptions are named."""
    found = {
        str(path.relative_to(TESTS)): count
        for path in sorted(TESTS.rglob("*.py"))
        if (count := _own_shells(path))
    }
    exempt = {name: count for name, count in found.items() if name in EXEMPT}
    assert {name: n for name, n in found.items() if name not in EXEMPT} == {}
    assert set(exempt) == set(EXEMPT), "an exemption no longer used: remove it"
    print(f"{len(exempt)} files exempt: " + ", ".join(f"{k} ({v})" for k, v in exempt.items()))
