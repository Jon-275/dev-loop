"""What an upgrade would write, in memory: callers re-rendered, refs moved, one version line."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from upgrade_helpers import MINOR, NEW, OLD, OLDER, _mine, _old, _tree

from devloop import __version__
from devloop.init import _digest, caller_path
from devloop.pins import problems, read_workflows
from devloop.repin import Refused, callers, config_with_version
from devloop.sync import _write


@dataclass(frozen=True)
class Moved:
    """What :func:`upgrade` computed and, unless a dry run, wrote."""

    files: dict[str, bytes]
    notes: list[str]


def upgrade(root: Path, ref: str, dry_run: bool) -> Moved:
    """Move the workflows and the version to ``ref`` and the installed minor, as upgrade does."""
    texts, unread = read_workflows(root)
    assert not unread
    notes: list[str] = []
    files = callers(texts, ref, MINOR, notes)
    version = config_with_version(root, MINOR)
    if not dry_run:
        for rel, data in files.items():
            _write(root, rel, data)
        if version is not None:
            _write(root, "devloop.toml", version)
    return Moved(files, notes)


def test_a_hand_written_caller_at_another_ref_refuses_everything(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / ".github/workflows/mine.yml").write_text(
        "jobs:\n  x:\n    uses: Jon-275/dev-loop/.github/workflows/metrics.yml@" + OLD + "\n"
    )
    before = _tree(root)
    with pytest.raises(Refused, match="mine.yml"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_a_hand_written_caller_already_at_the_target_is_left_with_a_note(tmp_path: Path) -> None:
    root = _old(tmp_path)
    mine = root / ".github/workflows/mine.yml"
    mine.write_text(
        "jobs:\n  x:\n    uses: Jon-275/dev-loop/.github/workflows/metrics.yml@" + NEW + "\n"
        f'    with:\n      devloop: "git+https://github.com/Jon-275/dev-loop@{NEW}"\n'
    )
    text = mine.read_bytes()
    done = upgrade(root, NEW, dry_run=False)
    assert mine.read_bytes() == text and any("mine.yml" in n for n in done.notes)


def test_an_edited_caller_has_only_its_refs_moved(tmp_path: Path) -> None:
    """Its seal no longer verifies, so it is the project's own file: the edit stays."""
    root = _old(tmp_path)
    path = root / caller_path("size")
    edited = path.read_text("utf-8") + "# mine\n"
    path.write_text(edited, "utf-8")
    upgrade(root, NEW, dry_run=False)
    assert path.read_text("utf-8") == edited.replace(f"@{OLD}", f"@{NEW}")


def test_a_hand_written_caller_at_the_old_ref_has_only_its_refs_moved(tmp_path: Path) -> None:
    root = _old(tmp_path)
    mine = root / ".github/workflows/mine.yml"
    text = _mine(OLD)
    mine.write_text(text, "utf-8")
    done = upgrade(root, NEW, dry_run=False)
    assert mine.read_text("utf-8") == text.replace(OLD, NEW)
    assert any("only its refs moved" in note for note in done.notes)
    assert problems(root, MINOR) == []


