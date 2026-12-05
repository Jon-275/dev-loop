"""Tests for ``devloop release-notes`` and ``devloop release-due``: when a release is due.

The end state under test: a commit is released only when it changed the version, the
version is ``X.Y.Z``, no tag has it and the changelog has its section; in every other
case nothing is marked for release.
"""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pytest
from review_helpers import run

from devloop import cli, release
from devloop import git as gitmod

CHANGELOG = """\
# Changelog

## [Unreleased]

### Added

## 1.4.0 - 2026-03-02

### Added

- **A new thing.** It does this.
  A second line.

### Fixed

- A fix.

## 1.3.9 - 2026-02-01

### Fixed

- An older fix.
"""
NOTES = "### Added\n\n- **A new thing.** It does this.\n  A second line.\n\n### Fixed\n\n- A fix.\n"


def test_the_notes_are_exactly_the_section_up_to_the_next_heading() -> None:
    assert release.notes(CHANGELOG, "1.4.0") == NOTES
    assert release.notes(CHANGELOG, "1.3.9") == "### Fixed\n\n- An older fix.\n"


@pytest.mark.parametrize(
    ("changelog", "reason"),
    [
        (CHANGELOG.replace("## 1.4.0 - 2026-03-02", "## 1.4.1 - 2026-03-02"), "has no"),
        (CHANGELOG.replace("## 1.4.0 - 2026-03-02", "## 1.4.0"), "has no"),
        (CHANGELOG.replace("## 1.4.0 - 2026-03-02", "## [1.4.0] - 2026-03-02"), "has no"),
        (CHANGELOG.replace("## 1.4.0 - 2026-03-02", "### 1.4.0 - 2026-03-02"), "has no"),
        (CHANGELOG.replace("1.3.9", "1.4.0"), "2 sections"),
        ("## 1.4.0 - 2026-03-02\n\n\n## 1.3.9 - 2026-02-01\n\n- x\n", "is empty"),
        ("", "has no"),
    ],
)
def test_a_changelog_without_one_section_for_the_version_is_refused(
    changelog: str, reason: str
) -> None:
    with pytest.raises(release.ReleaseError, match=reason):
        release.notes(changelog, "1.4.0")


@pytest.mark.parametrize(
    "body",
    [
        "### Added\n\n### Fixed\n",
        "### Added\n\n\n### Changed\n\n### Fixed\n\n",
        "### Added\n   \n#### Deeper\n",
    ],
)
def test_a_section_with_headings_but_no_entry_is_refused(body: str) -> None:
    """Empty ``###`` headings are not release notes: some line must not be a heading."""
    changelog = f"## 1.4.0 - 2026-03-02\n\n{body}\n## 1.3.9 - 2026-02-01\n\n- An older fix.\n"
    with pytest.raises(release.ReleaseError, match="has no entry"):
        release.notes(changelog, "1.4.0")
    with pytest.raises(release.ReleaseError, match="has no entry"):
        release.due("1.4.0", "1.3.9", set(), changelog)


def test_a_section_with_an_entry_under_one_heading_is_kept_whole() -> None:
    changelog = "## 1.4.0 - 2026-03-02\n\n### Added\n\n### Fixed\n\n- A fix.\n"
    assert release.notes(changelog, "1.4.0") == "### Added\n\n### Fixed\n\n- A fix.\n"


def test_a_version_is_not_matched_inside_another() -> None:
    """``1.4.0`` is not the section of ``11.4.0`` or ``1.4.01``: the dots are literal too."""
    for other in ("11.4.0", "1.4.01", "1x4.0"):
        with pytest.raises(release.ReleaseError, match="has no"):
            release.notes(CHANGELOG.replace("## 1.4.0 -", f"## {other} -"), "1.4.0")


