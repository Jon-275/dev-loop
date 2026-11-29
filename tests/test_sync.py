"""Tests for ``devloop sync``: one source rendered into every tool's location."""

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from devloop.config import PR, Agents, Config, Skills
from devloop.sync import IGNORE, MANIFEST, Change, SyncError, apply, plan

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
    assert (tmp_path / IGNORE).read_text(encoding="utf-8") == "notes/\n"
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


def test_a_sync_stopped_at_any_step_is_finished_by_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End state: after any interruption, one more sync gives the uninterrupted result.

    Every write and delete is failed in turn. Whatever the stopped sync left, the next
    one must leave no rendered copy of a retired skill, no temporary file, and nothing
    for ``plan`` to do.
    """
    reference = tmp_path / "reference"
    after = _before_and_after(reference)
    apply(reference, after)
    expected = _tree(reference)
    assert not any("old-skill" in path for path in expected if not path.startswith("devloop/"))

    for half in (False, True):
        _stop_at_each_step(tmp_path / f"half-{half}", expected, monkeypatch, half)


def _stop_at_each_step(
    tmp_path: Path, expected: dict[str, bytes], monkeypatch: pytest.MonkeyPatch, half: bool
) -> None:
    """Fail each step of a sync in turn; one more sync must give ``expected``.

    With ``half``, a failing write first writes half its bytes, as a write cut short
    does: a file written in place would be left broken, and its own text lost.
    """
    replace_file, remove_file, write_file = os.replace, Path.unlink, Path.write_bytes
    step = 0
    while True:
        root = tmp_path / f"run{step}"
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
        step += 1
    assert step > 10  # every kind of step was failed, not none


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
    temporary = copy.with_name(".SKILL.md.devloop-tmp")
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


def test_only_a_temporary_file_beside_a_file_sync_owns_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project's own file is kept whatever its name; sync's leftovers are all found.

    Sync's own: beside a rendered copy, beside the file a linked adapter names, and beside
    the adapter of a tool that is no longer configured.
    """
    _write(tmp_path, "docs/AGENTS.md", "# Ours\n")
    (tmp_path / "AGENTS.md").symlink_to("docs/AGENTS.md")
    apply(tmp_path, CFG)
    mine = [
        ".claude/skills/my-own/.draft.devloop-tmp",
        ".claude/skills/devloop-setup/x.devloop-tmp",
    ]
    (tmp_path / ".gemini/settings.json").rename(tmp_path / "docs/gemini.json")
    (tmp_path / ".gemini/settings.json").symlink_to("../docs/gemini.json")
    left = [
        ".claude/skills/devloop-setup/.SKILL.md.devloop-tmp",
        "docs/.AGENTS.md.devloop-tmp",
        ".gemini/.settings.json.devloop-tmp",
        "docs/.gemini.json.devloop-tmp",
    ]
    _write(tmp_path, mine[0], "my draft\n")
    for rel in left:
        _write(tmp_path, rel, "half")
    without_gemini = replace(CFG, agents=replace(CFG.agents, tools=("claude", "codex")))
    assert {c.path for c in plan(tmp_path, without_gemini) if c.action == "delete"} >= set(left)
    apply(tmp_path, without_gemini)
    tree = _tree(tmp_path)
    assert not any(rel in tree for rel in left) and mine[0] in tree
    # A stray file in a rendered skill's folder is still drift, as before, whatever its name.
    _write(tmp_path, mine[1], "stray\n")
    assert Change(mine[1], "delete") in plan(tmp_path, without_gemini)


def test_a_temporary_file_left_for_a_skill_that_was_then_retired_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next sync removes it even when it no longer writes the file it stood for."""
    apply(tmp_path, CFG)
    _project_skill(tmp_path, "new-skill")
    replace_file = os.replace

    def fail_for_the_new_skill(source: Path, target: Path) -> None:
        if "new-skill" in str(target):
            raise OSError("interrupted")
        replace_file(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_for_the_new_skill)
        with pytest.raises(OSError, match="interrupted"):
            apply(tmp_path, CFG)
    assert any(path.endswith(".devloop-tmp") for path in _tree(tmp_path))
    shutil.rmtree(tmp_path / "devloop/skills/new-skill")
    assert any(change.path.endswith(".devloop-tmp") for change in plan(tmp_path, CFG))
    apply(tmp_path, CFG)
    assert not any(".devloop-tmp" in path or "new-skill" in path for path in _tree(tmp_path))
    assert plan(tmp_path, CFG) == []
