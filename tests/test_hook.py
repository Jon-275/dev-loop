"""Tests for ``devloop hook pre-tool``: the allowlist, the shell forms and failing closed."""

import io
import itertools
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from devloop import hook
from devloop.config import Permissions
from devloop.hook import judge
from devloop.hook.shell import Refused

COMMANDS = (("git", "status"), ("git", "diff"), ("uv", "run", "pytest"), (".venv/bin/ruff",))
PERMS = Permissions(commands=COMMANDS, writable=("src",))
TOML = """[framework]
version = "0.14"

[agents.permissions]
commands = ["git status", "git diff", "uv run pytest", ".venv/bin/ruff"]
writable = ["src"]
"""


def project(tmp_path: Path) -> Path:
    """Return a project with a devloop.toml, a src folder and a git folder."""
    base = Path(os.path.realpath(tmp_path))
    (base / "devloop.toml").write_text(TOML, encoding="utf-8")
    (base / "src").mkdir()
    (base / ".git/hooks").mkdir(parents=True)
    (base / "README.md").write_text("x\n", encoding="utf-8")
    return base


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Return a project (:func:`project`)."""
    return project(tmp_path)


def _bash(command: str, root: Path, cwd: Path | None = None) -> dict[str, object]:
    """Return a Bash hook call."""
    return {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(cwd or root),
    }


ALLOWED = [
    "git status",
    "git status -s",
    "git status 2>&1",
    "git status >/dev/null",
    '"git" status',
    "git 'status'",
    "timeout 5 git status",
    "timeout --preserve-status 1.5s git status",
    "nohup git status",
    "env git diff",
    "time -p git status",
    "nice -n 5 git status",
    "bash -c 'git status'",
    "sh -c 'git status && git diff'",
    "git status > src/out.txt",
    "git status >> src/out.txt",
    "git status &> src/out.txt",
    "git status && git diff",
    "git status\ngit diff",
    "git status \\\n -s",
    "cd src && git status",
    "uv run pytest -q tests/x.py",
    ".venv/bin/ruff check .",
    "git status < README.md",
    "git diff -- 'src/*.py'",
    "git diff HEAD^ --stat=a,b",
    "git status 2>&-",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_allowed_commands_pass(command: str, root: Path) -> None:
    judge(_bash(command, root), root, PERMS)


REFUSED = [
    # Not on the list, or only part of an entry.
    ("git push", "not an allowed command"),
    ("git", "not an allowed command"),
    ("gitx status", "not an allowed command"),
    ("git statusx", "not an allowed command"),
    ("rm -rf /", "not an allowed command"),
    ("uv run python -c 1", "not an allowed command"),
    ('git "2">/dev/null status', "not an allowed command"),  # quoted 2 is a word
    # Separators: every simple command is judged.
    ("git status;rm x", "'rm x'"),
    *[(f"{word} git status", "not an allowed command") for word in ("exec", "command", "eval")],
    ("git status|rm x", "'rm x'"),
    ("git status\nrm x", "'rm x'"),
    # The splitter's own refusals reach the hook (every form: test_hook_shell.py).
    ("git status $(id)", "expansion"),
    ("git status > devloop.tom[l]", "glob"),
    # Redirections into protected or unwritable places.
    ("git status >|devloop.toml", "protected"),
    ("git status 1<>devloop.toml", "protected"),
    ("git status &>.claude/x", "protected"),
    ("git status >&devloop.toml", "protected"),
    ("git status > .devloop/r", "protected"),
    ("git status > .git/config", "protected"),
    ("git status > .git/hooks/pre-commit", "protected"),
    ("git status > DEVLOOP.TOML", "protected"),
    ("git status > .Claude/settings.json", "protected"),
    ("git status &>>.claude/x", "protected"),
    ("git status > src/../devloop.toml", "protected"),
    ("git status > /tmp/x", "outside the project"),
    ("git status > README.md", "not in a writable path"),
    ("> devloop.toml", "protected"),
    ("cd src && git status > out.txt", "follows a cd"),
    # Variables and wrappers.
    ("PATH=. git status", "variable set before"),
    ("GIT_PAGER=sh git status", "variable set before"),
    ("env -S git status", "env with options"),
    ("env X=1 git status", "env with options"),
    ("env", "env with no command"),
    ("sudo git status", "not an allowed command"),
    ("xargs git status", "not an allowed command"),
    (". x", "not an allowed command"),
    ("timeout git status", "duration"),
    ("timeout -s KILL 5 git status", "duration"),
    ("nice -5 git status", "nice -5"),
    # Shells inside shells.
    ("nohup bash -lc 'git status'", "only bash -c"),
    ("bash -c 'git status; rm x'", "'rm x'"),
    ("bash x.sh", "only bash -c"),
    ("sh -c", "only sh -c"),
    ("bash", "not an allowed command"),
    (
        'bash -c "bash -c \\"bash -c \'bash -c id\'\\""',
        "deeper than",
    ),
    # Paths to executables.
    ("cd /tmp && .venv/bin/ruff check", "is a path"),
    ("env cd src", "as a program"),
    ("timeout 5 cd src", "as a program"),
    ("nohup pushd src", "as a program"),
    ("time popd", "as a program"),
    # A shell started after a cd starts in the cd's folder.
    ("cd .claude && bash -c 'git status > settings.json'", "follows a cd"),
    ("cd .git && bash -c 'git status > config'", "follows a cd"),
    ("cd .git/hooks && sh -c 'git status > pre-commit'", "follows a cd"),
    ("cd .claude; zsh -c 'git status >> settings.local.json'", "follows a cd"),
    ("cd src && bash -c '.venv/bin/ruff check'", "is a path"),
    ("cd src && bash -c \"bash -c 'git status > x'\"", "follows a cd"),
    ("git status > .pre-commit-config.yaml", "protected"),
    ("git status > AGENTS.md", "protected"),
    ("git status > src/sub/.git/config", "protected"),
    ("git status > src/CLAUDE.md", "protected"),
    ("./.venv/bin/ruff", "not an allowed command"),
]


@pytest.mark.parametrize(("command", "reason"), REFUSED)
def test_refused_commands_say_why(command: str, reason: str, root: Path) -> None:
    with pytest.raises(Refused, match=None) as caught:
        judge(_bash(command, root), root, PERMS)
    assert reason in str(caught.value), str(caught.value)


def test_a_path_executable_is_refused_from_another_folder(root: Path) -> None:
    with pytest.raises(Refused, match="outside the project root"):
        judge(_bash(".venv/bin/ruff check", root, root / "src"), root, PERMS)


def test_a_shell_folder_outside_the_project_is_refused(root: Path, tmp_path: Path) -> None:
    with pytest.raises(Refused, match="outside the project"):
        judge(_bash("git status", root, Path("/")), root, PERMS)


def test_a_relative_target_is_read_from_the_shells_folder(root: Path) -> None:
    judge(_bash("git status > out.txt", root, root / "src"), root, PERMS)
    with pytest.raises(Refused, match="not in a writable path"):
        judge(_bash("git status > out.txt", root), root, PERMS)


def test_a_command_found_inside_the_project_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = root / "bin" / "mytool"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tool.parent))
    perms = Permissions(commands=(("mytool",),))
    with pytest.raises(Refused, match="inside the project"):
        judge(_bash("mytool", root), root, perms)


BARE = ("src/e2/config", "src/e2/HEAD", "src/e2/objects/keep", "src/e2/refs/keep")


@pytest.mark.parametrize("order", list(itertools.permutations(BARE)))
def test_no_order_of_writes_makes_a_bare_repository(order: tuple[str, ...], root: Path) -> None:
    """Git would read src/e2/config, and run its pager or fsmonitor, in that folder."""
    refused = []
    for rel in order:
        try:
            judge(_write_call(rel, root), root, PERMS)
        except Refused:
            refused.append(rel)
            continue
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x\n", encoding="utf-8")
    assert refused
    base = root / "src/e2"
    have = {n for n in ("HEAD", "objects", "refs", "config") if (base / n).exists()}
    assert not {"HEAD", "objects", "refs"} <= have and not ("config" in have and len(have) > 1)


def test_a_redirection_that_makes_a_bare_repository_is_refused(root: Path) -> None:
    for folder in ("src/e2/objects", "src/e2/refs"):
        (root / folder).mkdir(parents=True)
    for target in ("src/e2/HEAD", "src/e2/config", "src/e2/Config"):
        with pytest.raises(Refused, match="look like a git repository"):
            judge(_bash(f"git status > {target}", root), root, PERMS)


def test_a_config_folder_is_not_gits_config(root: Path) -> None:
    (root / "config").mkdir()
    for rel in ("objects/foo.py", "refs/x.md", "HEAD"):
        judge(_write_call(str(root / rel), root), root, Permissions(writable=(".",)))


@pytest.mark.parametrize(
    "rel", ["src/app/config", "src/app/HEAD", "src/app/refs/x", "src/objects.py"]
)
def test_one_repository_file_alone_stays_writable(rel: str, root: Path) -> None:
    judge(_write_call(rel, root), root, PERMS)


def _write_call(path: str, root: Path, tool: str = "Write") -> dict[str, object]:
    """Return a file tool call."""
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    return {"tool_name": tool, "tool_input": {key: path}, "cwd": str(root)}


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit", "NotebookEdit"])
def test_file_tools_may_write_inside_a_writable_path(tool: str, root: Path) -> None:
    judge(_write_call(str(root / "src/a.py"), root, tool), root, PERMS)
    judge(_write_call("src/new/b.py", root, tool), root, PERMS)
    for near in ("src/.gitignore", "src/.github/x.md", "src/notclaude.md", "src/agents.md.bak"):
        judge(_write_call(near, root, tool), root, PERMS)


@pytest.mark.parametrize(
    ("rel", "reason"),
    [
        ("devloop.toml", "protected"),
        ("DEVLOOP.toml", "protected"),
        (".git/config", "protected"),
        (".git/hooks/pre-push", "protected"),
        (".claude/settings.local.json", "protected"),
        (".Claude/settings.json", "protected"),
        (".devloop/manifest.json", "protected"),
        (".mcp.json", "protected"),
        (".github/workflows/ci.yml", "protected"),
        (".pre-commit-config.yaml", "protected"),
        (".gitattributes", "protected"),
        ("src/sub/.git/config", "protected"),
        ("docs/.git", "protected"),
        ("src/.GIT/config", "protected"),
        ("src/CLAUDE.md", "protected"),
        ("src/deep/agents.md", "protected"),
        ("pkg/GEMINI.md", "protected"),
        ("pkg/.github/copilot-instructions.md", "protected"),
        ("src/../.GITATTRIBUTES", "protected"),
        (".envrc", "protected"),
        (".vscode/tasks.json", "protected"),
        (".husky/pre-commit", "protected"),
        (".idea/workspace.xml", "protected"),
        ("CLAUDE.md", "protected"),
        ("AGENTS.md", "protected"),
        ("GEMINI.md", "protected"),
        (".github/skills/x/SKILL.md", "protected"),
        ("README.md", "not in a writable path"),
        ("srcx/a.py", "not in a writable path"),
        ("../outside.py", "outside the project"),
    ],
)
def test_file_tools_may_not_write_elsewhere(rel: str, reason: str, root: Path) -> None:
    with pytest.raises(Refused, match=reason):
        judge(_write_call(str(root / rel), root), root, PERMS)


def test_a_link_into_a_protected_file_is_refused(root: Path) -> None:
    (root / "src/link").symlink_to(root / "devloop.toml")
    (root / "src/folder").symlink_to(root / ".git")
    for rel in ("src/link", "src/folder/config"):
        with pytest.raises(Refused, match="protected"):
            judge(_write_call(str(root / rel), root), root, PERMS)
    with pytest.raises(Refused, match="protected"):
        judge(_bash("git status > src/link", root), root, PERMS)


def test_a_protected_name_that_links_elsewhere_is_refused(root: Path) -> None:
    (root / "docs").mkdir()
    (root / "docs/agent-rules.md").write_text("x\n", encoding="utf-8")
    (root / "CLAUDE.md").symlink_to("docs/agent-rules.md")
    (root / "src/sub").mkdir()
    (root / "src/sub/AGENTS.md").symlink_to("../../docs/agent-rules.md")
    (root / "src/hop").symlink_to("../.git")  # a link on the way into a protected folder
    (root / "src/alias").symlink_to("../CLAUDE.md")  # a protected name in the middle
    (root / "src/shared").mkdir()
    (root / ".github").symlink_to("src/shared")  # a protected name reached through a link
    (root / "src/a").symlink_to("..")  # a link in the middle of the name
    (root / "src/to-github").symlink_to("../.github")  # a link to a link to a protected name
    perms = Permissions(writable=("docs", "src"))
    judge(_write_call(str(root / "docs/agent-rules.md"), root), root, perms)
    named = [".github/copilot-instructions.md", "src/a/.github/copilot-instructions.md"]
    named.append("src/to-github/copilot-instructions.md")
    for rel in ("CLAUDE.md", "src/sub/AGENTS.md", "src/hop/config", "src/alias", *named):
        with pytest.raises(Refused, match="is protected: no tool call"):
            judge(_write_call(str(root / rel), root), root, perms)
    with pytest.raises(Refused, match="is protected: no tool call"):
        judge(_bash("git status > CLAUDE.md", root), root, perms)


def test_a_dotdot_after_a_link_is_followed_as_the_system_does(root: Path) -> None:
    """Tidied as text, src/x/y/link/../.claude passes the protected .claude by."""
    (root / "src/target").mkdir()
    (root / ".claude").symlink_to("src/target")
    (root / "src/x/y").mkdir(parents=True)
    (root / "src/x/y/link").symlink_to("../..")
    perms = Permissions(writable=("src",))
    for rel in ("src/x/y/link/../.claude/settings.json", ".claude/settings.json"):
        with pytest.raises(Refused, match="is protected: no tool call"):
            judge(_write_call(str(root / rel), root), root, perms)
    judge(_write_call(str(root / "src/x/y/link/target/ok.py"), root), root, perms)


def test_a_second_hard_link_is_refused(root: Path) -> None:
    os.link(root / "devloop.toml", root / "src/hard")
    with pytest.raises(Refused, match="hard link"):
        judge(_write_call(str(root / "src/hard"), root), root, PERMS)


def test_hand_off_notes_stay_writable_where_the_rest_of_devloop_is_not(root: Path) -> None:
    perms = Permissions(writable=(".",))
    judge(_write_call(str(root / ".devloop/notes/feat-x.md"), root), root, perms)
    with pytest.raises(Refused, match="protected"):
        judge(_write_call(str(root / ".devloop/notesx"), root), root, perms)


@pytest.mark.parametrize(
    ("call", "reason"),
    [
        ({"tool_name": "mcp__x__write_file", "tool_input": {}, "cwd": "ROOT"}, "not allowed"),
        ({"tool_name": "Monitor", "tool_input": {}, "cwd": "ROOT"}, "not allowed"),
        ({"tool_name": "WebFetch", "tool_input": {}}, "network"),
        ({"tool_name": "WebSearch", "tool_input": {}}, "network"),
        ({"tool_input": {}}, "names no tool"),
        ({"tool_name": "Bash", "cwd": "/"}, "has no input"),
        ({"tool_name": "Bash", "tool_input": {}, "cwd": "/"}, "outside the project"),
        ({"tool_name": "Bash", "tool_input": {"command": "git status"}}, "absolute cwd"),
        ({"tool_name": "Bash", "tool_input": {"command": 1}, "cwd": "."}, "absolute cwd"),
        ({"tool_name": "Write", "tool_input": {}, "cwd": "ROOT"}, "names no file"),
        ({"tool_name": "Bash", "tool_input": {}, "cwd": "ROOT"}, "has no command"),
    ],
)
def test_calls_the_hook_cannot_judge_are_refused(
    call: dict[str, object], reason: str, root: Path
) -> None:
    if call.get("cwd") == "ROOT":
        call = {**call, "cwd": str(root)}
    with pytest.raises(Refused, match=reason):
        judge(call, root, PERMS)


def test_listing_a_network_tool_does_not_open_the_network(root: Path) -> None:
    perms = Permissions(tools=("WebFetch", "WebSearch"))
    for tool in ("WebFetch", "WebSearch"):
        with pytest.raises(Refused, match="network"):
            judge({"tool_name": tool}, root, perms)


@pytest.mark.parametrize("command", ["nohup git status", "bash -c 'git status'", "env git status"])
def test_a_wrapper_or_shell_found_inside_the_project_is_refused(
    command: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = root / "bin"
    folder.mkdir()
    for name in ("nohup", "bash", "env"):
        (folder / name).write_text("#!/bin/sh\n", encoding="utf-8")
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}/usr/bin{os.pathsep}/bin")
    with pytest.raises(Refused, match="inside the project"):
        judge(_bash(command, root), root, PERMS)


def test_read_only_listed_and_network_tools_pass(root: Path) -> None:
    judge({"tool_name": "Read"}, root, PERMS)
    judge({"tool_name": "mcp__docs__search"}, root, Permissions(tools=("mcp__docs__search",)))
    judge({"tool_name": "WebFetch"}, root, Permissions(network=True))


def test_any_failure_of_the_hook_exits_2(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(hook, "judge", boom)
    stdin = io.TextIOWrapper(io.BytesIO(json.dumps(_bash("git status", root)).encode()))
    monkeypatch.setattr(sys, "stdin", stdin)
    assert hook.main(["pre-tool"], {"CLAUDE_PROJECT_DIR": str(root)}) == 2
    assert "could not judge" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["post-tool"], ["pre-tool", "--root", "/"]])
def test_other_arguments_exit_2(argv: list[str]) -> None:
    assert hook.main(argv, {}) == 2


def test_each_command_is_looked_up_on_path_once_per_call(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def which(name: str) -> str | None:
        calls.append(name)
        return None

    monkeypatch.setattr(shutil, "which", which)
    judge(_bash("; ".join(["git status"] * 500), root), root, PERMS)
    assert calls == ["git"]


def _programs(root: Path) -> Path:
    """Write the small programs the path tests run, and return ``root``."""
    for rel in ("scripts/check.sh", "src/check.sh", ".venv/bin/ruff", "bin/tool"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("#!/bin/sh\n", encoding="utf-8")
        (root / rel).chmod(0o755)
    return root


def _runs(command: str, root: Path, allowed: str, writable: tuple[str, ...]) -> None:
    """Judge ``command`` with ``allowed`` and ``git status`` as the allowed commands."""
    perms = Permissions(commands=((allowed,), ("git", "status")), writable=writable)
    judge(_bash(command, root), root, perms)


@pytest.mark.parametrize("rel", [".venv/bin/ruff", ".VENV/bin/ruff", ".venv/new"])
def test_the_virtual_environment_is_protected(rel: str, root: Path) -> None:
    _programs(root)
    perms = Permissions(writable=(".",))
    for tool in ("Write", "Edit"):
        with pytest.raises(Refused, match="protected"):
            judge(_write_call(rel, root, tool), root, perms)
    with pytest.raises(Refused, match="protected"):
        judge(_bash(f"git status > {rel}", root), root, Permissions(commands=(("git",),)))


def test_a_protected_program_runs_by_its_path_under_the_default(root: Path) -> None:
    _programs(root)
    _runs(".venv/bin/ruff check .", root, ".venv/bin/ruff", (".",))


@pytest.mark.parametrize(
    "name", ["scripts/check.sh", "./scripts/check.sh", "src/../scripts/check.sh", "ABS"]
)
def test_a_program_the_agent_may_write_is_refused(name: str, root: Path) -> None:
    _programs(root)
    name = f"{root}/scripts/check.sh" if name == "ABS" else name
    with pytest.raises(Refused) as caught:
        _runs(name, root, name, (".",))
    assert "falls under" in str(caught.value)
    assert "narrow writable" in str(caught.value)
    assert "scripts/check.sh" in str(caught.value)


def test_narrowing_writable_lets_a_program_outside_it_run(root: Path) -> None:
    _programs(root)
    _runs("scripts/check.sh", root, "scripts/check.sh", ("src",))
    with pytest.raises(Refused, match="falls under"):
        _runs("src/check.sh", root, "src/check.sh", ("src",))


@pytest.mark.parametrize(
    "command",
    [
        "timeout 5 scripts/check.sh",
        "nice -n 5 scripts/check.sh",
        "nohup scripts/check.sh",
        "env scripts/check.sh",
        "time -p scripts/check.sh",
        "sh -c 'scripts/check.sh'",
        "bash -c 'timeout 5 scripts/check.sh'",
        "git status && scripts/check.sh",
    ],
)
def test_a_writable_program_is_refused_through_wrappers_and_shells(
    command: str, root: Path
) -> None:
    _programs(root)
    with pytest.raises(Refused, match="falls under"):
        _runs(command, root, "scripts/check.sh", (".",))


def test_a_program_is_judged_by_where_its_links_lead(root: Path) -> None:
    _programs(root)
    (root / "bin/check").symlink_to("../src/check.sh")
    with pytest.raises(Refused, match="falls under") as caught:
        _runs("bin/check", root, "bin/check", ("src",))
    assert "bin/check is src/check.sh" in str(caught.value)
    (root / "src/run").symlink_to("../bin/tool")
    _runs("src/run", root, "src/run", ("src",))
    (root / "tools").mkdir()
    (root / "tools/ruff").symlink_to("../.venv/bin/ruff")
    _runs("tools/ruff", root, "tools/ruff", (".",))


@pytest.mark.parametrize(
    ("rel", "writable", "expected"),
    [
        ("SRC/check.sh", ("src",), True),
        ("Src/x", ("sRc",), True),
        ("src", ("src",), True),
        ("srcx/check.sh", ("src",), False),
        ("scripts/check.sh", ("src",), False),
        ("anything", (".",), True),
        (".VENV/bin/ruff", (".",), False),
        (".git/hooks/x", (".",), False),
    ],
)
def test_who_may_write_a_program_ignores_case(
    rel: str, writable: tuple[str, ...], expected: bool
) -> None:
    assert hook._agent_may_write(rel, writable) is expected


@pytest.mark.parametrize("name", ["SRC/check.sh", "Src/check.sh"])
def test_a_case_variant_of_a_writable_program_is_refused(name: str, root: Path) -> None:
    _programs(root)
    if not (root / "SRC").exists():
        pytest.skip("this disk tells case apart, so SRC is not src")
    with pytest.raises(Refused, match="falls under"):
        _runs(name, root, name, ("src",))


def test_a_program_in_the_hand_off_notes_is_refused(root: Path) -> None:
    notes = root / ".devloop/notes"
    notes.mkdir(parents=True)
    (notes / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    with pytest.raises(Refused, match="falls under"):
        _runs(".devloop/notes/run.sh", root, ".devloop/notes/run.sh", (".",))


def test_the_sandbox_still_lets_uv_write_the_virtual_environment() -> None:
    denied = hook.deny_paths()
    assert "./.venv" not in denied
    assert all(f"./{p}" in denied for p in hook.PROTECTED if p not in (".devloop", ".venv"))


def test_the_default_writable_refuses_a_path_named_program(root: Path) -> None:
    _programs(root)
    (root / "devloop.toml").write_text(
        '[framework]\nversion = "0.14"\n\n[agents.permissions]\ncommands = ["scripts/check.sh"]\n',
        encoding="utf-8",
    )
    stdin = json.dumps(_bash("scripts/check.sh", root)).encode()
    with pytest.raises(Refused, match="narrow writable"):
        hook.pre_tool(stdin, {"CLAUDE_PROJECT_DIR": str(root)})


def test_a_case_variant_of_the_project_root_is_still_the_project(root: Path) -> None:
    _programs(root)
    upper = Path(str(root).upper())
    if not upper.exists() or str(upper) == str(root):
        pytest.skip("this disk tells case apart, so the upper-cased root is another folder")
    name = f"{upper}/src/check.sh"
    with pytest.raises(Refused, match="falls under"):
        _runs(name, root, name, ("src",))
    (root / "bin/abs_upper").symlink_to(name)
    with pytest.raises(Refused, match="falls under"):
        _runs("bin/abs_upper", root, "bin/abs_upper", ("src",))
