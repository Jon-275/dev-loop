"""The ``Agent:`` commit trailer: parsed, added by the commit-msg hook, never blocking."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from importlib import resources
from pathlib import Path

import pytest
from review_helpers import run

from devloop import agent, atomic
from devloop import git as devloop_git

OPT_IN = '[framework]\nversion = "0.10"\n[agents]\ncommit_attribution = true\n'


@pytest.fixture(autouse=True)
def _no_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test outside any hook git may be running: no inherited ``GIT_*``."""
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)


@pytest.mark.parametrize(
    ("message", "tool"),
    [
        ("feat: x\n\nBody.\n\nAgent: codex/gpt-5\n", "codex"),
        ("feat: x\n\nAgent: claude-code/opus-5.5\nCo-authored-by: a <a@b>\n", "claude-code"),
        ("feat: x\n\nAgent: codex/gpt-5\n\nMore text after the trailer.\n", None),
        ("feat: x\n\nAgent: not valid at all\n", None),
        ("feat: x\n", None),
        ("", None),
    ],
    ids=["trailer", "with-others", "not-last-paragraph", "invalid", "none", "empty"],
)
def test_the_tool_comes_from_a_valid_trailer_in_the_last_paragraph(
    message: str, tool: str | None
) -> None:
    assert agent.agent_of(message) == tool


def test_the_trailer_is_added_once_and_only_when_valid(tmp_path: Path) -> None:
    msg = tmp_path / "MSG"
    msg.write_text("feat: x\n\nBody.\n")
    assert agent.add_trailer(msg, "codex/gpt-5")
    assert msg.read_text().endswith("\nAgent: codex/gpt-5\n")
    assert not agent.add_trailer(msg, "claude-code/opus")
    assert msg.read_text().count("Agent:") == 1
    assert not agent.add_trailer(msg, "no slash")


@pytest.fixture()
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a repository with a fake ``devloop`` on PATH and the hook installed."""
    run(tmp_path, "init", "-q", "-b", "main")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "devloop"
    fake.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m devloop.cli "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    done = subprocess.run(
        [str(fake), "agent", "--install"], cwd=tmp_path, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    return tmp_path


def _commit(repo: Path, env: dict[str, str], where: Path | None = None) -> str:
    """Commit one more change with ``env`` from ``where`` (the top); return its message."""
    count = repo / "count.txt"
    count.write_text(str(int(count.read_text()) + 1 if count.exists() else 0))
    run(repo, "add", "-A")
    full = {
        **os.environ,
        **env,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    done = subprocess.run(
        ["git", "commit", "-q", "-m", "feat: x"],
        cwd=where or repo,
        env=full,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return run(repo, "log", "-1", "--format=%B")


def test_the_hook_adds_the_trailer_from_devloop_agent(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", os.environ["PATH"])
    (clone / "devloop.toml").write_text(
        '[framework]\nversion = "0.10"\n[agents]\ncommit_attribution = true\n'
    )
    assert _commit(clone, {"DEVLOOP_AGENT": "codex/gpt-5"}).endswith("Agent: codex/gpt-5")
    assert "Agent:" not in _commit(clone, {"DEVLOOP_AGENT": ""})
    assert "Agent:" not in _commit(clone, {"DEVLOOP_AGENT": "bad value"})  # never blocks


def test_installed_hook_requires_explicit_opt_in(clone: Path) -> None:
    env = {"DEVLOOP_AGENT": "codex/gpt-5"}
    assert "Agent:" not in _commit(clone, env)
    (clone / "devloop.toml").write_text('[framework]\nversion = "0.10"\n')
    assert "Agent:" not in _commit(clone, env)


def test_installed_hook_respects_repository_attribution_opt_out(clone: Path) -> None:
    env = {"DEVLOOP_AGENT": "codex/gpt-5"}
    config = clone / "devloop.toml"
    config.write_text('[framework]\nversion = "0.10"\n[agents]\ncommit_attribution = false\n')
    assert "Agent:" not in _commit(clone, env)
    config.write_text('[framework]\nversion = "0.10"\n[agents]\ncommit_attribution = true\n')
    assert _commit(clone, env).endswith("Agent: codex/gpt-5")


def test_another_tools_hook_is_never_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(tmp_path, "init", "-q")
    hook = tmp_path / ".git" / "hooks" / "commit-msg"
    hook.write_text("#!/bin/sh\nexit 0\n")
    cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        assert agent.install() == 2
    finally:
        os.chdir(cwd)
    assert "another commit-msg hook" in capsys.readouterr().err
    assert hook.read_text() == "#!/bin/sh\nexit 0\n"


def test_an_invalid_trailer_already_there_is_never_reported_as_added(tmp_path: Path) -> None:
    msg = tmp_path / "MSG"
    msg.write_text("feat: x\n\nAgent: not valid\n")
    assert not agent.add_trailer(msg, "codex/gpt-5")
    assert msg.read_text() == "feat: x\n\nAgent: not valid\n"


def test_pre_commits_legacy_hook_from_another_tool_is_never_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from devloop.pr_open import PRE_COMMIT_MARKER

    run(tmp_path, "init", "-q")
    hooks = tmp_path / ".git" / "hooks"
    (hooks / "commit-msg").write_text(f"#!/bin/sh\n{PRE_COMMIT_MARKER}\n")
    (hooks / "commit-msg.legacy").write_text("#!/bin/sh\necho theirs\n")
    cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        assert agent.install() == 2
    finally:
        os.chdir(cwd)
    assert (hooks / "commit-msg.legacy").read_text() == "#!/bin/sh\necho theirs\n"


def test_an_unreadable_message_never_blocks_the_commit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "devloop.toml").write_text(
        '[framework]\nversion = "0.10"\n[agents]\ncommit_attribution = true\n'
    )
    env = {"DEVLOOP_AGENT": "codex/gpt-5"}
    assert agent.main(["--commit-msg", str(tmp_path / "missing")], env) == 0
    assert "no trailer added (FileNotFoundError)" in capsys.readouterr().err


def test_a_config_that_does_not_load_says_why_and_never_blocks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "devloop.toml").write_text('[framework]\nversion = "0.10.0"\n')
    message = tmp_path / "message"
    message.write_text("feat: x\n")
    assert agent.main(["--commit-msg", str(message)], {"DEVLOOP_AGENT": "codex/gpt-5"}) == 0
    assert "no trailer added (devloop.toml: framework.version is '0.10.0'" in (
        capsys.readouterr().err
    )


def test_a_config_error_cannot_write_control_characters_to_the_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A quoted section name may hold any escape; the hook prints it escaped, on one line."""
    run(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "devloop.toml").write_text(
        '[framework]\nversion = "0.10"\n["a\\u001b[2J\\u202e\\n::error::x"]\nx = 1\n'
    )
    message = tmp_path / "message"
    message.write_text("feat: x\n")
    assert agent.main(["--commit-msg", str(message)], {"DEVLOOP_AGENT": "codex/gpt-5"}) == 0
    err = capsys.readouterr().err
    line = err.rstrip("\n")
    assert "\n" not in line and line.isprintable()
    assert "\\x1b[2J" in line and "\\u202e" in line and "\\n::error::" in line


