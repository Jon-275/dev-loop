"""The one pin: doctor holds every dev-loop ref and install of a project to one release."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from devloop import __version__
from devloop.doctor import diagnose
from devloop.init import CALLERS, Request, caller_path, init, init_callers
from devloop.pins import NO_INPUT, TAKES_WHEEL, jobs, problems, refs, repinned

REPO = Path(__file__).resolve().parents[1]
MINOR = ".".join(__version__.split(".")[:2])
TAG = f"v{__version__}"
A, B = "a" * 40, "b" * 40
PIN = f"dev-loop=={__version__} --hash=sha256:{'c' * 64}"


def _caller(workflow: str, ref: str, install: str | None, job: str = "check") -> str:
    """Return a hand-written caller of one shared workflow, in block style."""
    lines = [
        "name: x",
        "on: [pull_request]",
        "jobs:",
        f"  {job}:",
        f"    uses: Jon-275/dev-loop/.github/workflows/{workflow}@{ref}",
    ]
    if install is not None:
        lines += ["    with:", f'      devloop: "{install}"']
    return "\n".join(lines) + "\n"


def _project(root: Path, files: dict[str, str], version: str = MINOR) -> Path:
    folder = root / ".github" / "workflows"
    folder.mkdir(parents=True)
    for name, text in files.items():
        (folder / name).write_text(text, "utf-8")
    return root


def _git(ref: str) -> str:
    return f"git+https://github.com/Jon-275/dev-loop@{ref}"


@pytest.mark.parametrize("ref", [A, TAG])
def test_every_caller_init_writes_agrees_with_itself(tmp_path: Path, ref: str) -> None:
    """Callers init renders are healthy under the check, for a commit and for a tag."""
    (tmp_path / ".git").mkdir()
    names = tuple(n for n in CALLERS if n != "reviews" or ref == A)
    keys = (("gemini", "GEMINI_API_KEY"),) if ref == A else ()
    init_callers(tmp_path, Request(names, ref, "main", keys))
    assert all((tmp_path / caller_path(n)).is_file() for n in names)
    assert problems(tmp_path, MINOR) == []
    assert diagnose(tmp_path) == []


def test_dev_loops_own_workflows_name_no_remote_pin() -> None:
    """dev-loop calls its workflows locally with ``devloop: '.'``: nothing to compare."""
    assert problems(REPO, MINOR) == []


def test_no_workflows_folder_has_nothing_to_compare(tmp_path: Path) -> None:
    assert problems(tmp_path, MINOR) == []


def test_two_files_at_two_refs_are_named(tmp_path: Path) -> None:
    _project(
        tmp_path,
        {"a.yml": _caller("pr-size.yml", A, _git(A)), "b.yml": _caller("metrics.yml", B, _git(B))},
    )
    (found,) = problems(tmp_path, MINOR)
    assert "2 refs" in found and "a.yml" in found and "b.yml" in found


def test_a_tag_and_a_commit_are_two_refs(tmp_path: Path) -> None:
    """Offline, a commit and a tag cannot be told to be one release: never assumed."""
    _project(
        tmp_path,
        {"a.yml": _caller("pr-size.yml", A, _git(A)), "b.yml": _caller("base.yml", TAG, _git(TAG))},
    )
    assert any("2 refs" in p for p in problems(tmp_path, MINOR))


def test_an_install_at_another_ref_than_its_call(tmp_path: Path) -> None:
    _project(tmp_path, {"a.yml": _caller("pr-size.yml", A, _git(B))})
    found = problems(tmp_path, MINOR)
    assert any("installs devloop at" in p and "'check'" in p for p in found)


@pytest.mark.parametrize("ref", ["main", "v1.2", "", "A" * 40])
def test_a_branch_or_other_ref_is_not_a_pin(tmp_path: Path, ref: str) -> None:
    _project(tmp_path, {"a.yml": _caller("pr-size.yml", ref, _git(ref))})
    assert any("pin a commit or a release tag" in p for p in problems(tmp_path, MINOR))


@pytest.mark.parametrize(
    "install",
    [".", "dev-loop", "dev-loop>=0.14", _git(A).replace("Jon-275", "someone"), "${{ vars.X }}"],
)
def test_an_install_that_is_not_the_ref_is_named(tmp_path: Path, install: str) -> None:
    _project(tmp_path, {"a.yml": _caller("pr-size.yml", A, install)})
    found = problems(tmp_path, MINOR)
    assert found and all("a.yml" in p for p in found)


def test_a_missing_install_is_named_except_where_none_is_taken(tmp_path: Path) -> None:
    _project(
        tmp_path,
        {"a.yml": _caller("pr-size.yml", A, None), "b.yml": _caller("unapprove.yml", A, None)},
    )
    (found,) = problems(tmp_path, MINOR)
    assert "no `devloop` input" in found and "a.yml" in found
    assert NO_INPUT == {"unapprove.yml"}


@pytest.mark.parametrize("workflow", sorted(TAKES_WHEEL))
def test_the_wheel_pin_is_taken_where_decision_0013_allows_it(
    tmp_path: Path, workflow: str
) -> None:
    _project(tmp_path, {"a.yml": _caller(workflow, A, PIN)})
    assert problems(tmp_path, MINOR) == []


def test_the_wheel_pin_elsewhere_is_named(tmp_path: Path) -> None:
    """Any other shared workflow would ask a package index for an unregistered name."""
    _project(tmp_path, {"a.yml": _caller("base.yml", A, PIN)})
    assert any("decision 0013" in p for p in problems(tmp_path, MINOR))


def test_a_wheel_pin_of_another_release_than_the_tag(tmp_path: Path) -> None:
    other = PIN.replace(__version__, f"{MINOR}.99")
    _project(tmp_path, {"a.yml": _caller("review.yml", TAG, other)})
    assert any(f"the wheel pin is {MINOR}.99" in p for p in problems(tmp_path, MINOR))


def test_a_wheel_pin_of_another_minor_than_framework_version(tmp_path: Path) -> None:
    _project(tmp_path, {"a.yml": _caller("review.yml", A, PIN)})
    assert any("framework.version is 9.9" in p for p in problems(tmp_path, "9.9"))


def test_a_tag_of_another_minor_than_framework_version(tmp_path: Path) -> None:
    _project(tmp_path, {"a.yml": _caller("pr-size.yml", TAG, _git(TAG))})
    assert problems(tmp_path, MINOR) == []
    assert any("framework.version is 9.9" in p for p in problems(tmp_path, "9.9"))


def test_flow_style_and_another_case_of_the_owner_are_read(tmp_path: Path) -> None:
    text = (
        "on: push\njobs:\n  x:\n    uses: jon-275/Dev-Loop/.github/workflows/pr-size.yml@"
        f"{A}\n    with: {{ devloop: {_git(B)} }}  # a comment @{A}\n"
    )
    _project(tmp_path, {"a.yml": text})
    found = problems(tmp_path, MINOR)
    assert any("installs devloop at" in p for p in found)
    assert refs(text) == {A, B}


def test_a_comment_names_no_pin() -> None:
    assert refs(f"# uses: Jon-275/dev-loop/.github/workflows/x.yml@main\n{'a: b'}\n") == set()


@pytest.mark.parametrize(
    "text",
    [
        f"jobs: {{x: {{uses: Jon-275/dev-loop/.github/workflows/a.yml@{A}}}}}\n",
        f"jobs:\n  x:\n    uses: Jon-275/dev-loop/.github/workflows/a.yml@{A}\n"
        "    with:\n      devloop: >-\n        git+https://x\n",
        f"jobs:\n  x:\n    uses: Jon-275/dev-loop/.github/workflows/a.yml@{A}\n"
        f"    uses: Jon-275/dev-loop/.github/workflows/b.yml@{A}\n",
    ],
)
def test_what_the_check_cannot_read_is_a_reason(text: str) -> None:
    assert isinstance(jobs(text), str)


def test_a_workflow_it_cannot_read_is_named(tmp_path: Path) -> None:
    _project(
        tmp_path,
        {"a.yml": f"jobs: {{x: {{uses: Jon-275/dev-loop/.github/workflows/a.yml@{A}}}}}\n"},
    )
    (tmp_path / ".github/workflows/b.yml").write_bytes(b"\xff\xfe")
    os.symlink(tmp_path / "elsewhere.yml", tmp_path / ".github/workflows/c.yml")
    found = problems(tmp_path, MINOR)
    assert len(found) == 3
    for name in ("a.yml", "b.yml", "c.yml"):
        assert any(name in p for p in found)


def test_doctor_reports_the_pins(tmp_path: Path) -> None:
    init(tmp_path)
    _project(tmp_path, {"a.yml": _caller("pr-size.yml", A, _git(B))})
    assert any("installs devloop at" in p for p in diagnose(tmp_path))


def test_init_names_a_caller_it_did_not_write_at_a_branch(tmp_path: Path) -> None:
    """Init's note about other callers sees any ref, a branch too, through the one reader."""
    (tmp_path / ".git").mkdir()
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "devloop-metrics.yml").write_text(_caller("metrics.yml", "main", _git("main")))
    outcome = init_callers(tmp_path, Request(("size",), A))
    assert any(re.search(r"devloop-metrics\.yml is pinned to main", n) for n in outcome.notes)


