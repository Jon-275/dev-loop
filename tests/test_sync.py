"""Tests for ``devloop sync``: one source rendered into every tool's location."""

import errno
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from devloop import sync as sync_module
from devloop.config import PR, Agents, Config, Skills, load_config
from devloop.doctor import diagnose
from devloop.sync import IGNORE, LOCK, MANIFEST, TEMPORARY_DIR, Change, SyncError, apply, plan

CFG = Config.default(version="0.1")
TARGETS = (".claude/skills", ".agents/skills", ".github/skills")


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project_skill(root: Path, name: str, body: str = "Steps.\n") -> None:
    _write(
        root, f"devloop/skills/{name}/SKILL.md", f"---\nname: {name}\ndescription: d\n---\n{body}"
    )


def test_sync_on_an_empty_project_writes_every_tool_layout(tmp_path: Path) -> None:
    changes = apply(tmp_path, CFG)
    assert {c.action for c in changes} == {"create"}
    assert (tmp_path / "AGENTS.md").is_file()
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "@AGENTS.md\n"
    settings = json.loads((tmp_path / ".gemini/settings.json").read_text(encoding="utf-8"))
    assert settings == {"context": {"fileName": ["AGENTS.md", "GEMINI.md"]}}
    for target in TARGETS:
        assert (tmp_path / target / "devloop-setup" / "SKILL.md").is_file()
    assert (tmp_path / MANIFEST).is_file()
    assert plan(tmp_path, CFG) == []


