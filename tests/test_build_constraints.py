"""devloop is built only with build tools fixed by version and hash.

Invariants. One committed file, ``build-constraints.txt``, lists the build backend and
everything it needs, each at one version with one wheel hash. Every workflow step that
builds devloop writes its own copy to ``$RUNNER_TEMP`` and builds under it with hashes
required, so a tool that is not listed, or whose file changed, fails the build. No
step falls back to an unconstrained build.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv
from workflow_install import (
    BUILD_HERE,
    DRIFT_CHECK,
    FLAGS,
    INSTALL,
    INSTALL_KEYED,
    PIN,
    REPLAY,
    ROOT,
    WHEEL_ONLY,
    WRITE,
)

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
#: A command that can install or build a package, however it is spelled: by a path
#: (``v/bin/pip``), with a version (``pip3.12``), as a module (``python -m pip``). A step
#: whose ``run`` names one must be, word for word, one of ``BUILD_STEPS`` or
#: ``NOT_BUILDS``. A name is all this can see: a step that assembles the name at run time,
#: or a ``uses:`` action that installs, is for review to catch.
INSTALLS = re.compile(
    r"(?<![\w.-])(uvx?|pipx?|pip[\d.]+|poetry|pdm|hatch|conda|easy_install)(?![\w-])"
    r"|-m ?(pip|build|ensurepip)\b|\bsetup\.py\b"
)
#: File names that only look like one.
NOT_COMMANDS = re.compile(r"\b(uv\.lock|uv\.toml|pip\.conf)\b")
#: The only texts a step that names an installer may have.
BUILD_STEPS = {INSTALL: 20, INSTALL_KEYED: 2, BUILD_HERE: 1, DRIFT_CHECK: 1, REPLAY: 1}
#: Steps that run an installer without the constraints, each with why that is accepted.
NOT_BUILDS = {
    # dev-loop's own CI: no secret, a read-only token, and it runs the pull request's
    # own code anyway. docs/security.md names it under "What is not pinned".
    ("ci.yml", "uv sync --locked"),
}
LINE = re.compile(r"([a-z0-9-]+)==(\d[0-9.]*) --hash=sha256:[0-9a-f]{64}")
UV_PIN = "0.13.7"
in_ci = bool(os.environ.get("CI"))
#: Skipped only off CI: in CI a missing uv is a failure (the first test below).
needs_uv = pytest.mark.skipif(
    shutil.which("uv") is None and not in_ci, reason="needs uv to build devloop"
)


def _steps() -> list[tuple[str, dict[str, Any]]]:
    """Return (workflow file, step) for every step of every workflow."""
    found = []
    for path in WORKFLOWS:
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        found += [(path.name, step) for job in jobs.values() for step in job.get("steps", [])]
    return found


def _installs(run: str) -> bool:
    """Return whether ``run`` names a command that can install or build a package."""
    return bool(INSTALLS.search(NOT_COMMANDS.sub("", run.replace("\\\n", " "))))


def _build_steps() -> list[tuple[str, str]]:
    """Return (place, run text) for every step that names an installer and is not exempt."""
    found = []
    for name, step in _steps():
        run = str(step.get("run", ""))
        if _installs(run) and (name, run.strip()) not in NOT_BUILDS:
            found.append((f"{name}: {step.get('name', run.splitlines()[0])}", run))
    return found


def test_in_ci_the_builds_are_proved_with_the_uv_the_workflows_pin() -> None:
    """The hash check is a preview feature of that uv, so CI must run it, not skip it."""
    setups = [
        (name, dict(step.get("with") or {}))
        for name, step in _steps()
        if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert {settings.get("version") for _, settings in setups} == {UV_PIN}
    assert "ci.yml" in {name for name, _ in setups}
    if in_ci:
        version = subprocess.run(["uv", "--version"], capture_output=True, text=True, check=True)
        assert version.stdout.split()[1] == UV_PIN


def test_every_step_that_names_an_installer_is_one_of_the_known_steps() -> None:
    """Word for word: so no other flag, no second command and no fallback can ride along."""
    steps = _build_steps()
    assert [place for place, run in steps if run not in BUILD_STEPS] == []  # each is named
    counts = {text: sum(run == text for _, run in steps) for text in BUILD_STEPS}
    assert counts == BUILD_STEPS  # a new install site is added here on purpose
    for text in BUILD_STEPS:
        commands = [line for line in text.removeprefix(WRITE).splitlines() if _installs(line)]
        assert text.startswith(WRITE) and FLAGS in "".join(commands) and commands
        if text in (INSTALL_KEYED, BUILD_HERE):
            # Each command builds under the hashed tools, or installs a file and builds nothing.
            assert all(FLAGS in line or WHEEL_ONLY in line for line in commands)
        assert "--no-require-build-hashes" not in text and "|" not in text and ";" not in text


def test_a_step_that_installs_some_other_way_is_seen() -> None:
    """Whatever the spelling: another uv subcommand, pip by any name, a path, a module."""
    for run in [
        'uv tool run --from "$DEVLOOP" devloop --version',
        'uv run --no-project --with "$DEVLOOP" devloop',
        'pip3 install "$DEVLOOP"',
        'pip3.12 install "$DEVLOOP"',
        'python -m pip install "$DEVLOOP"',
        'python3 -mpip install "$DEVLOOP"',
        "python3 -m build .",
        'v/bin/pip install "$DEVLOOP"',
        '"$HOME/.local/bin/uv" tool install "$DEVLOOP"',
        '/opt/hostedtoolcache/uv/0.13.7/x86_64/uv tool install "$DEVLOOP"',
        'uv tool \\\n  install "$DEVLOOP"',
        "true && uvx --from x devloop",
        "pipx install dev-loop",
        "poetry install",
        "uv sync",
    ]:
        assert _installs(run), run
    for run in ["echo uv.lock pip.conf uv.toml", ".venv/bin/python -m pytest", "devloop doctor"]:
        assert not _installs(run), run


def test_no_workflow_sets_a_variable_that_steers_the_installer() -> None:
    """``UV_*`` and ``PIP_*`` can name another index or config file: none is set anywhere."""
    for path in WORKFLOWS:
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        envs = [flow.get("env") or {}]
        for job in flow["jobs"].values():
            envs.append(job.get("env") or {})
            envs += [step.get("env") or {} for step in job.get("steps", [])]
        names = {name for env in envs for name in env}
        assert not {n for n in names if n.startswith(("UV_", "PIP_"))}, path.name
        assert "GITHUB_ENV" not in "".join(run for _, run in _build_steps())
    for name, step in _steps():
        # Not through $GITHUB_ENV from another step either, and no installer as a shell.
        assert not re.search(r"\b(UV|PIP)_[A-Z]", str(step.get("run", ""))), name
        assert not _installs(str(step.get("shell", ""))), name


def test_no_job_that_installs_devloop_reuses_a_cache() -> None:
    """A wheel in the cache is used as it is: no build, so no check of the build tools."""
    for path in WORKFLOWS:
        if path.name == "ci.yml":
            continue  # NOT_BUILDS
        for name, job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                    assert step["with"]["enable-cache"] is False, f"{path.name}: {name}"


def test_the_renewal_script_updates_every_copy(tmp_path: Path) -> None:
    """Whatever the indentation of the step, and nothing else in the file."""
    spec = importlib.util.spec_from_file_location(
        "renew", ROOT / "scripts/renew_build_constraints.py"
    )
    assert spec and spec.loader
    renew = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(renew)
    flows = tmp_path / ".github" / "workflows"
    flows.mkdir(parents=True)
    deep = "".join(f"            {line}\n" for line in PIN.splitlines())
    (flows / "deeper.yml").write_text(f"x:\n{deep}        y: 1\n")
    for path in WORKFLOWS:
        (flows / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    new = PIN.replace("hatchling==1.33.0", "hatchling==9.9.9")
    changed = renew.replace_copies(PIN, new, tmp_path)
    assert len(changed) == 20 and "ci.yml" not in changed
    assert "            hatchling==9.9.9 " in (flows / "deeper.yml").read_text()
    for path in WORKFLOWS:
        before, after = path.read_text(encoding="utf-8"), (flows / path.name).read_text()
        assert after == before.replace("hatchling==1.33.0", "hatchling==9.9.9")
    assert sum((flows / p.name).read_text().count("hatchling==9.9.9") for p in WORKFLOWS) == 25
    assert renew.stale_copies(new, tmp_path) == []
    gate = flows / "gate.yml"
    gate.write_text(gate.read_text().replace("pluggy==", "pluggy== "))
    assert renew.stale_copies(new, tmp_path) == ["gate.yml"]  # a copy left behind is named


def test_the_tools_are_exact_hashed_and_inside_the_range_pyproject_asks_for() -> None:
    lines = PIN.splitlines()
    assert PIN.endswith("\n") and all(LINE.fullmatch(line) for line in lines)
    versions = dict(LINE.findall(PIN))
    assert sorted(versions) == list(versions) and len(versions) == len(lines)
    requires = tomllib.loads((ROOT / "pyproject.toml").read_text())["build-system"]["requires"]
    assert requires == ["hatchling>=1.27"]  # a range: the exact version lives in one file only
    assert tuple(int(n) for n in versions["hatchling"].split(".")) >= (1, 27)


def test_the_step_writes_the_file_and_passes_it_to_uv(tmp_path: Path) -> None:
    """Run the step's shell with a fake uv: the file is the committed one, the flags are there."""
    fake = tmp_path / "bin" / "uv"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$RUNNER_TEMP/argv"\n')
    fake.chmod(0o755)
    env = {"PATH": f"{fake.parent}:/usr/bin:/bin", "RUNNER_TEMP": str(tmp_path), "DEVLOOP": "x y"}
    subprocess.run(runner_argv("base.yml", "base", "Install devloop", INSTALL), env=env, check=True)
    written = tmp_path / "devloop-build-constraints.txt"
    assert written.read_text() == PIN
    assert (tmp_path / "argv").read_text().splitlines() == [
        "tool",
        "install",
        "--build-constraints",
        str(written),
        "--require-build-hashes",
        "x y",
    ]


