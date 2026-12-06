"""The release workflow: when it runs, what it runs, and the one job that can write.

The job's token can create a tag and a release, so the workflow is pinned whole: an
added step, shell line, trigger or permission fails a test. The decision itself is
``devloop release-due`` (tests/test_release.py); the shell only acts on its answer.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from runner_shell import runner_argv
from workflow_install import BUILD_HERE, ROOT

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
NOTES = '"$RUNNER_TEMP/release-notes.md"'
DUE = "steps.due.outputs.release == 'true'"
RECORD = f'devloop release-wheel --dist "$RUNNER_TEMP/dist" --notes {NOTES}'
#: The last step: download what was published, without the token, and compare.
CHECK = """set -euo pipefail
published="$RUNNER_TEMP/published.whl"
url="https://github.com/${GITHUB_REPOSITORY}/releases/download/${TAG}/${NAME}"
if ! curl -q --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \\
  --max-redirs 3 --retry 5 --retry-delay 5 --retry-all-errors --connect-timeout 10 \\
  --max-time 120 --output "$published" -- "$url"
then
  echo "::error title=Release::the release was created, but its wheel \
could not be downloaded from ${url}; check the release by hand"
  exit 1
fi
if ! read -r actual _ < <(sha256sum "$published")
then
  actual=""
fi
if [ "$actual" != "$SHA256" ]
then
  echo "::error title=Release::the wheel published at ${url} \
is not the file this job built (sha256 ${SHA256}, published ${actual:-unknown}); \
check the release by hand"
  exit 1
