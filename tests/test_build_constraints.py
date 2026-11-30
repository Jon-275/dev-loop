"""devloop is built only with build tools fixed by version and hash.

Invariants. One committed file, ``build-constraints.txt``, lists the build backend and
everything it needs, each at one version with one wheel hash. Every workflow step that
builds devloop writes its own copy to ``$RUNNER_TEMP`` and builds under it with hashes
required, so a tool that is not listed, or whose file changed, fails the build. No
step falls back to an unconstrained build.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml
from workflow_install import FLAGS, INSTALL, PIN, ROOT, WRITE

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
BUILDS = re.compile(r"\buv tool install\b|\buvx\b|\buv pip install\b|\buv build\b")
LINE = re.compile(r"([a-z0-9-]+)==(\d[0-9.]*) --hash=sha256:[0-9a-f]{64}")
needs_uv = pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build devloop")


def _build_steps() -> list[tuple[str, str]]:
    """Return (workflow, run text) for every step that builds or installs with uv."""
    found = []
    for path in WORKFLOWS:
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        for job in jobs.values():
            for step in job.get("steps", []):
                run = str(step.get("run", ""))
                if BUILDS.search(run):
                    found.append((path.name, run))
    return found


def test_every_step_that_builds_devloop_builds_under_the_committed_tools() -> None:
    """Each writes the committed text itself and gives every uv command both flags."""
    steps = _build_steps()
    assert len(steps) == 18  # a new install site is added here on purpose
    for name, run in steps:
        assert run.startswith(WRITE), name
        commands = [line for line in run.removeprefix(WRITE).splitlines() if BUILDS.search(line)]
        assert commands and all(FLAGS in line for line in commands), name
        assert "GITHUB_ENV" not in run and "||" not in run, name
    plain = [run for _, run in steps if run == INSTALL]
    assert len(plain) == 15


def test_no_step_installs_devloop_any_other_way() -> None:
    """No pip or pipx, and no uv build command without the flags, in any workflow file."""
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        rest = text.replace("uv pip install", "")
        assert not re.search(r"\bpipx?\s+install\b", rest), path.name
        assert text.count("--require-build-hashes") == len(BUILDS.findall(text)), path.name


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
    command = ["uv", "tool", "install", "--build-constraints", str(file), "--require-build-hashes"]
    return subprocess.run([*command, str(ROOT)], env=env, capture_output=True, text=True)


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


def test_ci_proves_the_build_with_the_uv_the_workflows_pin() -> None:
    """The hash check is a preview feature of that uv: CI's tests run it for real."""
    pinned = set()
    for path in WORKFLOWS:
        for job in yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"].values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("astral-sh/setup-uv@"):
                    pinned.add((step.get("with") or {}).get("version"))
    assert pinned == {"0.13.7"}
