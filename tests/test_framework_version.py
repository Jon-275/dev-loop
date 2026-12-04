"""``devloop --version``, and how ``devloop doctor`` judges ``framework.version``."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from devloop import __version__
from devloop.cli import entry, main
from devloop.config import Config, ConfigError, load_config
from devloop.doctor import diagnose
from devloop.init import init

MINOR = ".".join(__version__.split(".")[:2])  # the framework version doctor expects

#: Values that load but are not a minor version, as they are written in the file.
MALFORMED = [
    f"{MINOR}.0",
    f"v{MINOR}",
    f"{MINOR} ",
    f" {MINOR}",
    f"{MINOR}\\n",
    f"0{MINOR}",
    f"{MINOR}rc1",
    "0",
    "1.",
    ".1",
    "1.x",
    "latest",
    "٠.١٣",
    "१.२",
    f"{MINOR}३",
    "1१.2",
]


def _project(root: Path, version: str) -> Path:
    """Set up a healthy project at ``root``, then write ``version`` (TOML text) as its pin."""
    init(root)
    path = root / "devloop.toml"
    text = path.read_text(encoding="utf-8")
    assert text.count(f'version = "{MINOR}"') == 1
    path.write_text(text.replace(f'version = "{MINOR}"', f'version = "{version}"'), "utf-8")
    return path


@pytest.mark.parametrize("environ", [{}, {"GITHUB_ACTIONS": "true"}])
def test_the_version_flag_prints_the_installed_version_and_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    environ: dict[str, str],
) -> None:
    """In a folder that is not a project: nothing is read but the package's own version."""
    monkeypatch.chdir(tmp_path)
    assert entry(["--version"], environ) == 0
    out = capsys.readouterr()
    assert (out.out, out.err) == (f"devloop {__version__}\n", "")
    assert list(tmp_path.iterdir()) == []


def test_a_command_s_own_version_option_is_not_taken_for_the_flag(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``release-notes --version X.Y.Z`` still names the release to print."""
    (tmp_path / "devloop.toml").write_text(f'[framework]\nversion = "{MINOR}"\n', "utf-8")
    (tmp_path / "CHANGELOG.md").write_text("## 9.9.9 - 2026-01-01\n\n- Entry.\n", "utf-8")
    assert entry(["release-notes", "--root", str(tmp_path), "--version", "9.9.9"], {}) == 0
    out = capsys.readouterr().out
    assert "- Entry." in out and f"devloop {__version__}" not in out


def test_the_installed_version_is_three_numbers() -> None:
    """So its first two numbers are themselves a value doctor accepts."""
    assert re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", __version__)


def test_the_installed_minor_version_is_healthy(tmp_path: Path) -> None:
    _project(tmp_path, MINOR)
    assert diagnose(tmp_path) == []


def test_another_minor_version_keeps_its_message(tmp_path: Path) -> None:
    """A well-formed pin that differs is compared, as before."""
    _project(tmp_path, "9.9")
    assert diagnose(tmp_path) == [
        f"devloop.toml: framework.version is 9.9 but devloop {MINOR} is installed; "
        "install that version or upgrade the project"
    ]


@pytest.mark.parametrize("version", MALFORMED)
def test_a_malformed_version_does_not_load(tmp_path: Path, version: str) -> None:
    """Every command refuses it at load, and doctor reports the refusal as its problem."""
    path = _project(tmp_path, version)
    read = tomllib.loads(path.read_text("utf-8"))["framework"]["version"]
    with pytest.raises(ConfigError) as refused:
        load_config(path)
    assert str(refused.value) == (
        f"devloop.toml: framework.version is {read!r}; write the first two numbers of a "
        f'devloop version, such as "{MINOR}"'
    )
    assert diagnose(tmp_path) == [str(refused.value)]


def test_a_malformed_version_fails_the_check_and_is_never_healthy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(tmp_path, f"{MINOR}.0")
    assert main(["doctor", "--root", str(tmp_path), "--check"]) == 1
    out = capsys.readouterr().out
    assert "problem: devloop.toml: framework.version is" in out and "healthy" not in out
    assert out.endswith("1 problem(s) found\n")


def test_another_command_cannot_run_on_a_malformed_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _project(tmp_path, f"{MINOR}.0")
    assert main(["sync", "--root", str(tmp_path)]) == 2
    assert "framework.version is" in capsys.readouterr().err


def test_a_malformed_version_is_refused_where_the_config_is_made_too() -> None:
    with pytest.raises(ConfigError):
        Config.default(version=f"{MINOR}.0")


def test_a_malformed_version_cannot_write_to_the_terminal(tmp_path: Path) -> None:
    """Control characters and line breaks from the file are shown escaped, on one line."""
    _project(tmp_path, "\\u001b[2J\\u001b]0;x\\u0007\\n::error::x\\u2028")
    (problem,) = diagnose(tmp_path)
    assert problem.isprintable() and "\\x1b[2J" in problem and "\\n::error::" in problem


def test_a_long_malformed_version_is_cut_and_the_cut_is_counted(tmp_path: Path) -> None:
    _project(tmp_path, "9" * 500)
    assert diagnose(tmp_path) == [
        f"devloop.toml: framework.version is {'9' * 40!r} (the first 40 of 500 characters); "
        f'write the first two numbers of a devloop version, such as "{MINOR}"'
    ]


def test_a_malformed_version_of_exactly_the_shown_length_is_not_cut(tmp_path: Path) -> None:
    _project(tmp_path, "9" * 40)
    (problem,) = diagnose(tmp_path)
    assert repr("9" * 40) in problem and "characters)" not in problem
    other = tmp_path / "other"
    other.mkdir()
    _project(other, "9" * 41)
    (problem,) = diagnose(other)
    assert "(the first 40 of 41 characters)" in problem