fi
"""
JOB = {
    "name": "Tag and publish a new version",
    "runs-on": "ubuntu-24.04",
    "timeout-minutes": 10,
    "permissions": {"contents": "write"},
    "steps": [
        {
            "name": (
                "Check out this commit and its parent (the version is compared with the parent's)"
            ),
            "uses": "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            "with": {"fetch-depth": 2, "persist-credentials": False},
        },
        {
            "uses": "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d",
            "with": {"version": "0.13.7", "python-version": "3.12.14", "enable-cache": False},
        },
        {"name": "Build the wheel of this commit and install devloop from it", "run": BUILD_HERE},
        {
            "name": "Decide whether this commit is a release",
            "id": "due",
            "run": f"devloop release-due --output {NOTES}",
        },
        {
            "name": "Record the wheel (its SHA-256 and its pin line, added to the notes)",
            "id": "wheel",
            "if": DUE,
            "run": RECORD,
        },
        {
            "name": "Create the tag and publish the release with its wheel",
            "if": DUE,
            "env": {
                "GH_TOKEN": "${{ github.token }}",
                "TAG": "${{ steps.due.outputs.tag }}",
                "WHEEL": "${{ steps.wheel.outputs.wheel }}",
            },
            "run": (
                'gh release create "$TAG" --repo "$GITHUB_REPOSITORY" --target "$GITHUB_SHA" '
                f'--title "$TAG" --notes-file {NOTES} "$WHEEL"'
            ),
        },
        {
            "name": "Check the published wheel is the file that was recorded",
            "if": DUE,
            "env": {
                "TAG": "${{ steps.due.outputs.tag }}",
                "NAME": "${{ steps.wheel.outputs.name }}",
                "SHA256": "${{ steps.wheel.outputs.sha256 }}",
            },
            "run": CHECK,
        },
    ],
}


def _load(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return data


def test_the_release_workflow_is_exactly_this() -> None:
    """Runs on a push to main only, read-only by default, with the one job pinned whole."""
    workflow = _load("release.yml")
    # YAML 1.1 reads the key ``on`` as the boolean true.
    assert workflow == {
        "name": "Release",
        True: {"push": {"branches": ["main"]}},
        "permissions": {"contents": "read"},
        "jobs": {"release": JOB},
    }


def test_one_step_holds_the_token_and_every_step_after_the_decision_waits_for_it() -> None:
    steps = _load("release.yml")["jobs"]["release"]["steps"]
    holders = [i for i, step in enumerate(steps) if "github.token" in str(step)]
    assert holders == [len(steps) - 2] and "secrets." not in str(steps)
    assert [step.get("if") for step in steps] == [None] * 4 + [DUE] * 3
    assert not any("continue-on-error" in step for step in steps)


def test_the_release_is_created_on_the_pushed_commit_with_no_flag_that_moves_a_tag() -> None:
    command = _load("release.yml")["jobs"]["release"]["steps"][-2]["run"].split()
    assert command[:4] == ["gh", "release", "create", '"$TAG"']
    assert command[command.index("--target") + 1] == '"$GITHUB_SHA"'
    flags = {word for word in command if word.startswith("-")}
    assert flags == {"--repo", "--target", "--title", "--notes-file"}
    # The wheel goes up in the same command, so the release is published with it or not at all.
    assert command[-1] == '"$WHEEL"' and command[-3] == "--notes-file"


def test_the_wheel_recorded_is_the_one_built_and_uploaded() -> None:
    """One folder from build to upload: the record step reads it and names the file."""
    steps = _load("release.yml")["jobs"]["release"]["steps"]
    assert '--out-dir "$RUNNER_TEMP/dist"' in steps[2]["run"]
    assert '--dist "$RUNNER_TEMP/dist"' in steps[4]["run"]
    assert steps[5]["env"]["WHEEL"] == "${{ steps.wheel.outputs.wheel }}"


def test_no_other_workflow_can_write_contents_or_creates_a_release() -> None:
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name == "release.yml":
            continue
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        for name, job in data["jobs"].items():
            assert job.get("permissions", {}).get("contents", "read") == "read", (path.name, name)
        assert "gh release" not in text and "git/refs" not in text and "git tag" not in text, path


needs_tools = pytest.mark.skipif(
    not os.environ.get("CI") and not all(map(shutil.which, ("uv", "bash", "sha256sum"))),
    reason="needs uv, bash and sha256sum",
)


#: The release job's steps the tests run, by name.
BUILD_STEP = "Build the wheel of this commit and install devloop from it"
RECORD_STEP = "Record the wheel (its SHA-256 and its pin line, added to the notes)"
CHECK_STEP = "Check the published wheel is the file that was recorded"


def _bash(
    step: str, script: str, env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    """Run the release job's step ``step`` (its text is ``script``) as the runner does.

    Only ``env`` and the tools it needs are given.
    """
    tools = {str(Path(shutil.which(name) or "/missing").parent) for name in ("uv", "sha256sum")}
    path = os.pathsep.join([env.get("PATH", ""), *sorted(tools), "/usr/bin", "/bin"])
    return subprocess.run(
        runner_argv("release.yml", "release", step, script),
        env=env | {"PATH": path},
        cwd=cwd,
        capture_output=True,
        text=True,
    )


@needs_tools
def test_the_build_step_leaves_one_wheel_and_the_record_is_of_that_file(tmp_path: Path) -> None:
    """End to end, as the job runs it: build, install from the wheel, record, then compare."""
    temp = tmp_path / "runner"
    temp.mkdir()
    env = {"RUNNER_TEMP": str(temp), "HOME": str(tmp_path), "UV_PYTHON": sys.executable}
    env |= {"UV_TOOL_DIR": str(tmp_path / "tools"), "UV_TOOL_BIN_DIR": str(tmp_path / "bin")}
    built = _bash(
        "Build the wheel of this commit and install devloop from it", BUILD_HERE, env, ROOT
    )
    assert built.returncode == 0, built.stderr
    (wheel,) = (temp / "dist").glob("*.whl")
    (temp / "release-notes.md").write_text("### Fixed\n\n- A fix.\n")
    env |= {"PATH": str(tmp_path / "bin"), "GITHUB_OUTPUT": str(tmp_path / "out")}
    recorded = _bash(
        "Record the wheel (its SHA-256 and its pin line, added to the notes)", RECORD, env, ROOT
    )  # the devloop the build step installed
    assert recorded.returncode == 0, recorded.stderr
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    outputs = dict(line.split("=", 1) for line in (tmp_path / "out").read_text().splitlines())
    assert outputs == {"wheel": str(wheel), "sha256": digest, "name": wheel.name}
    notes = (temp / "release-notes.md").read_text()
    assert notes.endswith(f"    dev-loop=={wheel.name.split('-')[1]} --hash=sha256:{digest}\n")


@needs_tools
@pytest.mark.parametrize(
    ("served", "code", "said"),
    [
        ("same", 0, ""),
        ("other", 1, "is not the file this job built"),
        ("none", 1, "its wheel could not be downloaded"),
        # curl said yes and left no file: a hash that cannot be computed is not a match.
        ("silent", 1, "published unknown"),
    ],
)
def test_the_last_step_fails_when_what_was_published_is_not_what_was_built(
    tmp_path: Path, served: str, code: int, said: str
) -> None:
    (tmp_path / "same").write_bytes(b"wheel")
    (tmp_path / "other").write_bytes(b"another")
    fake = tmp_path / "fakes" / "curl"
    fake.parent.mkdir()
    fake.write_text(
        '#!/bin/bash\nprintf "%s\\n" "${@: -1}" > "$SEEN"\n'
        '[ "${SERVED##*/}" != silent ] || exit 0\n'
        '[ -f "$SERVED" ] || exit 22\n'
        'while [ "$1" != "--output" ]; do shift; done\ncp "$SERVED" "$2"\n'
    )
    fake.chmod(0o755)
    env = {"PATH": str(fake.parent), "RUNNER_TEMP": str(tmp_path), "SEEN": str(tmp_path / "url")}
    env |= {"SERVED": str(tmp_path / served), "GITHUB_REPOSITORY": "o/r", "TAG": "v1.4.0"}
    env |= {"NAME": "w.whl", "SHA256": hashlib.sha256(b"wheel").hexdigest()}
    done = _bash(CHECK_STEP, CHECK, env, tmp_path)
    assert done.returncode == code, done.stdout + done.stderr
    assert said in done.stdout and (code == 1) == ("::error title=Release::" in done.stdout)
    assert (
        tmp_path / "url"
    ).read_text() == "https://github.com/o/r/releases/download/v1.4.0/w.whl\n"