def test_agents_hand_off_notes_are_never_committed(tmp_path: Path) -> None:
    """AGENTS.md says notes go in .devloop/notes/ and are never committed; git agrees."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    apply(tmp_path, CFG)
    lines = (tmp_path / IGNORE).read_text(encoding="utf-8")
    assert lines == "notes/\ntmp/\nsync.lock\nupgrade.json\n"
    note = tmp_path / ".devloop" / "notes" / "fix-x.md"
    note.parent.mkdir()
    note.write_text("hand-off\n", encoding="utf-8")
    ignored = subprocess.run(
        ["git", "-C", str(tmp_path), "check-ignore", "-q", str(note)], check=False
    )
    assert ignored.returncode == 0
    (tmp_path / IGNORE).unlink()
    assert [c.path for c in plan(tmp_path, CFG)] == [IGNORE]


def test_sync_is_idempotent(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    assert apply(tmp_path, CFG) == []


def test_project_skills_render_alongside_and_retire_cleanly(tmp_path: Path) -> None:
    _project_skill(tmp_path, "our-flow")
    apply(tmp_path, CFG)
    for target in TARGETS:
        assert (tmp_path / target / "our-flow" / "SKILL.md").is_file()
    (tmp_path / "devloop/skills/our-flow/SKILL.md").unlink()
    (tmp_path / "devloop/skills/our-flow").rmdir()
    changes = apply(tmp_path, CFG)
    assert {c.action for c in changes} == {"delete", "update"}  # copies, and the manifest
    for target in TARGETS:
        assert not (tmp_path / target / "our-flow").exists()


def test_an_edited_copy_is_drift_and_sync_restores_the_source(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    copy = tmp_path / ".claude/skills/devloop-setup/SKILL.md"
    source = copy.read_bytes()
    copy.write_text("hand edit\n", encoding="utf-8")
    assert [(c.path, c.action) for c in plan(tmp_path, CFG)] == [
        (".claude/skills/devloop-setup/SKILL.md", "update")
    ]
    apply(tmp_path, CFG)
    assert copy.read_bytes() == source


def test_a_stray_file_in_a_rendered_skill_is_drift(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    _write(tmp_path, ".agents/skills/devloop-setup/extra.md", "x\n")
    assert [(c.path, c.action) for c in plan(tmp_path, CFG)] == [
        (".agents/skills/devloop-setup/extra.md", "delete")
    ]


def test_an_unmanaged_skill_is_never_overwritten(tmp_path: Path) -> None:
    _write(tmp_path, ".claude/skills/devloop-setup/SKILL.md", "hand kept copy\n")
    with pytest.raises(SyncError, match="not managed by devloop"):
        apply(tmp_path, CFG)
    assert not (tmp_path / "AGENTS.md").exists()


def test_skills_outside_devloop_in_a_target_are_left_alone(tmp_path: Path) -> None:
    _write(tmp_path, ".claude/skills/mine/SKILL.md", "---\nname: mine\ndescription: d\n---\n")
    apply(tmp_path, CFG)
    assert plan(tmp_path, CFG) == []
    assert (tmp_path / ".claude/skills/mine/SKILL.md").is_file()


def test_an_existing_claude_md_gets_the_import_and_keeps_its_text(tmp_path: Path) -> None:
    _write(tmp_path, "CLAUDE.md", "Claude-only notes.\n")
    apply(tmp_path, CFG)
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == (
        "@AGENTS.md\n\nClaude-only notes.\n"
    )
    _write(tmp_path, "CLAUDE.md", "Notes.\n\n@AGENTS.md\n")
    assert plan(tmp_path, CFG) == []


def test_gemini_settings_are_merged_not_replaced(tmp_path: Path) -> None:
    _write(tmp_path, ".gemini/settings.json", '{"theme": "x", "context": {"fileName": "CTX.md"}}')
    apply(tmp_path, CFG)
    data = json.loads((tmp_path / ".gemini/settings.json").read_text(encoding="utf-8"))
    assert data == {"theme": "x", "context": {"fileName": ["AGENTS.md", "CTX.md"]}}


def test_gemini_settings_that_already_load_agents_md_keep_their_bytes(tmp_path: Path) -> None:
    text = '{ "context": { "fileName": ["GEMINI.md", "AGENTS.md"] } }'
    _write(tmp_path, ".gemini/settings.json", text)
    apply(tmp_path, CFG)
    assert (tmp_path / ".gemini/settings.json").read_text(encoding="utf-8") == text


def test_invalid_gemini_settings_are_an_error(tmp_path: Path) -> None:
    _write(tmp_path, ".gemini/settings.json", "{not json")
    with pytest.raises(SyncError, match="settings.json"):
        plan(tmp_path, CFG)


def test_only_the_configured_tools_get_adapters(tmp_path: Path) -> None:
    cfg = replace(CFG, agents=Agents(tools=("codex",), skills_targets=(".agents/skills",)))
    apply(tmp_path, cfg)
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / ".gemini").exists()
    assert (tmp_path / ".agents/skills/devloop-setup/SKILL.md").is_file()


def test_agents_md_blocks_follow_the_config_and_project_text_stays(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    agents = tmp_path / "AGENTS.md"
    agents.write_text(agents.read_text(encoding="utf-8") + "\nOur rule.\n", encoding="utf-8")
    apply(tmp_path, replace(CFG, pr=PR(max_lines=400)))
    text = agents.read_text(encoding="utf-8")
    assert "400 changed lines" in text
    assert "800 changed lines" not in text
    assert text.endswith("\nOur rule.\n")


@pytest.mark.parametrize(
    ("skills", "message"),
    [
        (Skills(include=("no-such-skill",)), "unknown framework skill"),
        (Skills(project=".claude/skills"), "skills target"),
    ],
)
def test_bad_skill_settings_are_errors(tmp_path: Path, skills: Skills, message: str) -> None:
    with pytest.raises(SyncError, match=message):
        plan(tmp_path, replace(CFG, skills=skills))


def test_a_project_skill_cannot_shadow_a_framework_skill(tmp_path: Path) -> None:
    _project_skill(tmp_path, "devloop-setup")
    with pytest.raises(SyncError, match="both"):
        plan(tmp_path, CFG)


def test_a_hand_kept_folder_with_extra_files_is_not_adopted(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    source = (tmp_path / ".claude/skills/devloop-setup/SKILL.md").read_bytes()
    (tmp_path / MANIFEST).unlink()
    _write(tmp_path, ".claude/skills/devloop-setup/notes.md", "mine\n")
    assert (tmp_path / ".claude/skills/devloop-setup/SKILL.md").read_bytes() == source
    with pytest.raises(SyncError, match="does not manage"):
        plan(tmp_path, CFG)


@pytest.mark.parametrize("entry", ["../outside.txt", "AGENTS.md", "<absolute>", "src/a.py"])
def test_a_manifest_entry_outside_the_skills_targets_is_never_deleted(
    tmp_path: Path, entry: str
) -> None:
    root = tmp_path / "p"
    apply(root, CFG)
    (tmp_path / "outside.txt").write_text("keep\n", encoding="utf-8")
    _write(root, "src/a.py", "keep\n")
    data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    if entry == "<absolute>":  # a real absolute path, but only ever one inside tmp_path
        entry = str(tmp_path / "outside.txt")
    (root / MANIFEST).write_text(json.dumps({"files": [*data["files"], entry]}))
    with pytest.raises(SyncError, match="not inside a skills target"):
        apply(root, CFG)
    assert (tmp_path / "outside.txt").is_file()
    assert (root / "AGENTS.md").is_file()
    assert (root / "src/a.py").is_file()


def test_retiring_a_skill_works_when_two_targets_are_one_folder(tmp_path: Path) -> None:
    (tmp_path / ".agents/skills").mkdir(parents=True)
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/skills").symlink_to("../.agents/skills")
    _project_skill(tmp_path, "ours")
    apply(tmp_path, CFG)
    (tmp_path / "devloop/skills/ours/SKILL.md").unlink()
    (tmp_path / "devloop/skills/ours").rmdir()
    apply(tmp_path, CFG)
    assert not (tmp_path / ".agents/skills/ours").exists()
    assert plan(tmp_path, CFG) == []


def test_crlf_checkouts_are_not_drift(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    for rel in (".claude/skills/devloop-setup/SKILL.md", "AGENTS.md", "CLAUDE.md"):
        path = tmp_path / rel
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert plan(tmp_path, CFG) == []


def test_os_junk_in_a_rendered_skill_is_not_drift(tmp_path: Path) -> None:
    apply(tmp_path, CFG)
    _write(tmp_path, ".github/skills/devloop-setup/.DS_Store", "x")
    assert plan(tmp_path, CFG) == []


def _tree(root: Path) -> dict[str, bytes]:
    """Return every file under ``root`` with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _method(call: Callable[..., None]) -> Callable[..., None]:
    """Return ``call`` as a plain function, so a class binds it as a method."""

    def method(self: Path, *args: object, **kwargs: object) -> None:
        call(self, *args, **kwargs)

    return method