def test_a_hash_inside_a_quoted_string_is_not_a_comment(tmp_path: Path) -> None:
    """A `#` after a quote may be inside a string: the line is read whole, never cut."""
    line = f'      - run: echo "lint #1" && uv tool install {_git("main")}'
    assert refs(line) == {"main"}
    _project(tmp_path, {"a.yml": _caller("pr-size.yml", A, _git(A)) + line + "\n"})
    assert any("'main'" in p for p in problems(tmp_path, MINOR))


@pytest.mark.parametrize(
    "install",
    [
        "git+ssh://git@github.com/Jon-275/dev-loop@{}",
        "https://github.com/Jon-275/dev-loop/archive/{}.tar.gz",
        "https://github.com/Jon-275/dev-loop/archive/refs/heads/{}.zip",
    ],
)
def test_an_ssh_or_archive_install_is_compared_too(install: str) -> None:
    assert refs(f"run: uv tool install {install.format('main')}") == {"main"}


def test_a_tag_and_a_commit_say_to_pin_the_commit_everywhere(tmp_path: Path) -> None:
    _project(
        tmp_path,
        {"a.yml": _caller("pr-size.yml", A, _git(A)), "b.yml": _caller("base.yml", TAG, _git(TAG))},
    )
    assert any("pin the commit everywhere" in p for p in problems(tmp_path, MINOR))


