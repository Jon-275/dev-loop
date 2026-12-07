"""Shared fixtures: real git repositories shaped like GitHub's pull request merge ref."""

import json
import os
import shutil
import signal
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

MergeRepo = Callable[..., Path]


def git(cwd: Path, *args: str) -> str:
    """Run git in ``cwd`` with a fixed identity and no inherited ``GIT_*`` variables."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    done = subprocess.run(
        ["git", "-C", str(cwd), *args], env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def lines(count: int, tag: str = "line") -> str:
    """Return ``count`` distinct lines of text."""
    return "".join(f"{tag} {n}\n" for n in range(count))


def _write(repo: Path, files: dict[str, str]) -> None:
    """Write ``files`` into ``repo``, deleting any whose text is empty."""
    for name, text in files.items():
        path = repo / name
        if text == "" and path.exists():
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture
def merge_repo(tmp_path: Path) -> MergeRepo:
    """Build a repo whose HEAD merges a PR into main, like GitHub's merge ref.

    ``changed`` is what the PR writes (an empty text deletes the file), ``base`` what
    exists before it branches. Main then adds 2,000 lines of its own, which must never
    count as part of the PR.
    """

    def build(changed: dict[str, str], base: dict[str, str] | None = None) -> Path:
        repo = tmp_path / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        _write(repo, {"README.md": "start\n", **(base or {})})
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "base")
        git(repo, "checkout", "-q", "-b", "pr")
        _write(repo, changed)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "pr")
        git(repo, "checkout", "-q", "main")
        _write(repo, {"main_only.py": lines(2000, "main")})
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "main moves")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge", "pr")
        return repo

    return build


@pytest.fixture(autouse=True)
def _no_inherited_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every ``GIT_*`` variable before each test, as a git hook would leave them set."""
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)


@pytest.fixture()
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a repository whose base commit holds two Python files and a README (the cwd)."""
    from review_helpers import run

    run(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "keep.py").write_text("x = 1\n")
    (tmp_path / "gone.py").write_text("y = 2\n")
    (tmp_path / "README.md").write_text("hi\n")
    run(tmp_path, "add", ".")
    run(tmp_path, "commit", "-q", "-m", "base")
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def _no_real_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that would reach GitHub for real; a test that needs a reply fakes it."""
    from devloop import github_client as hc

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("a test tried to reach GitHub: fake the sender")

    monkeypatch.setattr(hc._OPENER, "open", refuse)


@pytest.fixture(autouse=True)
def _not_in_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove ``GITHUB_ACTIONS``: a test behaves the same in a workflow as on a laptop."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture()
def hanging_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put first on ``PATH`` a ``git`` that waits 10 s, then exits 0 having printed nothing.

    With ``HANG_ON`` set in the environment, it waits only when one of its arguments is
    exactly that word, and runs the real git otherwise. Returns the folder it is in.
    """
    real = shutil.which("git")
    assert real is not None
    folder = tmp_path / "hanging-bin"
    folder.mkdir()
    fake = folder / "git"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ -n "$HANG_ON" ]; then\n'
        f'  case " $* " in *" $HANG_ON "*) ;; *) exec "{real}" "$@" ;; esac\n'
        "fi\n"
        "exec sleep 10\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("HANG_ON", raising=False)
    return folder


@pytest.fixture()
def recording_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put first on ``PATH`` a ``git`` that prints nothing and records how it was run.

    Each call writes its arguments, one a line, to ``argv`` and its environment to
    ``env`` in the returned folder. It names the object format ``sha1`` without recording,
    so ``argv`` holds the call that reads the format's empty tree.
    """
    folder = tmp_path / "recording-bin"
    folder.mkdir()
    fake = folder / "git"
    fake.write_text(
        "#!/bin/sh\n"
        'case " $* " in *" --show-object-format "*) echo sha1; exit 0 ;; esac\n'
        f"printf '%s\\n' \"$@\" > '{folder}/argv'\nenv > '{folder}/env'\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder


@pytest.fixture()
def unknown_format_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put first on ``PATH`` a ``git`` that names the object format ``sha512``.

    Every other call runs the real git. Returns the folder it is in.
    """
    real = shutil.which("git")
    assert real is not None
    folder = tmp_path / "sha512-bin"
    folder.mkdir()
    fake = folder / "git"
    fake.write_text(
        "#!/bin/sh\n"
        'case " $* " in *" --show-object-format "*) echo sha512; exit 0 ;; esac\n'
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return folder


def pr_event(
    repo: Path,
    labels: tuple[str, ...] = (),
    head: str | None = "HEAD^2",
    number: int = 7,
) -> str:
    """Write a ``pull_request`` event payload for ``repo`` and return its path.

    ``head`` is the revision whose commit the payload names as the pull request's head:
    by default the merge ref's second parent, so the merge is this pull request's. With
    None the payload names no head. The file goes in the git directory, so no commit sees it.
    """
    pr: dict[str, object] = {"number": number, "labels": [{"name": n} for n in labels]}
    if head is not None:
        pr["head"] = {"sha": git(repo, "rev-parse", head).strip()}
    path = Path(git(repo, "rev-parse", "--absolute-git-dir").strip()) / "devloop-event.json"
    path.write_text(json.dumps({"pull_request": pr}), encoding="utf-8")
    return str(path)


@pytest.fixture
def stops_at_default() -> Iterator[None]:
    """Put SIGTERM, SIGHUP and Ctrl-C at their defaults, as in a terminal; then back.

    Under ``nohup`` this process ignores a hangup itself, which the judge leaves alone.
    """
    defaults: dict[signal.Signals, signal.Handlers | Callable[[int, FrameType | None], Any]] = {
        signal.SIGTERM: signal.SIG_DFL,
        signal.SIGHUP: signal.SIG_DFL,
        signal.SIGINT: signal.default_int_handler,
    }
    before = {number: signal.signal(number, handler) for number, handler in defaults.items()}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
