"""The sandbox's ``denyWrite`` list, tried under macOS's own sandbox (``sandbox-exec``).

Claude Code's sandbox uses Seatbelt on macOS; these tests deny exactly the paths
:func:`devloop.hook.deny_paths` lists and run what an agent's command could run.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from devloop.hook import deny_paths

pytestmark = pytest.mark.skipif(
    shutil.which("sandbox-exec") is None or shutil.which("git") is None,
    reason="needs macOS sandbox-exec and git",
)


#: Git with no user or system config and no background maintenance, which could
#: otherwise prune the test's worktree folder while a test looks at it.
GIT = ["git", "-c", "gc.auto=0", "-c", "maintenance.auto=false"]
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _repo(tmp_path: Path) -> Path:
    """Return a git repository with one commit, a submodule's and a worktree's git folder."""
    root = tmp_path.resolve()
    for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "a"]):
        subprocess.run([*GIT, *args], cwd=root, check=True, env=ENV)
    (root / "a").write_text("a\n", encoding="utf-8")
    subprocess.run([*GIT, "add", "a"], cwd=root, check=True, env=ENV)
    subprocess.run([*GIT, "commit", "-qm", "a"], cwd=root, check=True, env=ENV)
    (root / ".git/modules/lib").mkdir(parents=True)
    (root / ".git/modules/lib/config").write_text("[core]\n", encoding="utf-8")
    (root / ".git/worktrees/w").mkdir(parents=True)
    (root / ".git/worktrees/w/commondir").write_text("../..\n", encoding="utf-8")
    (root / ".claude").mkdir()  # so a refused write is the sandbox's doing, not a missing folder
    return root


def _sandboxed(root: Path, script: str) -> int:
    """Run ``script`` in ``root`` with every ``deny_paths`` entry denied for writing."""
    rules = " ".join(f'(subpath "{root / p[2:]}")' for p in deny_paths())
    profile = f"(version 1)(allow default)(deny file-write* {rules})"
    done = subprocess.run(
        ["sandbox-exec", "-p", profile, "sh", "-c", script],
        cwd=root,
        capture_output=True,
        env={**ENV, "GIT_CONFIG_PARAMETERS": "'gc.auto=0' 'maintenance.auto=false'"},
    )
    return done.returncode


@pytest.mark.parametrize(
    "script",
    [
        # Each would make the owner's next git status run a command the agent chose.
        "echo ../src/fake > .git/commondir",
        "printf '\\tfsmonitor = touch x\\n' >> .git/modules/lib/config",
        "echo ../../../src/fake > .git/worktrees/w/commondir",
        "echo '[core]' > .git/config.worktree",
        "echo /tmp/x > .git/objects/info/alternates",
        "echo src > .git/info/exclude",
        "echo x > .git/hooks/pre-commit",
        "echo x > .gitattributes",
        "echo x > devloop.toml",
        "mkdir -p .devloop && echo '{}' > .devloop/tasks.json",
        "echo x > .claude/settings.json",
    ],
)
def test_git_and_the_rules_cannot_be_written(script: str, tmp_path: Path) -> None:
    root = _repo(tmp_path)
    before = {p: p.read_bytes() for p in (root / ".git").rglob("*") if p.is_file()}
    assert _sandboxed(root, script) != 0
    assert not (root / ".git/commondir").exists()
    assert {p: p.read_bytes() for p in (root / ".git").rglob("*") if p.is_file()} == before


def test_git_can_still_be_read_but_not_committed(tmp_path: Path) -> None:
    """The documented cost of denying .git whole: git add and git commit need the owner."""
    root = _repo(tmp_path)
    assert _sandboxed(root, "git status && git diff && git log -1") == 0
    (root / "a").write_text("b\n", encoding="utf-8")
    assert _sandboxed(root, "git add a") != 0


def test_the_hand_off_notes_and_the_code_stay_writable(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    script = "mkdir -p .devloop/notes src && echo n > .devloop/notes/b.md && echo c > src/c"
    assert _sandboxed(root, script) == 0