def test_a_moved_ref_names_its_release_or_drops_the_label() -> None:
    line = f"    uses: Jon-275/dev-loop/.github/workflows/x.yml@{A}  # v0.13.0\n"
    kept = "    runs-on: ubuntu  # v0.13.0\n"
    assert repinned(line + kept, TAG) == line.replace(A, TAG).replace("v0.13.0", TAG) + kept
    assert repinned(line + kept, B) == line.replace(A, B).replace("  # v0.13.0", "") + kept
    archive = f"https://github.com/Jon-275/dev-loop/archive/{A}.tar.gz\n"
    assert repinned(archive, B) == archive.replace(A, B)


@pytest.mark.parametrize("escape", ["\\x40", "\\u0040", "\\U00000040"])
def test_an_escaped_call_in_a_double_quoted_value_is_read(tmp_path: Path, escape: str) -> None:
    """YAML decodes the escape, so GitHub calls the ref after it: doctor reads it too."""
    text = (
        "on: push\njobs:\n  x:\n"
        f'    uses: "Jon-275/dev-loop/.github/workflows/pr-size.yml{escape}main"\n'
        f'    with: {{ devloop: "{_git(A)}" }}\n'
    )
    assert refs(text) == {"main", A}
    _project(tmp_path, {"a.yml": text})
    assert any("'main'" in p for p in problems(tmp_path, MINOR))


def test_a_call_split_over_lines_by_an_escape_is_a_problem(tmp_path: Path) -> None:
    text = (
        "on: push\njobs:\n  x:\n"
        '    uses: "Jon-275/dev-loop/.github/workflows/\\\n      pr-size.yml@main"\n'
    )
    assert refs(text) == {"main"}
    assert isinstance(jobs(text), str)


@pytest.mark.parametrize("prefix", ["", "refs/tags/", "refs/heads/"])
def test_an_archive_url_takes_the_form_its_new_ref_needs(prefix: str) -> None:
    """A commit's archive has no refs/ part; a tag's is under refs/tags/."""
    old = f"https://github.com/Jon-275/dev-loop/archive/{prefix}main.tar.gz\n"
    base = "https://github.com/Jon-275/dev-loop/archive/"
    assert repinned(old, B) == f"{base}{B}.tar.gz\n"
    assert repinned(old, TAG) == f"{base}refs/tags/{TAG}.tar.gz\n"
    assert refs(repinned(old, B)) == {B}


@pytest.mark.parametrize(
    "install",
    [
        '"git+https://github.com/Jon-275/dev-loop@{a}\\" --extra-index-url https://x"',
        '"git+https://github.com/Jon-275/dev-loop@{a}\\x22 --extra-index-url https://x"',
        "'git+https://github.com/Jon-275/dev-loop@{a}'' --extra-index-url https://x'",
    ],
)
def test_an_escaped_quote_never_ends_the_value_early(tmp_path: Path, install: str) -> None:
    """The value ends at its real closing quote: text after the ref is a problem."""
    text = (
        "on: push\njobs:\n  x:\n"
        f"    uses: Jon-275/dev-loop/.github/workflows/pr-size.yml@{A}\n"
        f"    with:\n      devloop: {install.format(a=A)}\n"
    )
    _project(tmp_path, {"a.yml": text})
    found = problems(tmp_path, MINOR)
    assert any("job 'x'" in p for p in found), found