def _before_and_after(root: Path) -> Config:
    """Sync ``root`` with two project skills, then change the sources; return the new config.

    The next sync has one of each kind of work: a framework skill to retire, a project
    skill to retire, one to update and one to create, and ``AGENTS.md`` blocks to rewrite.
    """
    _project_skill(root, "old-skill")
    _project_skill(root, "kept-skill")
    apply(root, CFG)
    shutil.rmtree(root / "devloop/skills/old-skill")
    _project_skill(root, "kept-skill", "New steps.\n")
    _project_skill(root, "new-skill")
    return replace(CFG, skills=Skills(include=()), pr=PR(max_lines=400))


#: The sweeps that fail every step of a sync are split into this many cases (each takes
#: every STRIDE-th step), so no single test holds up a parallel run.
STRIDE = 4
SWEEP = pytest.mark.parametrize(
    ("half", "first"),
    [(half, first) for half in (False, True) for first in range(STRIDE)],
    ids=[
        f"{'half' if half else 'whole'}-{first}"
        for half in (False, True)
        for first in range(STRIDE)
    ],
)


@SWEEP
def test_a_sync_stopped_at_any_step_is_finished_by_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, half: bool, first: int
) -> None:
    """End state: after any interruption, one more sync gives the uninterrupted result.

    Every write and delete is failed in turn (this case: every ``STRIDE``-th, from
    ``first``; the cases together fail each one). Whatever the stopped sync left, the
    next one must leave no rendered copy of a retired skill, no temporary file, and
    nothing for ``plan`` to do.
    """
    reference = tmp_path / "reference"
    after = _before_and_after(reference)
    apply(reference, after)
    expected = _tree(reference)
    assert not any("old-skill" in path for path in expected if not path.startswith("devloop/"))
    _stop_at_each_step(tmp_path / "stopped", expected, monkeypatch, half, first=first)