def _install(tmp_path: Path, constraints: str) -> subprocess.CompletedProcess[str]:
    """Build and install this checkout under ``constraints`` with the real uv.

    Tools, cache and home are in ``tmp_path``, so the user's own are untouched and
    nothing built earlier is reused.
    """
    file = tmp_path / "constraints.txt"
    file.write_text(constraints)
    env = {
        "PATH": f"{Path(shutil.which('uv') or '').parent}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "UV_TOOL_DIR": str(tmp_path / "tools"),
        "UV_TOOL_BIN_DIR": str(tmp_path / "bin"),
        "UV_CACHE_DIR": str(tmp_path / "cache"),
    }
    env["UV_PYTHON_DOWNLOADS"] = "never"  # this interpreter, never one uv fetches
    command = ["uv", "tool", "install", "--python", sys.executable]
    command += ["--build-constraints", str(file), "--require-build-hashes", str(ROOT)]
    return subprocess.run(command, env=env, capture_output=True, text=True)


@needs_uv
def test_devloop_builds_under_the_committed_tools(tmp_path: Path) -> None:
    """The file is the whole closure: nothing the build needs is missing from it."""
    done = _install(tmp_path, PIN)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "bin" / "devloop").exists()


@needs_uv
def test_a_tool_whose_file_changed_fails_the_build(tmp_path: Path) -> None:
    line = PIN.splitlines()[0]
    wrong = line[:-1] + ("0" if line[-1] != "0" else "1")
    done = _install(tmp_path, PIN.replace(line, wrong))
    assert done.returncode != 0 and "ash mismatch" in done.stderr
    assert not (tmp_path / "bin" / "devloop").exists()


@needs_uv
@pytest.mark.parametrize("dropped", [line.split("==")[0] for line in PIN.splitlines()[1:]])
def test_a_tool_that_is_not_listed_fails_the_build(tmp_path: Path, dropped: str) -> None:
    """Hashes are required: a build tool with no line is refused, not fetched unpinned."""
    kept = "".join(line + "\n" for line in PIN.splitlines() if not line.startswith(f"{dropped}=="))
    done = _install(tmp_path, kept)
    assert done.returncode != 0 and dropped in done.stderr
    assert not (tmp_path / "bin" / "devloop").exists()