def test_the_config_is_read_from_the_top_of_the_clone_not_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(tmp_path, "init", "-q")
    (tmp_path / "devloop.toml").write_text(OPT_IN)
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    message = tmp_path / "message"
    message.write_text("feat: x\n")
    assert agent.main(["--commit-msg", str(message)], {"DEVLOOP_AGENT": "claude/x"}) == 0
    assert message.read_text().endswith("Agent: claude/x\n")


def test_the_hook_adds_the_trailer_to_a_commit_made_from_a_subfolder(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (clone / "devloop.toml").write_text(OPT_IN)
    (clone / "sub").mkdir()
    message = _commit(clone, {"DEVLOOP_AGENT": "codex/gpt-5"}, where=clone / "sub")
    assert message.endswith("Agent: codex/gpt-5")


#: The time limit the hanging-git tests set as ``git.LOCAL_TIMEOUT``. Only the command
#: that hangs runs under it; every other git call gets :data:`LONG`, so none can meet the
#: short limit on a loaded machine.
SHORT = 2.0
LONG = 60.0


def _slow_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: str) -> None:
    """Put a fake git first on PATH that hangs on ``slow``, under a :data:`SHORT` limit.

    Any other ``rev-parse`` names ``tmp_path`` as the clone's top, at once and without
    the real git; any other command fails. ``agent`` reads the limit from
    ``git.LOCAL_TIMEOUT`` when it calls; the call is then run with that limit only when
    it is the slow command, and with :data:`LONG` otherwise.
    """
    bin_dir = tmp_path / "slowbin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text(
        "#!/bin/sh\n"
        f'case "$1" in\n  {slow}) exec sleep 30 ;;\n  rev-parse) echo "{tmp_path}"; exit 0 ;;\n'
        'esac\necho "fake git: $1 is not answered" >&2\nexit 1\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(devloop_git, "LOCAL_TIMEOUT", SHORT)
    real = subprocess.run

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Run git as agent asks, with the short limit kept for the slow command only."""
        given = kwargs.get("timeout")
        limit = float(str(given)) if given is not None else None
        if cmd[1:2] != [slow] and limit is not None:
            limit = LONG
        return real(cmd, capture_output=True, text=True, check=False, timeout=limit)

    monkeypatch.setattr("devloop.agent.subprocess.run", run)


@pytest.mark.parametrize("slow", ["rev-parse", "interpret-trailers"])
def test_a_git_that_hangs_adds_no_trailer_says_so_and_never_blocks(
    slow: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(tmp_path, "init", "-q")
    (tmp_path / "devloop.toml").write_text(OPT_IN)
    message = tmp_path / "message"
    message.write_text("feat: x\n")
    monkeypatch.chdir(tmp_path)
    _slow_git(tmp_path, monkeypatch, slow)
    started = time.monotonic()
    assert agent.main(["--commit-msg", str(message)], {"DEVLOOP_AGENT": "codex/gpt-5"}) == 0
    assert time.monotonic() - started < 15  # well under the 30 s hang
    assert message.read_text() == "feat: x\n"
    err = capsys.readouterr().err
    assert f"devloop agent: no trailer added (git {slow} did not answer within {SHORT:g}s)" in err


def test_an_install_whose_git_hangs_writes_nothing_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    _slow_git(tmp_path, monkeypatch, "rev-parse")
    started = time.monotonic()
    assert agent.main(["--install"]) == 2
    assert time.monotonic() - started < 15  # well under the 30 s hang
    assert f"git rev-parse did not answer within {SHORT:g}s" in capsys.readouterr().err
    assert not (tmp_path / ".git" / "hooks" / "commit-msg").exists()


def test_outside_a_clone_no_config_is_read_and_nothing_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "devloop.toml").write_text(OPT_IN)
    message = project / "message"
    message.write_text("feat: x\n")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(project)
    assert agent.main(["--commit-msg", str(message)], {"DEVLOOP_AGENT": "codex/gpt-5"}) == 0
    assert message.read_text() == "feat: x\n"
    assert "no trailer added (not in a git repository)" in capsys.readouterr().err


def _old_hook(tmp_path: Path) -> Path:
    """Return the path of a previous devloop hook, in place with its own body and mode."""
    run(tmp_path, "init", "-q")
    hook = tmp_path / ".git" / "hooks" / "commit-msg"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{agent.HOOK_MARKER}\nold body\n")
    hook.chmod(0o750)
    return hook


def test_an_install_that_cannot_write_keeps_the_old_hook_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hook = _old_hook(tmp_path)
    before = hook.read_bytes()
    monkeypatch.chdir(tmp_path)

    def refuse(*args: object) -> None:
        """Fail the rename, as a full or read-only disk would."""
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("devloop.atomic.os.replace", refuse)
    assert agent.main(["--install"]) == 2
    assert hook.read_bytes() == before and hook.stat().st_mode & 0o777 == 0o750
    assert [p.name for p in hook.parent.iterdir() if p.name.endswith(".tmp")] == []
    err = capsys.readouterr().err
    assert f"error: could not write {hook}: " in err and "Traceback" not in err


def test_an_install_whose_folder_is_not_flushed_warns_and_keeps_the_new_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hook = _old_hook(tmp_path)
    monkeypatch.chdir(tmp_path)

    def unflushed(folder: str) -> None:
        """Fail the folder's flush only."""
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(atomic, "_sync_folder", unflushed)
    assert agent.main(["--install"]) == 0
    assert "old body" not in hook.read_text()
    assert "warning:" in capsys.readouterr().err


def test_a_fresh_install_is_the_template_and_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    assert agent.main(["--install"]) == 0
    hook = tmp_path / ".git" / "hooks" / "commit-msg"
    template = resources.files("devloop").joinpath("templates", "hooks", "commit-msg")
    assert hook.read_text() == template.read_text(encoding="utf-8")
    assert hook.stat().st_mode & 0o777 == 0o755


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file with no read permission")
def test_an_install_that_cannot_read_the_hook_there_keeps_it_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    hook = _old_hook(tmp_path)
    before = hook.read_bytes()
    hook.chmod(0o000)
    monkeypatch.chdir(tmp_path)
    try:
        assert agent.main(["--install"]) == 2
    finally:
        hook.chmod(0o750)
    assert hook.read_bytes() == before
    err = capsys.readouterr().err
    assert f"error: could not read {hook}: Permission denied" in err and "Traceback" not in err