def test_a_hand_written_caller_with_a_wheel_pin_refuses(tmp_path: Path) -> None:
    root = _old(tmp_path)
    pin = f"dev-loop=={__version__} --hash=sha256:{'c' * 64}"
    (root / ".github/workflows/mine.yml").write_text(_mine(OLD, "review.yml", pin), "utf-8")
    before = _tree(root)
    with pytest.raises(Refused, match="wheel pin"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_workflows_at_two_old_refs_refuse(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / ".github/workflows/mine.yml").write_text(_mine("c" * 40), "utf-8")
    before = _tree(root)
    with pytest.raises(Refused, match="2 refs other than"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_a_version_in_another_table_is_left_alone(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / "devloop.toml").write_text(
        f'[framework]\nversion = "{OLDER}"\n[pr]\nlarge_label = "{OLDER}"\n', "utf-8"
    )
    upgrade(root, NEW, dry_run=False)
    assert (root / "devloop.toml").read_text("utf-8") == (
        f'[framework]\nversion = "{MINOR}"\n[pr]\nlarge_label = "{OLDER}"\n'
    )


@pytest.mark.parametrize(
    "config",
    ['framework = {{ version = "{v}" }}\n', '[framework]\nversion = """{v}"""\n'],
)
def test_a_version_that_is_not_one_plain_line_refuses(tmp_path: Path, config: str) -> None:
    root = _old(tmp_path)
    (root / "devloop.toml").write_text(config.format(v=OLDER), "utf-8")
    before = _tree(root)
    with pytest.raises(Refused, match="by hand"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_a_linked_config_refuses(tmp_path: Path) -> None:
    root = _old(tmp_path)
    real = tmp_path / "real.toml"
    (root / "devloop.toml").rename(real)
    (root / "devloop.toml").symlink_to(real)
    with pytest.raises(Refused, match="link"):
        upgrade(root, NEW, dry_run=True)


def test_the_version_inside_another_value_is_never_the_one_changed(tmp_path: Path) -> None:
    """A `[framework]` line inside a string is not the table: nothing is written."""
    root = _old(tmp_path)
    (root / "devloop.toml").write_text(
        f'framework = {{ version = "{OLDER}" }}\n[pr]\nlarge_label = """\n[framework]\n'
        f'version = "{OLDER}"\n"""\n',
        "utf-8",
    )
    before = _tree(root)
    with pytest.raises(Refused, match="alone"):
        upgrade(root, NEW, dry_run=False)
    assert _tree(root) == before


def test_a_sealed_caller_at_another_path_is_not_rendered_there(tmp_path: Path) -> None:
    root = _old(tmp_path)
    copy = root / ".github/workflows/copy.yml"
    copy.write_bytes((root / caller_path("size")).read_bytes())
    (root / caller_path("size")).unlink()
    done = upgrade(root, NEW, dry_run=True)
    first = done.files[".github/workflows/copy.yml"].split(b"\n")[0]
    assert f"ref={OLD}".encode() in first  # only its refs moved: never rendered as another


def test_a_caller_the_new_templates_do_not_have_refuses(tmp_path: Path) -> None:
    root = _old(tmp_path)
    seal = f"# devloop:caller gone ref={OLD}"
    body = f"jobs:\n  x:\n    uses: Jon-275/dev-loop/.github/workflows/gone.yml@{OLD}\n"
    (root / caller_path("gone")).write_text(f"{seal}{_digest(seal, body)}\n{body}", "utf-8")
    with pytest.raises(Refused, match="cannot render it from its seal"):
        upgrade(root, NEW, dry_run=True)


def test_a_crlf_workflow_keeps_every_byte_but_its_refs(tmp_path: Path) -> None:
    """Line endings are bytes too: only the lines that hold a ref change."""
    root = _old(tmp_path)
    mine = root / ".github/workflows/mine.yml"
    original = _mine(OLD).replace("\n", "\r\n").encode("utf-8")
    mine.write_bytes(original)
    upgrade(root, NEW, dry_run=False)
    assert mine.read_bytes() == original.replace(OLD.encode(), NEW.encode())


def test_a_sealed_crlf_caller_keeps_its_line_endings(tmp_path: Path) -> None:
    """At its ref already, nothing changes; moved, only the lines with a ref change."""
    root = _old(tmp_path)
    path = root / caller_path("size")
    crlf = path.read_bytes().replace(b"\n", b"\r\n")
    path.write_bytes(crlf)
    assert caller_path("size") not in upgrade(root, OLD, dry_run=True).files
    upgrade(root, NEW, dry_run=False)
    moved = path.read_bytes()
    assert b"\r\n" in moved and b"\n" not in moved.replace(b"\r\n", b"")
    assert moved.split(b"\r\n")[1:] == crlf.replace(OLD.encode(), NEW.encode()).split(b"\r\n")[1:]


def test_a_framework_table_only_inside_a_string_is_refused(tmp_path: Path) -> None:
    """No real [framework] table: refused, never a KeyError or a TypeError."""
    root = _old(tmp_path)
    (root / "devloop.toml").write_text(
        f'framework = "x"\nnote = """\n[framework]\nversion = "{OLDER}"\n"""\n', "utf-8"
    )
    with pytest.raises(Refused):
        config_with_version(root, MINOR)


def test_a_fake_version_line_at_the_target_never_hides_the_real_one(tmp_path: Path) -> None:
    """The real framework.version is older: the line already at the target is not it."""
    root = _old(tmp_path)
    (root / "devloop.toml").write_text(
        f'framework = {{ version = "{OLDER}" }}\nnote = """\n[framework]\n'
        f'version = "{MINOR}"\n"""\n',
        "utf-8",
    )
    with pytest.raises(Refused):
        config_with_version(root, MINOR)


def test_the_real_version_at_the_target_needs_no_edit(tmp_path: Path) -> None:
    root = _old(tmp_path)
    (root / "devloop.toml").write_text(f'framework = {{ version = "{MINOR}" }}\n', "utf-8")
    assert config_with_version(root, MINOR) is None


def test_a_ref_written_with_an_escape_that_cannot_be_moved_is_refused(tmp_path: Path) -> None:
    """A ref written with an escape is read but not moved: refused, never a false move."""
    root = _old(tmp_path)
    mine = root / ".github/workflows/mine.yml"
    mine.write_text(
        "on: push\njobs:\n  weekly:\n"
        f'    uses: "Jon-275/dev-loop/.github/workflows/metrics.yml\\x40{OLD}"\n'
        f'    with: {{ devloop: "git+https://github.com/Jon-275/dev-loop\\x40{OLD}" }}\n',
        "utf-8",
    )
    before = _tree(root)
    with pytest.raises(Refused, match="mine.yml"):
        upgrade(root, NEW, dry_run=True)
    assert _tree(root) == before