@pytest.mark.parametrize(
    "version",
    ["1.4.0rc1", "1.4.0-rc.1", "1.4.0.dev0", "1.4", "v1.4.0", "1.4.0 ", "01.4.0", "1.4.x", "", "1"],
)
def test_a_pre_release_or_malformed_version_is_refused(version: str) -> None:
    with pytest.raises(release.ReleaseError, match="must be X.Y.Z"):
        release.check_version(version)
    with pytest.raises(release.ReleaseError, match="must be X.Y.Z"):
        release.due(version, "1.3.9", set(), CHANGELOG.replace("1.4.0", version))
    with pytest.raises(release.ReleaseError, match="must be X.Y.Z"):
        release.notes(CHANGELOG, version)


def test_a_version_is_unreleased_until_its_tag_exists() -> None:
    assert release.unreleased("1.4.0", {"v1.3.9", "1.4.0", "v1.4.0-rc1", "v11.4.0"})
    assert not release.unreleased("1.4.0", {"v1.3.9", "v1.4.0"})


def test_a_changed_version_with_no_tag_and_a_section_is_due() -> None:
    expected = release.Release("1.4.0", "v1.4.0", NOTES)
    assert release.due("1.4.0", "1.3.9", {"v1.3.9"}, CHANGELOG) == expected
    assert release.due("1.4.0", None, set(), CHANGELOG) == expected


def test_nothing_is_due_when_the_tag_exists_or_the_version_did_not_change() -> None:
    assert release.due("1.4.0", "1.3.9", {"v1.3.9", "v1.4.0"}, CHANGELOG) is None
    assert release.due("1.4.0", "1.4.0", {"v1.3.9"}, CHANGELOG) is None
    # An unchanged version is not judged at all: no error for one that could not be released.
    assert release.due("1.5.0.dev0", "1.5.0.dev0", set(), CHANGELOG) is None


def test_a_changed_version_without_a_section_is_refused_not_skipped() -> None:
    with pytest.raises(release.ReleaseError, match="has no '## 1.5.0 - <YYYY-MM-DD>' section"):
        release.due("1.5.0", "1.4.0", {"v1.4.0"}, CHANGELOG)


def test_the_project_version_is_read_from_pyproject() -> None:
    assert release.project_version('[project]\nname = "x"\nversion = "1.4.0"\n') == "1.4.0"
    assert release.project_version('[project]\nname = "x"\n') is None
    assert release.project_version("[tool.x]\n") is None
    with pytest.raises(release.ReadError, match="not valid TOML"):
        release.project_version("[project\n")


# The commands, against a real repository with a remote.