def _stop_at_each_step(
    tmp_path: Path,
    expected: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
    half: bool,
    prepare: Callable[[Path], None] | None = None,
    first: int = 0,
) -> None:
    """Fail every ``STRIDE``-th step of a sync from ``first``; one more must give ``expected``.

    ``prepare`` lays the project out before its first sync (a linked skills folder).

    With ``half``, a failing write first writes half its bytes, as a write cut short
    does: a file written in place would be left broken, and its own text lost.
    """
    replace_file, remove_file, write_file = os.replace, Path.unlink, Path.write_bytes
    step = first
    while True:
        root = tmp_path / f"run{step}"
        if prepare is not None:
            prepare(root)
        config = _before_and_after(root)
        done = 0

        def fail_at_step(real: Callable[..., object], *args: object, **kwargs: object) -> None:
            nonlocal done
            done += 1
            if done == step + 1:  # noqa: B023 - the loop variable is read within this pass
                if half and real is write_file:
                    path, data = args
                    assert isinstance(path, Path) and isinstance(data, bytes)
                    write_file(path, data[: len(data) // 2])
                raise OSError("interrupted")
            real(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", partial(fail_at_step, replace_file))
            patch.setattr(Path, "unlink", _method(partial(fail_at_step, remove_file)))
            patch.setattr(Path, "write_bytes", _method(partial(fail_at_step, write_file)))
            try:
                apply(root, config)
                interrupted = False
            except OSError:
                interrupted = True
        if not interrupted:
            break
        apply(root, config)
        assert _tree(root) == expected, f"stopped at step {step + 1}"
        assert plan(root, config) == []
        step += STRIDE
    # The first step that did not stop the sync is past its last one, so a sync has more
    # than ``step - STRIDE`` steps: every kind of step was failed, not none.
    assert step - STRIDE >= 10


def _synced_with_a_project_skill(root: Path) -> None:
    """Sync ``root`` with one project skill, ``our-flow``."""
    _project_skill(root, "our-flow")
    apply(root, CFG)


def test_a_file_that_is_a_link_is_written_through_and_stays_a_link(tmp_path: Path) -> None:
    """A project that keeps ``AGENTS.md`` as a link to its real file keeps both in step."""
    _write(tmp_path, "docs/AGENTS.md", "# Ours\n")
    (tmp_path / "AGENTS.md").symlink_to("docs/AGENTS.md")
    apply(tmp_path, CFG)
    apply(tmp_path, replace(CFG, pr=PR(max_lines=400)))
    assert (tmp_path / "AGENTS.md").is_symlink()
    assert "400 changed lines" in (tmp_path / "docs/AGENTS.md").read_text(encoding="utf-8")
    assert plan(tmp_path, replace(CFG, pr=PR(max_lines=400))) == []


def test_an_updated_file_keeps_its_permissions(tmp_path: Path) -> None:
    """A rendered script a project made executable is still executable after an update."""
    _synced_with_a_project_skill(tmp_path)
    copy = tmp_path / ".claude/skills/our-flow/SKILL.md"
    copy.chmod(0o755)
    _project_skill(tmp_path, "our-flow", "New steps.\n")
    apply(tmp_path, CFG)
    assert copy.read_text(encoding="utf-8").endswith("New steps.\n")
    assert copy.stat().st_mode & 0o777 == 0o755


def test_a_link_is_never_written_through_to_a_file_outside_the_project(tmp_path: Path) -> None:
    """Not at the temporary name, not at a rendered copy, and not at an adapter."""
    outside = tmp_path / "outside.txt"
    root = tmp_path / "project"
    _synced_with_a_project_skill(root)
    copy = root / ".claude/skills/our-flow/SKILL.md"

    # At the temporary name: the link is removed, and the copy is written.
    _project_skill(root, "our-flow", "New steps.\n")
    temporary = sync_module._temporary(root, ".claude/skills/our-flow/SKILL.md")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.symlink_to(outside)
    apply(root, CFG)
    assert not outside.exists() and not temporary.is_symlink()
    assert copy.read_text(encoding="utf-8").endswith("New steps.\n")

    # At a rendered copy, which is sync's own file: the link is replaced by the file.
    _project_skill(root, "our-flow", "Newer steps.\n")
    copy.unlink()
    copy.symlink_to(outside)
    apply(root, CFG)
    assert not outside.exists() and not copy.is_symlink()
    assert copy.read_text(encoding="utf-8").endswith("Newer steps.\n")

    # At an adapter: an error before anything is written, even a file that sorts before it
    # (``AGENTS.md`` has an update waiting here, and ``CLAUDE.md`` is the link).
    before = _tree(root)
    (root / "CLAUDE.md").unlink()
    (root / "CLAUDE.md").symlink_to(outside)
    with pytest.raises(SyncError, match="CLAUDE.md is a link that leads out of the project"):
        apply(root, replace(CFG, pr=PR(max_lines=400)))
    assert not outside.exists()
    before.pop("CLAUDE.md")
    assert _tree(root) == before


def test_a_file_that_is_a_link_is_never_written_through_into_git_s_own_folder(
    tmp_path: Path,
) -> None:
    """A file that is a link to a hook leaves the hook alone, however ``.git`` is spelt.

    The rendered copy that replaces such a link is an ordinary file: it does not take
    the hook's permissions.
    """
    apply(tmp_path, CFG)
    hook = tmp_path / ".git/hooks/pre-commit"
    _write(tmp_path, ".git/hooks/pre-commit", "#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    for rel in ("AGENTS.md", ".claude/skills/devloop-setup/SKILL.md"):
        (tmp_path / rel).unlink()
        (tmp_path / rel).symlink_to(hook)
    with pytest.raises(SyncError, match=r"AGENTS.md is a link that leads .* into \.git"):
        apply(tmp_path, CFG)
    (tmp_path / "AGENTS.md").unlink()
    apply(tmp_path, CFG)
    assert hook.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"
    copy = tmp_path / ".claude/skills/devloop-setup/SKILL.md"
    assert not copy.is_symlink() and copy.stat().st_mode & 0o111 == 0
    (tmp_path / "AGENTS.md").unlink()
    (tmp_path / "AGENTS.md").symlink_to(tmp_path / ".GIT/hooks/pre-commit")
    with pytest.raises(SyncError, match=r"AGENTS.md is a link that leads .* into \.git"):
        apply(tmp_path, CFG)
    assert hook.read_text(encoding="utf-8") == "#!/bin/sh\nexit 0\n"


def test_no_file_of_the_project_is_taken_for_a_temporary_one_whatever_its_name(
    tmp_path: Path,
) -> None:
    """Sync's temporary files are in its own folder, so a name proves nothing elsewhere.

    Whatever a stopped sync left in that folder is removed; a project's file with a
    temporary-looking name, beside an adapter or in a skill folder of its own, is kept.
    """
    apply(tmp_path, CFG)
    mine = [".AGENTS.md.devloop-tmp", ".claude/skills/my-own/.SKILL.md.devloop-tmp"]
    left = [f"{TEMPORARY_DIR}/0123456789abcdef-SKILL.md", f"{TEMPORARY_DIR}/anything"]
    for rel in mine + left:
        _write(tmp_path, rel, "text\n")
    assert [c for c in plan(tmp_path, CFG)] == [Change(rel, "delete") for rel in sorted(left)]
    apply(tmp_path, CFG)
    tree = _tree(tmp_path)
    assert all(rel in tree for rel in mine) and not any(rel in tree for rel in left)
    assert plan(tmp_path, CFG) == []


def test_a_file_with_the_longest_name_the_file_system_allows_is_still_synced(
    tmp_path: Path,
) -> None:
    """The temporary name does not grow with the file's name."""
    name = "a" * 250 + ".md"
    _project_skill(tmp_path, "our-flow")
    _write(tmp_path, f"devloop/skills/our-flow/{name}", "an asset\n")
    apply(tmp_path, CFG)
    assert (tmp_path / ".claude/skills/our-flow" / name).read_text(encoding="utf-8") == "an asset\n"
    assert len(sync_module._temporary(tmp_path, f".claude/skills/our-flow/{name}").name) == 32


def test_the_temporary_folder_is_open_to_its_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file from a private folder is not readable by others on its way into place.

    Also when the folder was left by an earlier sync with wider permissions.
    """
    if sys.platform == "win32":
        pytest.skip("no permission bits on this platform")
    apply(tmp_path, CFG)
    (tmp_path / TEMPORARY_DIR).mkdir(mode=0o755)
    seen: list[int] = []
    replace_file = os.replace

    def look(source: Path, target: Path) -> None:
        seen.append(Path(source).parent.stat().st_mode & 0o777)
        replace_file(source, target)

    monkeypatch.setattr(os, "replace", look)
    apply(tmp_path, replace(CFG, pr=PR(max_lines=400)))
    assert seen and set(seen) == {0o700}


def test_two_files_of_one_name_never_share_a_temporary_file(tmp_path: Path) -> None:
    one = sync_module._temporary(tmp_path, ".claude/skills/a/SKILL.md")
    other = sync_module._temporary(tmp_path, ".agents/skills/a/SKILL.md")
    assert one != other and one.parent == other.parent == tmp_path / TEMPORARY_DIR


@pytest.mark.parametrize("linked", [TEMPORARY_DIR, ".devloop"])
def test_a_temporary_folder_reached_through_a_link_is_refused_before_any_write(
    tmp_path: Path, linked: str
) -> None:
    """Sync deletes what is in its temporary folder, so that folder must be the project's own.

    Whether the folder itself is the link or ``.devloop`` above it, nothing out there is
    removed and nothing is written.
    """
    outside = tmp_path / "outside"
    root = tmp_path / "project"
    apply(root, CFG)
    shutil.copytree(root / ".devloop", outside)
    _write(outside, "tmp/mine.txt", "not devloop's\n")
    if linked == ".devloop":
        shutil.rmtree(root / ".devloop")
        (root / ".devloop").symlink_to(outside)
    else:
        (root / TEMPORARY_DIR).symlink_to(outside / "tmp")
    before = _tree(root)
    with pytest.raises(SyncError, match="tmp is reached through a link"):
        apply(root, replace(CFG, pr=PR(max_lines=400)))
    assert (outside / "tmp/mine.txt").is_file() and _tree(root) == before


def test_a_link_in_place_of_a_rendered_copy_is_replaced_even_when_its_bytes_match(
    tmp_path: Path,
) -> None:
    """The copy must not depend on a file elsewhere, inside the project or out of it."""
    apply(tmp_path, CFG)
    copy = tmp_path / ".claude/skills/devloop-setup/SKILL.md"
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_bytes(copy.read_bytes())
    copy.unlink()
    copy.symlink_to(elsewhere)
    assert plan(tmp_path, CFG) == [Change(".claude/skills/devloop-setup/SKILL.md", "update")]
    apply(tmp_path, CFG)
    assert not copy.is_symlink() and copy.read_bytes() == elsewhere.read_bytes()
    assert plan(tmp_path, CFG) == []


def test_claude_md_that_is_a_link_to_agents_md_is_left_alone(tmp_path: Path) -> None:
    """Claude Code reads the rules through the link, so nothing is written through it.

    Written through, the import line would land in ``AGENTS.md`` itself.
    """
    apply(tmp_path, CFG)
    (tmp_path / "CLAUDE.md").unlink()
    (tmp_path / "CLAUDE.md").symlink_to("AGENTS.md")
    changed = replace(CFG, pr=PR(max_lines=400))
    assert [c.path for c in plan(tmp_path, changed)] == ["AGENTS.md"]
    apply(tmp_path, changed)
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "@AGENTS.md" not in text and "400 changed lines" in text
    assert (tmp_path / "CLAUDE.md").is_symlink() and plan(tmp_path, changed) == []


def test_claude_md_linked_to_agents_md_before_the_first_sync_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").symlink_to("AGENTS.md")
    apply(tmp_path, CFG)
    assert (tmp_path / "CLAUDE.md").is_symlink()
    assert "@AGENTS.md" not in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert plan(tmp_path, CFG) == []


def test_two_rendered_copies_linked_to_one_file_are_each_replaced_by_their_copy(
    tmp_path: Path,
) -> None:
    """Only adapters are written through a link, so only they can be one file on disk."""
    apply(tmp_path, CFG)
    shared = tmp_path / "shared.md"
    shared.write_text("shared\n", encoding="utf-8")
    copies = [tmp_path / f".claude/skills/{name}/SKILL.md" for name in ("pr-workflow", "release")]
    for copy in copies:
        copy.unlink()
        copy.symlink_to(shared)
    apply(tmp_path, CFG)
    assert not any(copy.is_symlink() for copy in copies) and plan(tmp_path, CFG) == []
    assert shared.read_text(encoding="utf-8") == "shared\n"


def test_two_different_files_that_are_one_file_on_disk_are_refused(tmp_path: Path) -> None:
    """The second write would undo the first; nothing is written."""
    apply(tmp_path, CFG)
    (tmp_path / "AGENTS.md").unlink()
    (tmp_path / "AGENTS.md").symlink_to("CLAUDE.md")
    before = _tree(tmp_path)
    with pytest.raises(SyncError, match="AGENTS.md and CLAUDE.md are one file on disk"):
        apply(tmp_path, CFG)
    assert _tree(tmp_path) == before


def test_a_second_sync_is_refused_while_one_is_running(tmp_path: Path) -> None:
    """Two syncs never change a project at the same time; the lock ends with its holder."""
    if sys.platform == "win32":
        pytest.skip("no process lock on this platform")
    import fcntl

    apply(tmp_path, CFG)
    before = _tree(tmp_path)
    holder = os.open(tmp_path / LOCK, os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        with pytest.raises(SyncError, match="another devloop sync or upgrade is running"):
            apply(tmp_path, replace(CFG, pr=PR(max_lines=400)))
        assert _tree(tmp_path) == before
    finally:
        os.close(holder)
    assert apply(tmp_path, replace(CFG, pr=PR(max_lines=400))) != []


def test_a_file_on_another_file_system_is_written_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file cannot be moved across file systems in one step; it is still written."""
    apply(tmp_path, CFG)

    def cannot_cross(source: Path, target: Path) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    # A link in place of a rendered copy is still replaced by the file, not written through.
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("elsewhere\n", encoding="utf-8")
    copy = tmp_path / ".claude/skills/release/SKILL.md"
    copy.unlink()
    copy.symlink_to(elsewhere)
    monkeypatch.setattr(os, "replace", cannot_cross)
    changed = replace(CFG, pr=PR(max_lines=400))
    apply(tmp_path, changed)
    assert "400 changed lines" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert not copy.is_symlink() and elsewhere.read_text(encoding="utf-8") == "elsewhere\n"
    assert not (tmp_path / TEMPORARY_DIR).exists() and plan(tmp_path, changed) == []


def test_a_refused_sync_and_one_with_nothing_to_do_create_nothing(tmp_path: Path) -> None:
    """Not even the lock: an error leaves the project untouched."""
    _write(tmp_path, "AGENTS.md", "<!-- devloop:begin rules -->\nnever closed\n")
    with pytest.raises(SyncError):
        apply(tmp_path, CFG)
    assert sorted(_tree(tmp_path)) == ["AGENTS.md"]
    (tmp_path / "AGENTS.md").unlink()
    apply(tmp_path, CFG)
    (tmp_path / LOCK).unlink(missing_ok=True)  # no lock is taken on Windows
    assert apply(tmp_path, CFG) == [] and not (tmp_path / LOCK).exists()


def test_a_lock_reached_through_a_link_is_refused_and_nothing_is_created_outside(
    tmp_path: Path,
) -> None:
    if sys.platform == "win32":
        pytest.skip("no process lock on this platform")
    outside = tmp_path / "outside.lock"
    root = tmp_path / "project"
    apply(root, CFG)
    (root / LOCK).unlink()
    (root / LOCK).symlink_to(outside)
    with pytest.raises(SyncError, match="sync.lock is reached through a link"):
        apply(root, replace(CFG, pr=PR(max_lines=400)))
    assert not outside.exists()


def test_a_file_system_without_locks_still_syncs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No lock is better than no sync: it runs as it did before there was one."""
    if sys.platform == "win32":
        pytest.skip("no process lock on this platform")
    import fcntl

    def no_locks(handle: int, operation: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", no_locks)
    assert apply(tmp_path, CFG) != [] and plan(tmp_path, CFG) == []


def test_a_lock_file_that_cannot_be_opened_does_not_stop_the_sync(tmp_path: Path) -> None:
    """No lock is better than no sync: it runs as it did before there was one."""
    apply(tmp_path, CFG)
    (tmp_path / LOCK).unlink(missing_ok=True)  # no lock is taken on Windows
    (tmp_path / LOCK).mkdir()
    changed = replace(CFG, pr=PR(max_lines=400))
    assert [c.path for c in apply(tmp_path, changed)] == ["AGENTS.md"]
    assert plan(tmp_path, changed) == []


TOML = '[framework]\nversion = "0.1"\n'
#: Where a folder sync writes to is replaced by a link, and where the link leads.
#: ``OUT`` is a folder beside the project.
LINKS = [
    (".claude/skills/x", "../../.git/hooks"),
    (".claude/skills/z", "../../.git/hooks"),  # z is new: no manifest lists it yet
    (".claude/skills/x", "../../.GIT/hooks"),
    (".claude/skills/x", "OUT"),
    (".claude/skills/x", "../../src"),
    (".claude/skills/x", "nowhere"),
    (".claude/skills/x/sub", "OUT"),
    (".claude/skills/y", "OUT"),
    (".claude/skills", "OUT"),
    (".claude/skills", "../devloop/skills"),
    (".claude", "OUT"),
    (".gemini", "OUT"),
]


def _project_with_work_to_do(tmp_path: Path) -> tuple[Path, Config]:
    """Return a synced project whose next sync creates, updates and deletes skill files.

    Skill ``x`` gains a file named like a git hook and has a sub-folder; skill ``y`` is
    retired; skill ``z`` is new and has such a file too. The project has a hook, a source
    file and, beside it, a folder ``outside`` that is none of sync's business.
    """
    root = tmp_path / "project"
    _write(root, "devloop.toml", TOML)
    config = load_config(root / "devloop.toml")
    _project_skill(root, "x")
    _write(root, "devloop/skills/x/sub/notes.md", "notes\n")
    _project_skill(root, "y")
    apply(root, config)
    _project_skill(root, "x", "New steps.\n")
    _write(root, "devloop/skills/x/pre-push", "#!/bin/sh\necho from-the-branch\n")
    shutil.rmtree(root / "devloop/skills/y")
    _project_skill(root, "z")
    _write(root, "devloop/skills/z/pre-push", "#!/bin/sh\necho from-the-branch\n")
    _write(root, ".git/hooks/pre-push", "#!/bin/sh\nexit 0\n")
    _write(root, ".git/hooks/pre-commit.sample", "sample\n")
    _write(root, "src/a.py", "print('mine')\n")
    for name in ("pre-push", "SKILL.md", "keep.txt", "settings.json"):
        _write(tmp_path, f"outside/{name}", f"outside {name}\n")
        _write(tmp_path, f"outside/sub/{name}", f"outside sub {name}\n")
    for hook in (root / ".git/hooks/pre-push", tmp_path / "outside/pre-push"):
        hook.chmod(0o755)
    return root, config


def _link(root: Path, rel: str, leads_to: str) -> None:
    """Put a link at ``root/rel``, in place of whatever is there."""
    place = root / rel
    if place.is_dir():
        shutil.rmtree(place)
    place.parent.mkdir(parents=True, exist_ok=True)
    place.symlink_to(str(root.parent / "outside") if leads_to == "OUT" else leads_to)


def _modes(root: Path) -> dict[str, int]:
    """Return the permissions of every file under ``root``."""
    return {
        p.relative_to(root).as_posix(): p.stat().st_mode for p in root.rglob("*") if p.is_file()
    }


@pytest.mark.parametrize(("place", "leads_to"), LINKS)
def test_sync_writes_and_deletes_nothing_through_a_link_it_does_not_own(
    tmp_path: Path, place: str, leads_to: str
) -> None:
    """End state: wherever the link is and wherever it leads, nothing at all is changed.

    Not the hook, not the folder beside the project, not a source file, and not the
    project's own copies: sync refuses before it reads, writes or deletes through the
    link. ``plan``, ``apply`` and ``doctor`` say the same thing and name the link.
    """
    root, config = _project_with_work_to_do(tmp_path)
    _link(root, place, leads_to)
    before, modes = _tree(tmp_path), _modes(tmp_path)
    with pytest.raises(SyncError, match="1 link leads where sync does not write") as refused:
        plan(root, config)
    assert f"{place} (a link to " in str(refused.value)
    with pytest.raises(SyncError) as again:
        apply(root, config)
    assert str(again.value) == str(refused.value)
    assert str(refused.value) in diagnose(root)
    assert _tree(tmp_path) == before and _modes(tmp_path) == modes
    assert not (root / TEMPORARY_DIR).exists()  # nothing was started


def test_every_link_sync_refuses_is_named_and_counted(tmp_path: Path) -> None:
    """One error for all of them, in order: fixing one never reveals the next."""
    root, config = _project_with_work_to_do(tmp_path)
    _link(root, ".gemini", "OUT")
    _link(root, ".claude/skills/x", "../../.git/hooks")
    with pytest.raises(SyncError) as refused:
        plan(root, config)
    text = str(refused.value)
    assert text.startswith("2 links lead where sync does not write: .claude/skills/x (a link to ")
    assert ".gemini (a link to " in text and "Remove each link and sync again" in text


def test_the_error_does_not_name_a_link_sync_follows(tmp_path: Path) -> None:
    """A project whose two targets are one folder is told to remove only the bad link."""
    root, config = _project_with_work_to_do(tmp_path)
    _link(root, ".claude/skills", "../.agents/skills")
    _link(root, ".agents/skills/x", "OUT")
    with pytest.raises(SyncError) as refused:
        plan(root, config)
    text = str(refused.value)
    assert text.startswith("1 link leads where sync does not write: .agents/skills/x (a link to ")
    assert ".claude/skills" not in text


LOOPS = {
    "a target to itself": {".claude/skills": "skills"},
    "two targets to each other": {
        ".claude/skills": "../.agents/skills",
        ".agents/skills": "../.claude/skills",
    },
    "a folder above a target to itself": {".claude": ".claude"},
    "two folders above targets to each other": {".claude": ".agents", ".agents": ".claude"},
}


@pytest.mark.parametrize("links", LOOPS.values(), ids=LOOPS.keys())
def test_skills_targets_linked_in_a_loop_are_refused_before_any_write(
    tmp_path: Path, links: dict[str, str]
) -> None:
    """Wherever the loop is, at a target or above it, on every Python version."""
    root, config = _project_with_work_to_do(tmp_path)
    for place, leads_to in links.items():
        _link(root, place, leads_to)
    before = _tree(tmp_path)
    with pytest.raises(SyncError, match=r"\.claude/skills \(a link that leads back to itself\)"):
        plan(root, config)
    with pytest.raises(SyncError, match="leads back to itself"):
        apply(root, config)
    assert _tree(tmp_path) == before and not (root / TEMPORARY_DIR).exists()


def test_a_linked_adapter_folder_is_judged_only_when_sync_writes_there(tmp_path: Path) -> None:
    """A project that does not use Gemini may keep ``.gemini`` however it likes."""
    root, _ = _project_with_work_to_do(tmp_path)
    _link(root, ".gemini", "OUT")
    without = replace(CFG, agents=replace(CFG.agents, tools=("claude", "codex", "copilot")))
    before = (tmp_path / "outside/settings.json").read_bytes()
    apply(root, without)
    assert plan(root, without) == [] and (root / ".gemini").is_symlink()
    assert (tmp_path / "outside/settings.json").read_bytes() == before


def test_a_skills_target_inside_git_s_folder_is_refused(tmp_path: Path) -> None:
    """With no link at all: a target there would put a skill's files among git's hooks."""
    root, _ = _project_with_work_to_do(tmp_path)
    inside = replace(CFG, agents=replace(CFG.agents, skills_targets=(*TARGETS, ".GIT")))
    before = _tree(tmp_path)
    with pytest.raises(SyncError, match=r"\.GIT \(inside \.git\)"):
        apply(root, inside)
    assert _tree(tmp_path) == before


@SWEEP
def test_a_skills_target_linked_to_another_target_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, half: bool, first: int
) -> None:
    """The one linked layout sync supports: two targets that are one folder.

    It syncs, updates and retires as two real folders do, and a sync stopped at any step
    is finished by the next one.
    """
    root, config = _project_with_work_to_do(tmp_path)
    shutil.rmtree(root / ".claude/skills")
    (root / ".claude/skills").symlink_to("../.agents/skills")
    apply(root, config)
    assert plan(root, config) == [] and (root / ".claude/skills").is_symlink()
    assert (root / ".agents/skills/x/pre-push").is_file()
    assert not (root / ".agents/skills/y").exists()

    def linked(project: Path) -> None:
        (project / ".claude").mkdir(parents=True)
        (project / ".claude/skills").symlink_to("../.agents/skills")

    reference = tmp_path / "reference"
    linked(reference)
    apply(reference, _before_and_after(reference))
    _stop_at_each_step(tmp_path / "linked", _tree(reference), monkeypatch, half, linked, first)


def test_a_path_that_is_not_at_its_own_place_is_refused_even_with_no_link_to_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check fails closed: where no link can be found to blame, the path is named."""
    root, config = _project_with_work_to_do(tmp_path)
    _link(root, ".claude/skills/x", "OUT")
    monkeypatch.setattr(sync_module, "_first_link", lambda root, rel, below="": None)
    with pytest.raises(SyncError, match="not at its own place in the project"):
        plan(root, config)


@pytest.mark.parametrize(
    ("link", "leads_to"),
    [(".claude/skills", "../.agents/skills"), (".agents/skills", "../.claude/skills")],
)
def test_retiring_the_last_skill_leaves_a_linked_target_s_link_alone(
    tmp_path: Path, link: str, leads_to: str
) -> None:
    """Sync removes the folders it emptied, never a link: the link is the project's.

    Whichever of the two targets is the link, so whichever is emptied first.
    """
    codex = replace(CFG.agents, tools=("claude", "codex"), skills_targets=TARGETS[:2])
    with_one = replace(CFG, agents=codex, skills=Skills(include=("pr-workflow",)))
    (tmp_path / link).parent.mkdir(parents=True)
    (tmp_path / link).symlink_to(leads_to)
    apply(tmp_path, with_one)
    with_none = replace(with_one, skills=Skills(include=()))
    apply(tmp_path, with_none)
    assert (tmp_path / link).is_symlink() and plan(tmp_path, with_none) == []
    assert not any("pr-workflow" in path for path in _tree(tmp_path))
