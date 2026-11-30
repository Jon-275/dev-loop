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
from workflow_install import FLAGS, INSTALL, PIN, ROOT, WRITE

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
#: Any command that can install or build a package. A step that runs one is either a
#: build step (below) or named in ``NOT_BUILDS`` with the reason.
INSTALLS = re.compile(r"(?<![\w./-])(uvx?|pipx?|pip3)(?![\w.-])")
#: uv commands that install or build nothing.
HARMLESS = re.compile(r"\buv venv\b")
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


def _commands(run: str) -> list[str]:
    """Return the lines of ``run`` that run an installer, continuations joined."""
    lines = run.replace("\\\n", " ").splitlines()
    return [line for line in lines if INSTALLS.search(line) and not HARMLESS.search(line)]


def _build_steps() -> list[tuple[str, str]]:
    """Return (place, run text) for every step that runs an installer and is not exempt."""
    found = []
    for name, step in _steps():
        run = str(step.get("run", ""))
        if _commands(run) and (name, run.strip()) not in NOT_BUILDS:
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


def test_every_step_that_installs_anything_builds_under_the_committed_tools() -> None:
    """Each writes the committed text itself and gives every installer command both flags."""
    steps = _build_steps()
    wrong = []
    for place, run in steps:
        commands = _commands(run.removeprefix(WRITE))
        good = (
            run.startswith(WRITE)
            and commands
            and all(FLAGS in line and line.lstrip().startswith("uv") for line in commands)
            and not re.search(r"GITHUB_ENV|\|\||\bif\b|\bexport\b|constraints=", run[len(WRITE) :])
        )
        if not good:
            wrong.append(place)
    assert wrong == []  # every step that differs is named
    assert len(steps) == 18  # a new install site is added here on purpose
    assert len([run for _, run in steps if run == INSTALL]) == 15
    replay = next(run for place, run in steps if place.startswith("replay.yml"))
    assert replay == (
        f"{WRITE}uv venv -q venv\n"
        f"uv pip install -q --python venv {FLAGS} ./devloop \\\n"
        '  "google-genai>=1.50,<2" "openai>=1.50,<2" "requests>=2.31,<3"\n'
    )


def test_a_step_that_installs_some_other_way_is_seen() -> None:
    """Whatever the spelling: another uv subcommand, pip, a continuation line."""
    for run in [
        'uv tool run --from "$DEVLOOP" devloop --version',
        'uv run --no-project --with "$DEVLOOP" devloop',
        'pip3 install "$DEVLOOP"',
        'python -m pip install "$DEVLOOP"',
        'uv tool \\\n  install "$DEVLOOP"',
        "pipx install dev-loop",
        "uv sync",
    ]:
        assert _commands(run), run
    assert not _commands("uv venv -q venv\n.venv/bin/python -m pytest\necho uv.lock pip.conf")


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
    for path in WORKFLOWS:
        (flows / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    new = PIN.replace("hatchling==1.33.0", "hatchling==9.9.9")
    changed = renew.replace_copies(PIN, new, tmp_path)
    assert len(changed) == 13 and "ci.yml" not in changed
    for path in WORKFLOWS:
        before, after = path.read_text(encoding="utf-8"), (flows / path.name).read_text()
        assert after == before.replace("hatchling==1.33.0", "hatchling==9.9.9")
    assert sum((flows / p.name).read_text().count("hatchling==9.9.9") for p in WORKFLOWS) == 18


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
    subprocess.run(["bash", "-euo", "pipefail", "-c", INSTALL], env=env, check=True)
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