def _commit(root: Path, version: str, message: str, changelog: str = CHANGELOG) -> None:
    (root / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
    (root / "CHANGELOG.md").write_text(changelog)
    (root / "devloop.toml").write_text('[framework]\nversion = "0.1"\n')
    (root / "note.txt").write_text(message)
    run(root, "add", "-A")
    run(root, "commit", "-q", "-m", message)


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Return a clone at 1.3.9 whose remote ``origin`` has the tag ``v1.3.9``."""
    origin, root = tmp_path / "origin.git", tmp_path / "work"
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    root.mkdir()
    run(root, "init", "-q", "-b", "main")
    run(root, "remote", "add", "origin", str(origin))
    _commit(root, "1.3.8", "start")
    _commit(root, "1.3.9", "release 1.3.9")
    run(root, "tag", "-a", "v1.3.9", "-m", "v1.3.9")
    run(root, "push", "-q", "origin", "main", "v1.3.9")
    run(root, "tag", "-d", "v1.3.9")  # the remote is asked, not the clone
    return root


def _due(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str, str]:
    """Run ``devloop release-due``; return its exit code, its outputs and the notes written."""
    outputs, notes = tmp_path / "outputs", tmp_path / "notes.md"
    outputs.write_text("")
    notes.unlink(missing_ok=True)
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    code = cli.main(["release-due", "--root", str(root), "--output", str(notes)])
    return code, outputs.read_text(), notes.read_text() if notes.exists() else ""


def test_the_commit_that_sets_a_new_version_is_due(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(project, "1.4.0", "release 1.4.0")
    assert _due(project, tmp_path, monkeypatch) == (
        0,
        "release=true\nversion=1.4.0\ntag=v1.4.0\n",
        NOTES,
    )


def test_a_push_that_leaves_the_version_alone_is_not_due(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not the released commit itself, and not the commit after an untagged version."""
    assert _due(project, tmp_path, monkeypatch) == (0, "release=false\n", "")
    _commit(project, "1.4.0", "release 1.4.0")
    _commit(project, "1.4.0", "the next change")
    assert _due(project, tmp_path, monkeypatch) == (0, "release=false\n", "")


def test_an_ordinary_push_reads_no_tags(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push that leaves the version alone is answered without the remote."""
    _commit(project, "1.3.9", "the next change")
    run(project, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    assert _due(project, tmp_path, monkeypatch) == (0, "release=false\n", "")


def test_a_version_whose_tag_exists_on_the_remote_is_not_due(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(project, "1.4.0", "release 1.4.0")
    run(project, "tag", "-a", "v1.4.0", "-m", "an annotated tag", "HEAD~1")
    run(project, "push", "-q", "origin", "v1.4.0")
    run(project, "tag", "-d", "v1.4.0")
    assert _due(project, tmp_path, monkeypatch) == (0, "release=false\n", "")


def test_a_new_version_with_no_changelog_section_fails_and_marks_nothing(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _commit(project, "1.5.0", "release 1.5.0")
    assert _due(project, tmp_path, monkeypatch) == (1, "", "")
    error = capsys.readouterr().err
    assert "the changelog has no '## 1.5.0 - <YYYY-MM-DD>' section" in error
    assert "nothing was created" in error


def test_a_new_pre_release_version_fails_and_marks_nothing(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(project, "1.4.0rc1", "pre-release", CHANGELOG.replace("1.4.0", "1.4.0rc1"))
    assert _due(project, tmp_path, monkeypatch) == (1, "", "")


def test_tags_that_cannot_be_read_are_an_error_not_an_answer(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _commit(project, "1.4.0", "release 1.4.0")
    run(project, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    assert _due(project, tmp_path, monkeypatch) == (2, "", "")
    assert "could not check: could not read the tags of origin" in capsys.readouterr().err


def test_a_checkout_without_the_parent_commit_is_an_error_not_a_release(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One commit deep, "the version changed" cannot be known, so nothing is due."""
    _commit(project, "1.4.0", "release 1.4.0")
    run(project, "push", "-q", "origin", "main")
    shallow = tmp_path / "shallow"
    origin = (tmp_path / "origin.git").as_uri()
    run(tmp_path, "clone", "-q", "--depth", "1", origin, str(shallow))
    assert _due(shallow, tmp_path, monkeypatch) == (2, "", "")


def test_release_notes_prints_the_section_of_the_project_or_the_named_version(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["release-notes", "--root", str(project)]) == 0
    assert capsys.readouterr().out == "### Fixed\n\n- An older fix.\n"
    assert cli.main(["release-notes", "--root", str(project), "--version", "1.4.0"]) == 0
    assert capsys.readouterr().out == NOTES
    assert cli.main(["release-notes", "--root", str(project), "--version", "9.9.9"]) == 1
    done = capsys.readouterr()
    assert done.out == "" and "has no '## 9.9.9 - <YYYY-MM-DD>' section" in done.err
    assert cli.main(["release-notes", "--root", str(project), "--version", "1.4.0rc1"]) == 1


# The wheel of a release: what is recorded is the file that will be uploaded, or nothing.

SHA = hashlib.sha256(b"wheel").hexdigest()
PIN = f"dev-loop==1.4.0 --hash=sha256:{SHA}"


def _built(tmp_path: Path, *names: str) -> tuple[Path, Path, dict[str, str]]:
    """Make a project at 1.4.0 with a build folder holding ``names``, and its notes file."""
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.4.0"\n')
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / ".gitignore").write_text("*")  # uv build leaves one
    for name in names:
        (dist / name).write_bytes(b"wheel")
    notes = tmp_path / "notes.md"
    notes.write_text(NOTES)
    environ = {"GITHUB_OUTPUT": str(tmp_path / "out"), "GITHUB_STEP_SUMMARY": str(tmp_path / "sum")}
    return dist, notes, environ


def test_the_pin_line_is_the_version_and_the_hash_and_nothing_else() -> None:
    assert release.wheel_name("1.4.0") == "dev_loop-1.4.0-py3-none-any.whl"
    assert release.pin_line("1.4.0", SHA) == PIN
    for version, sha in [
        ("1.4", SHA),
        ("v1.4.0", SHA),
        ("1.4.0", SHA[:-1]),
        ("1.4.0", SHA + "0"),  # 65 digits: the whole string is the hash, not its start
        ("1.4.0", SHA.upper()),
    ]:
        with pytest.raises(release.ReleaseError):
            release.pin_line(version, sha)
    with pytest.raises(release.ReleaseError):
        release.wheel_name("1.4.0rc1")


def test_the_wheel_is_recorded_with_the_hash_of_its_bytes(tmp_path: Path) -> None:
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")
    assert release.main_wheel(tmp_path, dist, notes, environ) == 0
    assert notes.read_text() == release.notes_with_pin(NOTES, PIN)
    assert notes.read_text().startswith(NOTES) and notes.read_text().endswith(f"\n\n    {PIN}\n")
    assert notes.read_text().count("--hash=sha256:") == 1
    wheel = dist / "dev_loop-1.4.0-py3-none-any.whl"
    assert (tmp_path / "out").read_text() == (
        f"wheel={wheel}\nsha256={SHA}\nname=dev_loop-1.4.0-py3-none-any.whl\n"
    )
    assert PIN in (tmp_path / "sum").read_text()
    assert [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")] == []


@pytest.mark.parametrize(
    ("names", "code", "reason"),
    [
        ((), 1, "it holds no wheel"),
        (("dev_loop-1.4.0-py3-none-any.whl", "dev_loop-1.3.9-py3-none-any.whl"), 1, "it holds"),
        (
            ("dev_loop-1.4.0-py3-none-any.whl", "dev_loop-1.4.0-cp312-cp312-linux_x86_64.whl"),
            1,
            "it holds dev_loop-1.4.0-cp312",
        ),
        (("dev_loop-1.3.9-py3-none-any.whl",), 1, "must hold the one wheel dev_loop-1.4.0-"),
        (("other-1.4.0-py3-none-any.whl",), 1, "must hold the one wheel"),
    ],
)
def test_a_build_that_is_not_this_versions_one_wheel_records_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    names: tuple[str, ...],
    code: int,
    reason: str,
) -> None:
    dist, notes, environ = _built(tmp_path, *names)
    assert release.main_wheel(tmp_path, dist, notes, environ) == code
    assert reason in capsys.readouterr().err
    assert notes.read_text() == NOTES and not (tmp_path / "out").exists()
    assert not (tmp_path / "sum").exists()


def test_what_cannot_be_read_is_an_error_and_records_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")
    assert release.main_wheel(tmp_path, tmp_path / "absent", notes, environ) == 2
    assert release.main_wheel(tmp_path, dist, tmp_path / "no-notes.md", environ) == 2
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "dev-loop"\n')
    assert release.main_wheel(tmp_path, dist, notes, environ) == 2
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.4.0"\n')
    (dist / "dev_loop-1.4.0-py3-none-any.whl").unlink()
    (dist / "dev_loop-1.4.0-py3-none-any.whl").mkdir()  # named like the wheel, not a file
    assert release.main_wheel(tmp_path, dist, notes, environ) == 2
    err = capsys.readouterr().err
    assert err.count("could not check") == 4 and "has no project.version" in err
    assert notes.read_text() == NOTES and not (tmp_path / "out").exists()


def test_notes_that_name_a_wheel_are_not_given_a_second_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")
    assert release.main_wheel(tmp_path, dist, notes, environ) == 0
    once = notes.read_text()
    (tmp_path / "out").unlink()
    assert release.main_wheel(tmp_path, dist, notes, environ) == 1
    assert "already name a wheel" in capsys.readouterr().err
    assert notes.read_text() == once and not (tmp_path / "out").exists()


def test_the_cli_records_the_wheel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    argv = ["release-wheel", "--root", str(tmp_path), "--dist", str(dist), "--notes", str(notes)]
    assert cli.main(argv) == 0
    assert PIN in notes.read_text() and f"sha256={SHA}\n" in (tmp_path / "out").read_text()


def test_the_heading_inside_a_line_is_text_and_the_notes_still_get_their_pin() -> None:
    """Only the heading as a line of its own means a pin is there; else a version strands."""
    inline = "### Changed\n\n- The notes now end with `### The wheel` and the pin.\n"
    assert release.notes_with_pin(inline, PIN).endswith(f"\n\n    {PIN}\n")
    for named in (f"{inline}\n### The wheel\n", f"{inline}\n### The wheel  \n\nmore\n"):
        with pytest.raises(release.ReleaseError, match="already name a wheel"):
            release.notes_with_pin(named, PIN)


def test_the_notes_are_replaced_by_a_rename_or_left_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A write that breaks half way never leaves the notes half written, or a draft behind."""
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")

    def refuse(src: object, dst: object) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(os, "replace", refuse)
    assert release.main_wheel(tmp_path, dist, notes, environ) == 2
    assert "the disk is full" in capsys.readouterr().err
    assert notes.read_text() == NOTES and not (tmp_path / "out").exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "dist",
        "notes.md",
        "pyproject.toml",
    ]


def test_the_job_summary_is_added_to_not_replaced(tmp_path: Path) -> None:
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")
    (tmp_path / "sum").write_text("Release v1.4.0 is due.\n")
    assert release.main_wheel(tmp_path, dist, notes, environ) == 0
    assert (tmp_path / "sum").read_text() == (
        f"Release v1.4.0 is due.\nThe wheel of this release:\n\n    {PIN}\n"
    )


def test_relative_paths_are_under_the_root_and_the_wheel_output_is_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--dist`` and ``--notes`` are read where ``pyproject.toml`` is, not where the job stands."""
    dist, notes, environ = _built(tmp_path, "dev_loop-1.4.0-py3-none-any.whl")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert release.main_wheel(tmp_path, Path("dist"), Path("notes.md"), environ) == 0
    assert notes.read_text().endswith(f"    {PIN}\n")
    outputs = dict(line.split("=", 1) for line in (tmp_path / "out").read_text().splitlines())
    assert outputs["wheel"] == str(dist / "dev_loop-1.4.0-py3-none-any.whl")
    # A relative root too: the next step runs in another directory, so the path is absolute.
    notes.write_text(NOTES)
    (tmp_path / "out").unlink()
    monkeypatch.chdir(tmp_path)
    assert release.main_wheel(Path("."), Path("dist"), Path("notes.md"), environ) == 0
    outputs = dict(line.split("=", 1) for line in (tmp_path / "out").read_text().splitlines())
    assert Path(outputs["wheel"]).is_absolute()
    assert Path(outputs["wheel"]).samefile(dist / "dev_loop-1.4.0-py3-none-any.whl")


@pytest.mark.usefixtures("hanging_git")
def test_a_tag_listing_that_hangs_is_a_read_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gitmod, "NETWORK_TIMEOUT", 0.5)
    start = time.monotonic()
    with pytest.raises(release.ReadError, match="git ls-remote did not answer within 0.5s"):
        release.remote_tags(tmp_path)
    assert time.monotonic() - start < 5


def test_a_tag_listing_never_waits_at_a_credential_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recording_git: Path
) -> None:
    """Git is told not to prompt, and no other inherited ``GIT_*`` variable reaches it."""
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    assert release.remote_tags(tmp_path) == set()
    argv = (recording_git / "argv").read_text().splitlines()
    env = (recording_git / "env").read_text().splitlines()
    assert argv == ["-C", str(tmp_path), "ls-remote", "--tags", "origin"]
    assert [line for line in env if line.startswith("GIT_")] == ["GIT_TERMINAL_PROMPT=0"]
