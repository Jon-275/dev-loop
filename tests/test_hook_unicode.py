"""The hook knows the project however its name is spelled: case and Unicode normalization.

On macOS a folder named ``café`` is the same folder whether ``é`` is one code point (NFC)
or ``e`` and an accent (NFD), and a link's target keeps the spelling it was written in.
Wherever being inside the project refuses more, both spellings are the project.
"""

import os
import unicodedata
from pathlib import Path

import pytest
from test_hook import _programs, _runs, _write_call, project

from devloop import hook
from devloop.config import Permissions
from devloop.hook import judge
from devloop.hook.shell import Refused

NFC = unicodedata.normalize("NFC", "café")
NFD = unicodedata.normalize("NFD", "café")


@pytest.mark.parametrize(
    ("real", "root", "expected"),
    [
        (f"/w/{NFD}/src/x", f"/w/{NFC}", "src/x"),
        (f"/w/{NFC}/src/x", f"/w/{NFD}", "src/x"),
        (f"/W/{NFD.upper()}/src/X", f"/w/{NFC}", "src/X"),
        (f"/w/{NFC}", f"/w/{NFD}", "."),
        (f"/w/{NFC}x/src", f"/w/{NFC}", None),
        ("/w/cafe/src", f"/w/{NFC}", None),
        ("/w", f"/w/{NFC}", None),
    ],
)
def test_inside_matches_the_root_in_either_normalization(
    real: str, root: str, expected: str | None
) -> None:
    """The parts after the root are kept as written; an accent is never dropped."""
    assert hook._inside(Path(real), Path(root)) == expected


@pytest.fixture
def spelled(tmp_path: Path) -> tuple[Path, Path]:
    """Return a project in a folder named in NFC, and the same folder spelled in NFD."""
    root = project_in(tmp_path / NFC)
    other = tmp_path / NFD
    if str(other) == str(root) or not other.exists() or not other.samefile(root):
        pytest.skip("this disk tells the two spellings apart, so they are two folders")
    return root, Path(os.path.realpath(tmp_path)) / NFD


def project_in(folder: Path) -> Path:
    """Return :func:`test_hook.project` made in ``folder``."""
    folder.mkdir()
    return project(folder)


def test_a_link_to_a_writable_program_in_the_other_spelling_is_refused(
    spelled: tuple[Path, Path],
) -> None:
    root, other = spelled
    _programs(root)
    (root / "bin/check").symlink_to(other / "src/check.sh")
    with pytest.raises(Refused, match="falls under"):
        _runs("bin/check", root, "bin/check", ("src",))


def test_a_program_found_on_path_in_the_other_spelling_is_refused(
    spelled: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, other = spelled
    _programs(root)
    monkeypatch.setenv("PATH", f"{other / 'bin'}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(Refused, match="inside the project"):
        _runs("tool", root, "tool", ("src",))


def test_a_protected_name_on_the_way_in_the_other_spelling_is_refused(
    spelled: tuple[Path, Path],
) -> None:
    """A write through ``CLAUDE.md`` is refused, however the link names the project."""
    root, other = spelled
    (root / "docs").mkdir()
    (root / "docs/agent-rules.md").write_text("x\n", encoding="utf-8")
    (root / "CLAUDE.md").symlink_to(root / "docs/agent-rules.md")
    (root / "src/rules").symlink_to(other / "CLAUDE.md")
    with pytest.raises(Refused, match="protected"):
        judge(_write_call("src/rules", root), root, Permissions(writable=(".",)))


def test_a_program_under_a_writable_path_named_in_the_other_spelling_is_refused(
    spelled: tuple[Path, Path],
) -> None:
    """``writable = ["café"]`` covers ``café`` reached through a link written in NFD."""
    root, _ = spelled
    (root / NFC).mkdir()
    (root / NFC / "check.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / NFC / "check.sh").chmod(0o755)
    (root / "bin").mkdir()
    (root / "bin/check").symlink_to(f"{root}/{NFD}/check.sh")
    with pytest.raises(Refused, match="falls under"):
        _runs("bin/check", root, "bin/check", (NFC,))


@pytest.mark.parametrize(("rel", "writable"), [(f"{NFD}/x", (NFC,)), (f"{NFC}/x", (NFD,))])
def test_who_may_write_folds_unicode_normalization(rel: str, writable: tuple[str, ...]) -> None:
    assert hook._agent_may_write(rel, writable)
