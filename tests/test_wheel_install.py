"""A workflow that holds a secret installs the release's wheel only by its pinned hash.

The step under test is the one in ``review.yml`` (``settings-check.yml`` carries the same
text, tests/test_build_constraints.py). It is run here as the runner runs it, with bash,
against a wheel built from this checkout. ``curl`` is a stand-in that serves a local file,
so what these tests do not prove is the download itself: the URL and curl's flags are
pinned as text, not exercised.

Invariants:

1. From a release pin, nothing is installed unless the SHA-256 of the downloaded file is
   the one in the ``devloop`` input.
2. uv is then given only that file, with no index, no build and no network.
3. A requirement that a package index would answer is refused before anything runs.
4. ``.`` and a URL requirement are built under the hashed tools, as in every other workflow.
   The URL must be the whole input, at its start: a URL elsewhere (in a marker) would
   still let an index answer for ``dev-loop``.
5. Every refusal exits non-zero with an error that names the cause.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml
from runner_shell import runner_argv
from workflow_install import FLAGS, INSTALL_KEYED, ROOT, WHEEL_ONLY

from devloop import release

in_ci = bool(os.environ.get("CI"))
pytestmark = pytest.mark.skipif(
    not in_ci and not all(map(shutil.which, ("uv", "bash", "sha256sum"))),
    reason="needs uv, bash and sha256sum",
)
VERSION = release.project_version((ROOT / "pyproject.toml").read_text(encoding="utf-8")) or ""
NAME = release.wheel_name(VERSION)
#: A stand-in for curl: it records its arguments and serves $SERVED, or fails like a 404.
CURL = """#!/bin/bash
printf '%s\\n' "$@" > "$LOG/curl"
if [ -z "${SERVED:-}" ]; then echo "curl: (22) error: 404" >&2; exit 22; fi
while [ "$1" != "--output" ]; do shift; done
cp "$SERVED" "$2"
"""
#: A curl that reports success and writes no file.
SILENT_CURL = '#!/bin/bash\nprintf \'%s\\n\' "$@" > "$LOG/curl"\n'
#: A stand-in for uv that only records its arguments.
UV = '#!/bin/bash\nprintf \'%s\\n\' "$@" > "$LOG/uv"\n'


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build(source: Path, out: Path) -> Path:
    """Build the wheel of the tree at ``source`` under the committed build tools."""
    command = ["uv", "build", "--wheel", "-q", "--out-dir", str(out), str(source)]
    command += ["--build-constraints", str(ROOT / "build-constraints.txt")]
    env = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH"}
    subprocess.run([*command, "--require-build-hashes"], check=True, env=env)
    (wheel,) = out.glob("*.whl")
    return wheel


@pytest.fixture(scope="module")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    built = _build(ROOT, tmp_path_factory.mktemp("dist"))
    assert built.name == NAME
    return built


def _run(
    tmp_path: Path,
    devloop: str,
    served: Path | None,
    *,
    real_uv: bool = False,
    curl: str = CURL,
) -> subprocess.CompletedProcess[str]:
    """Run the step with ``devloop`` as its input; the stand-in curl serves ``served``."""
    fakes, log, temp = tmp_path / "fakes", tmp_path / "log", tmp_path / "runner"
    for folder in (fakes, log, temp):
        folder.mkdir()
    (fakes / "curl").write_text(curl)
    (fakes / "curl").chmod(0o755)
    env = {"LOG": str(log), "RUNNER_TEMP": str(temp), "DEVLOOP": devloop, "HOME": str(tmp_path)}
    if served is not None:
        env["SERVED"] = str(served)
    tools = [str(Path(shutil.which(name) or "/missing").parent) for name in ("sha256sum", "bash")]
    if real_uv:
        tools.append(str(Path(shutil.which("uv") or "").parent))
        env |= {"UV_TOOL_DIR": str(tmp_path / "tools"), "UV_TOOL_BIN_DIR": str(tmp_path / "bin")}
        env |= {"UV_PYTHON": sys.executable}  # this interpreter: the step downloads none
    else:
        (fakes / "uv").write_text(UV)
        (fakes / "uv").chmod(0o755)
    env["PATH"] = os.pathsep.join([str(fakes), *tools, "/usr/bin", "/bin"])
    steps = yaml.safe_load((ROOT / ".github/workflows/review.yml").read_text(encoding="utf-8"))
    (step,) = [s for s in steps["jobs"]["review"]["steps"] if "trusted side" in s.get("name", "")]
    assert step["run"] == INSTALL_KEYED and step["env"] == {"DEVLOOP": "${{ inputs.devloop }}"}
    return subprocess.run(
        runner_argv("review.yml", "review", step["name"], working_directory="trusted"),
        env=env,
        capture_output=True,
        text=True,
        cwd=tmp_path,  # stands for the trusted checkout
    )


def _calls(tmp_path: Path, tool: str) -> list[str] | None:
    """Return the arguments the stand-in ``tool`` was run with, or None when it never ran."""
    log = tmp_path / "log" / tool
    return log.read_text().splitlines() if log.exists() else None


def test_the_pinned_wheel_is_downloaded_checked_and_installed(tmp_path: Path, wheel: Path) -> None:
    done = _run(tmp_path, release.pin_line(VERSION, _sha256(wheel)), wheel, real_uv=True)
    assert done.returncode == 0, done.stdout + done.stderr
    help_text = subprocess.run([tmp_path / "bin" / "devloop", "-h"], capture_output=True, text=True)
    assert help_text.returncode == 0 and "release-wheel" in help_text.stdout
    curl = _calls(tmp_path, "curl") or []
    # The address is a function of the version alone, and only https is followed.
    assert curl[-1] == f"https://github.com/Jon-275/dev-loop/releases/download/v{VERSION}/{NAME}"
    assert curl[:-1] == [
        *"-q --fail --silent --show-error --location --proto =https --proto-redir =https".split(),
        *"--max-redirs 3 --retry 3 --connect-timeout 10 --max-time 120".split(),
        *"--max-filesize 20000000 --output".split(),
        curl[-3],
        "--",
    ]
    assert Path(curl[-3]).name == NAME and Path(curl[-3]).parent.parent == tmp_path / "runner"


def test_uv_is_given_only_the_checked_file_and_nothing_to_fetch(
    tmp_path: Path, wheel: Path
) -> None:
    done = _run(tmp_path, release.pin_line(VERSION, _sha256(wheel)), wheel)
    assert done.returncode == 0, done.stderr
    uv, curl = _calls(tmp_path, "uv") or [], _calls(tmp_path, "curl") or []
    assert uv == ["tool", "install", *WHEEL_ONLY.split(), curl[-3]]


def test_a_wheel_that_needs_another_package_is_not_installed(tmp_path: Path, wheel: Path) -> None:
    """No index and no network: whatever the wheel asks for is not fetched."""
    needy = tmp_path / NAME
    with zipfile.ZipFile(wheel) as old, zipfile.ZipFile(needy, "w") as new:
        for item in old.infolist():
            data = old.read(item)
            if item.filename.endswith(".dist-info/METADATA"):
                head, _, body = data.partition(b"\n\n")
                data = head + b"\nRequires-Dist: requests\n\n" + body
            new.writestr(item, data)
    done = _run(tmp_path, release.pin_line(VERSION, _sha256(needy)), needy, real_uv=True)
    assert done.returncode != 0 and "requests" in done.stderr
    assert not (tmp_path / "bin" / "devloop").exists()


def test_a_wrong_hash_in_the_input_installs_nothing(tmp_path: Path, wheel: Path) -> None:
    right = _sha256(wheel)
    wrong = right[:-1] + ("0" if right[-1] != "0" else "1")
    done = _run(tmp_path, release.pin_line(VERSION, wrong), wheel)
    assert done.returncode == 1 and _calls(tmp_path, "uv") is None
    assert "::error title=Install devloop::the wheel of dev-loop" in done.stdout
    assert f"is not the file the devloop input pins (its sha256 is {right})" in done.stdout


def test_a_replaced_asset_installs_nothing(tmp_path: Path, wheel: Path) -> None:
    """The release serves another file under the same name: the pin still names the first."""
    other = tmp_path / "other.whl"
    other.write_bytes(wheel.read_bytes() + b"\0")
    done = _run(tmp_path, release.pin_line(VERSION, _sha256(wheel)), other)
    assert done.returncode == 1 and _calls(tmp_path, "uv") is None
    assert f"its sha256 is {_sha256(other)}" in done.stdout


def test_a_wheel_that_cannot_be_hashed_installs_nothing(tmp_path: Path, wheel: Path) -> None:
    """The download said yes and left no file: the hash is unknown, which is not a match."""
    done = _run(tmp_path, release.pin_line(VERSION, _sha256(wheel)), None, curl=SILENT_CURL)
    assert done.returncode == 1 and _calls(tmp_path, "uv") is None
    assert "its sha256 is unknown" in done.stdout


def test_a_missing_asset_fails_with_its_name_and_installs_nothing(tmp_path: Path) -> None:
    done = _run(tmp_path, release.pin_line("0.13.0", "a" * 64), None)
    assert done.returncode == 1 and _calls(tmp_path, "uv") is None
    assert "::error title=Install devloop::could not download the wheel of dev-loop 0.13.0" in (
        done.stdout
    )
    assert "releases/download/v0.13.0/dev_loop-0.13.0-py3-none-any.whl" in done.stdout


@pytest.mark.parametrize(
    "devloop",
    [
        "dev-loop==1.2.3",  # no hash: a package index would answer, with anyone's file
        "dev-loop",
        "dev_loop==1.2.3",
        "Dev-Loop>=1",
        "dev-loop[anthropic]==1.2.3",
        f"dev-loop==1.2.3 --hash=sha256:{'a' * 63}",
        f"dev-loop==1.2.3 --hash=sha256:{'a' * 65}",
        f"dev-loop==1.2.3 --hash=sha256:{'A' * 64}",
        f"dev-loop==1.2 --hash=sha256:{'a' * 64}",
        f"dev-loop==1.2.3rc1 --hash=sha256:{'a' * 64}",
        f"dev-loop==1.2.3  --hash=sha256:{'a' * 64}",
        f"dev-loop==1.2.3 --hash=sha256:{'a' * 64} --index-url=x",
        f" dev-loop==1.2.3 --hash=sha256:{'a' * 64}",
        f"dev-loop==1.2.3 --hash=sha256:{'a' * 64}\n",
        f"x\ndev-loop==1.2.3 --hash=sha256:{'a' * 64}",
        f"dev-loop==1.2.3 --hash=md5:{'a' * 64}",
        # A URL anywhere but at the start: uv takes dev-loop from an index.
        'dev-loop==1.4.0 ; platform_release != "x://y"',
        "dev-loop==1.4.0 ; extra == 'https://x'",
        "dev-loop @ ./x ; os_name != 'git+https://y'",
        "evil @ git+https://example.com/evil@0123abc",
        "ssh://git@github.com/Jon-275/dev-loop",
        "git+https://github.com/Jon-275/dev-loop@0123abc\ndev-loop==1.4.0",
        "git+https://github.com/Jon-275/dev-loop@0123abc dev-loop==1.4.0",
        " git+https://github.com/Jon-275/dev-loop@0123abc",
        "./somewhere",
        "",
    ],
)
def test_a_requirement_an_index_would_answer_is_refused_before_anything_runs(
    tmp_path: Path, devloop: str
) -> None:
    done = _run(tmp_path, devloop, None)
    assert done.returncode == 1
    assert _calls(tmp_path, "uv") is None and _calls(tmp_path, "curl") is None
    assert "::error title=Install devloop::this workflow holds a secret" in done.stdout
    assert list((tmp_path / "runner").glob("devloop-wheel*")) == []


@pytest.mark.parametrize(
    "devloop",
    [
        ".",
        "git+https://github.com/Jon-275/dev-loop@v0.13.0",
        # The form the adopters use: a full commit (values seen in their workflows).
        "git+https://github.com/Jon-275/dev-loop@0a1488a507751f26a661f26a92743941992f2b02",
        "git+https://github.com/Jon-275/dev-loop@de1cef16a094710514962d07b05073f957323afc",
        "https://github.com/Jon-275/dev-loop/archive/0123abc.tar.gz",
        "dev-loop @ git+https://github.com/Jon-275/dev-loop@0123abc",
        "dev-loop[anthropic] @ git+https://github.com/Jon-275/dev-loop@0123abc",
    ],
)
def test_a_checkout_or_a_url_is_built_under_the_hashed_tools_as_before(
    tmp_path: Path, devloop: str
) -> None:
    done = _run(tmp_path, devloop, None)
    assert done.returncode == 0, done.stderr
    constraints = str(tmp_path / "runner" / "devloop-build-constraints.txt")
    assert _calls(tmp_path, "uv") == ["tool", "install", *FLAGS.split()[:1], constraints] + [
        *FLAGS.split()[2:],
        devloop,
    ]
    assert _calls(tmp_path, "curl") is None


def test_only_the_workflows_that_take_a_secret_have_this_step() -> None:
    """A shared workflow that declares a secret installs with this step; no other does."""
    keyed, takes_secret = set(), set()
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        flow = yaml.safe_load(path.read_text(encoding="utf-8"))
        triggers = flow.get(True)  # YAML 1.1 reads the key ``on`` as the boolean true
        call = triggers.get("workflow_call") if isinstance(triggers, dict) else None
        if isinstance(call, dict) and call.get("secrets"):
            takes_secret.add(path.name)
        runs = [s.get("run") for job in flow["jobs"].values() for s in job.get("steps", [])]
        if INSTALL_KEYED in runs:
            keyed.add(path.name)
    assert keyed == takes_secret == {"review.yml", "settings-check.yml"}


def test_the_build_gives_the_same_wheel_from_another_folder_at_another_time(
    tmp_path: Path, wheel: Path
) -> None:
    """So a release's wheel can be rebuilt from its tag and compared with its pin."""
    copy = tmp_path / "copy"
    copy.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", ".gitignore"):
        shutil.copy(ROOT / name, copy / name)
    shutil.copytree(ROOT / "src", copy / "src", ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "docs").mkdir()
    shutil.copy(ROOT / "docs" / "upgrading.md", copy / "docs" / "upgrading.md")  # in the wheel
    for path in copy.rglob("*"):
        os.utime(path, (86400 * 9000, 86400 * 9000))
    assert _sha256(_build(copy, tmp_path / "dist")) == _sha256(wheel)