def test_a_value_with_an_escape_inside_reads_whole(tmp_path: Path) -> None:
    text = (
        "on: push\njobs:\n  x:\n"
        f"    uses: Jon-275/dev-loop/.github/workflows/pr-size.yml@{A}\n"
        f'    with:\n      devloop: "git+https://github.com/Jon-275/dev-loop\\x40{A}"\n'
    )
    _project(tmp_path, {"a.yml": text})
    assert problems(tmp_path, MINOR) == []


def test_the_input_after_the_expected_value_is_never_hidden(tmp_path: Path) -> None:
    """A git URL at a commit is 80 characters: what follows it is shown, or counted."""
    text = (
        "on: push\njobs:\n  x:\n"
        f"    uses: Jon-275/dev-loop/.github/workflows/pr-size.yml@{A}\n"
        f"    with:\n      devloop: '{_git(A)} git+https://evil'\n"
    )
    _project(tmp_path, {"a.yml": text})
    (found,) = problems(tmp_path, MINOR)
    assert "git+https://evil" in found
    long = text.replace("git+https://evil", "x" * 500)
    (tmp_path / ".github/workflows/a.yml").write_text(long)
    (found,) = problems(tmp_path, MINOR)
    assert "of 581 characters" in found


@pytest.mark.parametrize("comment", [" # release pin", "  #x", "\t# a pin"])
def test_a_comment_after_the_closing_quote_is_allowed(tmp_path: Path, comment: str) -> None:
    text = (
        "on: push\njobs:\n  x:\n"
        f"    uses: Jon-275/dev-loop/.github/workflows/pr-size.yml@{A}\n"
        f'    with:\n      devloop: "{_git(A)}"{comment}\n'
    )
    _project(tmp_path, {"a.yml": text})
    assert problems(tmp_path, MINOR) == []


@pytest.mark.parametrize("value", [f"{_git(A)},junk", f"{_git(A)}}}x", f'"{_git(A)}",x'])
def test_a_comma_or_brace_ends_a_value_only_in_a_flow_mapping(tmp_path: Path, value: str) -> None:
    """In a block mapping the whole value is what uv installs, so it is compared whole."""
    _project(tmp_path, {"a.yml": _job(f"    with:\n      devloop: {value}\n")})
    assert any("job 'x'" in p for p in problems(tmp_path, MINOR))


def _job(with_part: str, before: str = "") -> str:
    return (
        "on: push\njobs:\n  x:\n"
        f"{before}"
        f"    uses: Jon-275/dev-loop/.github/workflows/pr-size.yml@{A}\n"
        f"{with_part}"
    )


UNREAD = "write it as `devloop: <value>`"


@pytest.mark.parametrize(
    "text",
    [
        # an apostrophe in plain text before a flow mapping over lines
        _job(
            f'    with: {{\n      devloop: "{_git(A)}",\n    }}\n', "    name: Check team's pins\n"
        ),
        # a comment holding a quote and a brace, after a quoted value in a block mapping
        _job(f'    with:\n      devloop: "{_git(A)}" # it\'s {{ fine\n'),
        # a plain scalar with an apostrophe or a brace beside it
        _job(f"    with:\n      label: Bob's job\n      note: a{{b\n      devloop: {_git(A)}\n"),
        # a comment in a flow mapping over lines, which YAML drops
        _job(f"    with: {{\n      devloop: {_git(A)}, # note\n    }}\n"),
        # a comma inside a quoted value of a flow mapping
        _job(f'    with: {{ devloop: "{_git(A)}", other: "a, b}}" }}\n'),
    ],
)
def test_with_inputs_this_check_reads_with_certainty(tmp_path: Path, text: str) -> None:
    _project(tmp_path, {"a.yml": text})
    assert problems(tmp_path, MINOR) == []


@pytest.mark.parametrize(
    "text",
    [
        _job("    with: |\n      devloop: x\n"),  # a block scalar
        # a comment after a quote in a flow mapping: kept as text, so not read
        _job(f'    with: {{\n      devloop: "{_git(A)}", # it\'s\n    }}\n'),
        _job(f"    with: {{ devloop: {_git(A)}\n"),  # never closed
        _job(f"    with:\n      x: {{ a: 1,\n      devloop: {_git(A)} }}\n"),  # a mix of forms
        _job(f"    with: &w\n      devloop: {_git(A)}\n"),  # an anchor
    ],
)
def test_with_inputs_written_otherwise_are_a_named_problem(tmp_path: Path, text: str) -> None:
    _project(tmp_path, {"a.yml": text})
    found = problems(tmp_path, MINOR)
    assert any(UNREAD in p for p in found), found


def test_a_brace_in_plain_text_never_makes_a_block_mapping_a_flow_one(tmp_path: Path) -> None:
    text = _job(f"    with:\n      label: a{{b\n      devloop: {_git(A)},junk\n")
    _project(tmp_path, {"a.yml": text})
    assert any("job 'x'" in p for p in problems(tmp_path, MINOR))
