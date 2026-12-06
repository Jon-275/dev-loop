"""``devloop hook pre-tool``: refuse a tool call that ``[agents.permissions]`` does not allow.

Claude Code runs it before every tool call (a ``PreToolUse`` command hook) with the call
as JSON on stdin. It only ever refuses: a call it accepts gets no output and exit 0, so
Claude Code's own rules and prompts still decide it, and the hook can never grant more
than the settings do. A refusal is exit 2 with the reason on stderr, which blocks the
call whatever any other hook or rule says.

It fails closed (decision 0003): a call it cannot judge is refused, with the reason.
That covers input it cannot read, a project with no permissions, shell text outside the
small subset it understands, and any error of its own: Claude Code treats any exit
other than 0 and 2 as "carry on", so the hook never exits with one.

What it judges:

- ``Bash``: every simple command the text runs must start with an allowed command's
  words, every file it redirects output to must be writable, and every program it runs
  by path must be one the agent may not write.
- ``Edit``, ``Write``, ``MultiEdit``, ``NotebookEdit``: the file must be writable.
- ``WebFetch``, ``WebSearch``: only when ``network`` is true.
- A short list of tools that only read or plan, and the tools the project lists in
  ``tools``, pass. Every other tool is refused, MCP tools included.

Writable means inside one of the ``writable`` paths, or ``/dev/null``, and never a
protected path (:data:`PROTECTED`), however it is spelt: links are followed, case is
folded, and a file with a second hard link is refused.

The project root is ``CLAUDE_PROJECT_DIR``, which Claude Code fixes when the session
starts. The rules are never read from where the agent stands.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from devloop.config import CONFIG_FILE, Permissions, load_config
from devloop.hook.shell import Refused, Simple, parse

#: Paths no tool call may write, whatever ``writable`` says, compared case-folded from the
#: project root: the agent's rules, every tool's settings, and what runs code later.
PROTECTED = (
    CONFIG_FILE,
    # The agent's instructions and every tool's settings, hooks and skills.
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".claude",
    ".devloop",
    ".mcp.json",
    ".gemini",
    ".codex",
    ".agents",
    ".cursor",
    ".github/workflows",
    ".github/hooks",
    ".github/skills",
    ".github/copilot-instructions.md",
    # What runs code later, outside any sandbox: git, commit hooks, direnv, editor tasks.
    ".git",
    ".gitattributes",  # its filters and diff drivers name commands git runs
    ".pre-commit-config.yaml",
    ".husky",
    ".envrc",
    ".vscode",
    ".idea",
    ".venv",  # the project's virtual environment, whose programs path-named commands run
)
#: Protected at any depth, by their last parts, case-folded: tools read the instruction
#: files in subfolders too. A ``.git`` part anywhere is protected as well: a nested
#: repository's config, or a ``.git`` gitdir file, runs code when git runs there.
ANYWHERE = ("agents.md", "claude.md", "gemini.md", ".github/copilot-instructions.md")
#: Inside a protected path, still writable: the hand-off notes agents are told to keep.
UNPROTECTED = (".devloop/notes",)


def deny_paths() -> list[str]:
    """Return the protected paths as Claude Code's sandbox ``denyWrite`` lists them.

    They are relative to the project root. ``.devloop`` is listed by its files, so the
    hand-off notes stay writable. ``.git`` is listed whole: inside it git reads config and
    commands from many files (``commondir``, ``modules/*/config``, ``worktrees``, ``info``,
    ``objects/info/alternates``), and a sandboxed command that could write any of them
    could make the owner's next ``git status`` run its code. So a sandboxed command can
    read git but not ``git add`` or ``git commit`` (docs/permissions.md says how).
    ``.venv`` is protected from file tools only, since ``uv sync`` and ``uv run`` must
    write it inside the sandbox.
    """
    paths = [p for p in PROTECTED if p not in (".devloop", ".venv")]
    # What sync and the task harness keep there; the task records are under .git.
    paths += [
        ".devloop/manifest.json",
        ".devloop/permissions.json",
        ".devloop/.gitignore",
        ".devloop/tasks.json",
        ".devloop/tmp",
    ]
    return [f"./{p}" for p in paths]


#: Tools that only read, plan or hand work to a subagent (whose own calls come here too).
READ_ONLY_TOOLS = frozenset(
    {
        "Read",
        "Glob",
        "Grep",
        "LS",
        "NotebookRead",
        "TodoWrite",
        "Task",
        "Agent",
        "AskUserQuestion",
        "ExitPlanMode",
    }
)
NETWORK_TOOLS = frozenset({"WebFetch", "WebSearch"})
#: The file tools and the key that holds the file each one writes.
FILE_TOOLS = {
    "Edit": "file_path",
    "Write": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
#: Reserved words: a command starting with one is not a simple command.
RESERVED = frozenset(
    {
        "if",
        "then",
        "else",
        "elif",
        "fi",
        "for",
        "while",
        "until",
        "do",
        "done",
        "case",
        "esac",
        "function",
        "select",
        "coproc",
        "in",
        "[[",
        "]]",
        "repeat",
        "foreach",
    }
)
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_DURATION = re.compile(r"\d+(\.\d+)?[smhd]?")
_MAX_DEPTH = 3


@dataclass(frozen=True)
class Context:
    """What a judgement needs: the project root, the shell's folder and the rules."""

    root: Path
    cwd: Path
    permissions: Permissions
    #: Where each bare command was found on ``PATH``, looked up once per call.
    found: dict[str, str | None] = field(default_factory=dict)

    def which(self, name: str) -> str | None:
        """Return where ``name`` is on the hook's ``PATH``, looking it up only once."""
        if name not in self.found:
            self.found[name] = shutil.which(name)
        return self.found[name]


def _protected(rel: str) -> bool:
    """Return whether the project path ``rel`` is protected, compared case-folded."""
    folded = rel.casefold()

    def under(base: str) -> bool:
        """Return whether ``folded`` is ``base`` or inside it."""
        base = base.casefold()
        return folded == base or folded.startswith(base + "/")

    parts = folded.split("/")
    if ".git" in parts or folded.endswith(tuple(f"/{n}" for n in ANYWHERE)):
        return True  # a nested repository, a gitdir file, or a folder's own instructions
    return any(under(p) for p in PROTECTED) and not any(under(u) for u in UNPROTECTED)


def _agent_may_write(rel: str, writable: Sequence[str]) -> bool:
    """Return whether the project path ``rel`` falls under ``writable`` and is not protected.

    Generous on purpose, the opposite of :func:`_writable`: case and Unicode
    normalization are folded on both sides (:func:`_key`) and the write check's other
    refusals are not applied, so a program counts as one the agent might write whenever
    it might be, and is refused to run.
    """
    folded = _key(rel)
    inside = any(
        w == "." or folded == _key(w) or folded.startswith(_key(w) + "/") for w in writable
    )
    return inside and not _protected(rel)


def _key(part: str) -> str:
    """Return a path part as a disk that ignores case and Unicode normalization sees it.

    The canonical caseless form, ``NFD(casefold(NFD(part)))``: ``é`` typed as one code
    point (NFC) or as ``e`` and an accent (NFD) is one name, as on macOS. It folds more
    than any disk does (``ß`` and ``ss``), which only makes a match, so a refusal, likelier.
    """
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", part).casefold())


def _inside(real: Path, root: Path) -> str | None:
    """Return ``real`` relative to ``root``, or ``None`` if outside, the root seen by :func:`_key`.

    ``realpath`` keeps the case and the Unicode normalization as typed (or as a link's
    target was written), so on a disk that ignores both ``/PROJ/x``, and ``/proj/x`` with
    its name in the other normalization, are inside ``/proj``. Comparing part by part
    keeps the parts after the root as typed. Used only where being inside refuses more.
    """
    top = len(root.parts)
    if [_key(p) for p in real.parts[:top]] != [_key(p) for p in root.parts]:
        return None
    return Path(*real.parts[top:]).as_posix()


def _link_steps(path: Path) -> list[Path]:
    """Return each name a write to ``path`` goes by, and the place it finally leads.

    The path is followed as the system follows it: name by name, a link replaced by what
    it points to before any ``..`` after it is applied. At each link the name is the link
    with the rest of the path after it (with no link, the final place is the name asked
    for): so neither a protected name reached through a link nor a ``..`` after a link
    hides a protected step.
    """
    current = Path(path.anchor or "/")
    pending = list(path.parts[1:]) if path.is_absolute() else list(path.parts)
    steps: list[Path] = []
    links = 0
    while pending:
        name = pending.pop(0)
        if name in ("", "."):
            continue
        if name == "..":
            current = current.parent
            continue
        candidate = current / name
        if not candidate.is_symlink():
            current = candidate
            continue
        links += 1
        if links > 40:  # the most links a system follows on one path
            raise Refused(f"{path} goes through too many links to judge")
        steps.append(candidate.joinpath(*pending))  # the name as reached through the links
        target = Path(os.readlink(candidate))
        pending = list(target.parts[1:] if target.is_absolute() else target.parts) + pending
        current = Path("/") if target.is_absolute() else current
    return [*steps, current]


def _makes_repository(real: Path, root: Path) -> str | None:
    """Return the folder a write to ``real`` would make look like a bare repository.

    Git takes a folder holding ``HEAD``, ``objects/`` and ``refs/`` for a repository and
    reads its ``config``. The write is judged with what is already there, so no order of
    writes gets round it: a folder with ``HEAD``, ``objects`` and ``refs``, or with
    ``config`` and any one of them, is refused, whichever file comes last. ``config``
    counts only as a file (on disk, or the file being written), never as a folder.
    """
    parts = real.relative_to(root).parts
    for i, part in enumerate(parts):
        name = part.casefold()
        if name in ("objects", "refs") and i < len(parts) - 1:
            pass  # a file under objects/ or refs/
        elif not (name in ("head", "config") and i == len(parts) - 1):
            continue
        folder = root.joinpath(*parts[:i])
        have = {n for n in ("HEAD", "objects", "refs") if (folder / n).exists()}
        if (folder / "config").is_file():  # a config/ folder is not git's config
            have.add("config")
        have.add({"head": "HEAD"}.get(name, name))
        if {"HEAD", "objects", "refs"} <= have or ("config" in have and len(have) > 1):
            return folder.relative_to(root).as_posix() or "."
    return None


def _writable(path: Path, context: Context) -> None:
    """Refuse a write to ``path`` unless it is writable (see the module docstring)."""
    if str(path) == "/dev/null":
        return
    real = Path(os.path.realpath(path))
    if not real.is_relative_to(context.root):
        raise Refused(f"{path} is outside the project")
    rel = real.relative_to(context.root).as_posix()
    if _protected(rel):
        raise Refused(f"{rel} is protected: no tool call may write it")
    for step in _link_steps(path if path.is_absolute() else Path.cwd() / path):
        at = _inside(step, context.root)  # matched loosely: a match only refuses more
        if at is not None and _protected(at):
            raise Refused(f"{step} is protected: no tool call may write it, or what it links to")
    if real.is_file() and real.stat().st_nlink > 1:
        raise Refused(f"{rel} has another hard link, so where it really is cannot be judged")
    folder = _makes_repository(real, context.root)
    if folder is not None:
        raise Refused(
            f"{rel} would make {folder} look like a git repository (HEAD, objects/, refs/ "
            "or config), whose config git reads and runs when it runs there"
        )
    if not any(
        w == "." or rel == w or rel.startswith(w + "/") for w in context.permissions.writable
    ):
        raise Refused(
            f"{rel} is not in a writable path ({', '.join(context.permissions.writable)})"
        )


def _unwrap(words: list[str], check: Callable[[str], None]) -> list[str]:
    """Remove the wrappers that only run the rest (``timeout 5``, ``nohup``) and return it.

    Each wrapper is itself a program, so ``check`` judges it before it is removed. A
    wrapper with an option the hook does not know is refused.
    """
    while words:
        name, rest = words[0], words[1:]
        if name in ("nohup", "time", "env", "nice", "timeout"):
            check(name)
        if name == "nohup":
            words = rest
        elif name == "time":
            words = rest[1:] if rest[:1] == ["-p"] else rest
        elif name == "env":
            if rest and (rest[0].startswith("-") or _ASSIGNMENT.match(rest[0])):
                raise Refused("env with options or variables is not judged")
            words = rest
        elif name == "nice":
            if rest[:1] == ["-n"] and len(rest) > 1 and rest[1].lstrip("-").isdigit():
                rest = rest[2:]
            elif rest[:1] and rest[0].startswith("-"):
                raise Refused(f"nice {rest[0]} is not judged")
            words = rest
        elif name == "timeout":
            while rest and rest[0] in ("--preserve-status", "--foreground", "-v", "--verbose"):
                rest = rest[1:]
            if not rest or not _DURATION.fullmatch(rest[0]):
                raise Refused("timeout with an option or duration the hook does not know")
            words = rest[1:]
        else:
            return words
        if not words:
            raise Refused(f"{name} with no command to run")
    return words


def _executable(name: str, context: Context, moved: bool) -> None:
    """Refuse a program the agent could have written.

    That is a path run from anywhere but the project root, a path that leads (links
    followed, case ignored) to a file under ``writable`` that is not protected, or a
    bare name found on ``PATH`` inside the project.
    """
    if "/" in name:
        if moved or context.cwd != context.root:
            raise Refused(f"{name} is a path, run from outside the project root")
        real = Path(os.path.realpath(context.root / name))  # an absolute name replaces root
        rel = _inside(real, context.root)
        writable = context.permissions.writable
        if rel is not None and _agent_may_write(rel, writable):
            raise Refused(
                f"{name} is {rel}, which falls under agents.permissions.writable "
                f"({', '.join(writable)}) and is not protected, so it could be a program "
                f"the agent wrote; narrow writable so it does not cover {rel}"
            )
        return
    found = context.which(name)
    if found is not None and _inside(Path(os.path.realpath(found)), context.root) is not None:
        raise Refused(f"{name} is {found}, inside the project, where it can be rewritten")


def _judge_simple(simple: Simple, context: Context, depth: int, moved: bool) -> bool:
    """Refuse ``simple`` unless it is allowed; return whether it changes folder."""
    for op, target in simple.redirects:
        if op in ("<&", ">&") and (target.isdigit() or target == "-"):
            continue  # a descriptor copied or closed, not a file
        if op == "<":
            continue  # read from a file
        path = Path(target)
        if not path.is_absolute() and moved:
            raise Refused(f"the redirection to {target} follows a cd, so its folder is not known")
        _writable(path if path.is_absolute() else context.cwd / path, context)
    if not simple.words:
        return False
    if _ASSIGNMENT.match(simple.words[0]):
        raise Refused(f"a variable set before the command ({simple.words[0]}) is not judged")
    words = _unwrap(list(simple.words), lambda name: _executable(name, context, moved))
    name = words[0]
    if name in RESERVED:
        raise Refused(f"the shell keyword {name!r} is not judged")
    if name in ("cd", "pushd", "popd"):
        if len(words) < len(simple.words):  # env cd runs a program called cd, not the builtin
            raise Refused(f"{' '.join(simple.words)!r} runs {name} as a program, not judged")
        return True
    if name in SHELLS and len(words) > 1:
        if words[1] != "-c" or len(words) < 3:
            raise Refused(f"{name} {words[1]} is not judged; only {name} -c 'command'")
        if depth >= _MAX_DEPTH:
            raise Refused(f"shells inside shells deeper than {_MAX_DEPTH}")
        _executable(name, context, moved)  # the shell itself is a program too
        _judge(words[2], context, depth + 1, moved)  # it starts where the cd left it
        return False
    _executable(name, context, moved)
    for allowed in context.permissions.commands:
        if tuple(words[: len(allowed)]) == allowed:
            return False
    raise Refused(f"{' '.join(words)!r} is not an allowed command (agents.permissions.commands)")


def _judge(text: str, context: Context, depth: int = 0, moved: bool = False) -> None:
    """Refuse the shell ``text`` unless every simple command in it is allowed.

    ``moved`` says a ``cd`` ran before the text (a shell started after one), so its
    relative paths are refused from the start.
    """
    commands = parse(text)
    for simple, _separator in commands:
        moved = _judge_simple(simple, context, depth, moved) or moved


def judge(call: Mapping[str, object], root: Path, permissions: Permissions) -> None:
    """Refuse the tool ``call`` (the hook's input) unless the permissions allow it.

    Raises:
        Refused: the call is not allowed, or it cannot be judged.

    """
    tool = call.get("tool_name")
    if not isinstance(tool, str) or not tool:
        raise Refused("the hook input names no tool")
    if tool in NETWORK_TOOLS:  # before the listed tools: listing one does not open the network
        if not permissions.network:
            raise Refused(f"{tool} needs the network, and agents.permissions.network is false")
        return
    if tool in READ_ONLY_TOOLS or tool in permissions.tools:
        return
    tool_input = call.get("tool_input")
    if not isinstance(tool_input, dict):
        raise Refused(f"the {tool} call has no input")
    cwd = call.get("cwd")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise Refused("the hook input has no absolute cwd")
    real_cwd = Path(os.path.realpath(cwd))
    if not real_cwd.is_relative_to(root):
        raise Refused(f"the shell's folder {cwd} is outside the project")
    context = Context(root=root, cwd=real_cwd, permissions=permissions)
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise Refused("the Bash call has no command")
        _judge(command, context)
        return
    if tool in FILE_TOOLS:
        target = tool_input.get(FILE_TOOLS[tool])
        if not isinstance(target, str) or not target:
            raise Refused(f"the {tool} call names no file")
        path = Path(target)
        _writable(path if path.is_absolute() else real_cwd / path, context)
        return
    raise Refused(f"the tool {tool} is not allowed; list it in agents.permissions.tools")


def git_warnings(root: Path, environ: Mapping[str, str] | None = None) -> list[str]:
    """Return a warning unless git here reads only explicitly named bare repositories.

    With ``safe.bareRepository`` at its default, ``all``, git takes any folder holding
    ``HEAD``, ``objects/`` and ``refs/`` for a repository and runs what its ``config``
    names. The hook refuses the writes that build one, but a command the agent runs is
    not judged file by file. Only the system, global and command-line values count, as
    for git itself. The value is only read, never set.
    """
    try:
        done = subprocess.run(
            ["git", "config", "--show-scope", "--get-all", "safe.bareRepository"],
            cwd=root,
            env=dict(os.environ if environ is None else environ),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"git config could not be read ({exc}), so safe.bareRepository was not judged"]
    if done.returncode not in (0, 1):  # 1: the key is not set
        return [f"git config --get safe.bareRepository failed: {done.stderr.strip()}"]
    # Git honours the setting only from these scopes, never from the repository's own
    # config, which an agent could write; the last one read wins.
    scoped = [line.split("\t", 1) for line in done.stdout.splitlines() if "\t" in line]
    values = [v.strip() for scope, v in scoped if scope in ("system", "global", "command")]
    value = values[-1] if values else ""
    if value == "explicit":
        return []
    return [
        f"safe.bareRepository is {value or 'not set (all)'}: git will run the config of any "
        "folder that looks like a repository; run "
        "git config --global safe.bareRepository explicit"
    ]


def pre_tool(stdin: bytes, environ: Mapping[str, str]) -> None:
    """Judge one ``PreToolUse`` call: its JSON on ``stdin``, the root from ``environ``.

    Raises:
        Refused: the call is not allowed, or it cannot be judged.

    """
    project = environ.get("CLAUDE_PROJECT_DIR", "")
    if not project or not Path(project).is_absolute():
        raise Refused("CLAUDE_PROJECT_DIR is not set to the project's folder")
    root = Path(os.path.realpath(project))
    try:
        call = json.loads(stdin.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Refused(f"the hook input is not JSON: {exc}") from exc
    if not isinstance(call, dict):
        raise Refused("the hook input is not a JSON object")
    permissions = load_config(root / CONFIG_FILE).agents.permissions
    if permissions is None:
        raise Refused(f"{CONFIG_FILE} has no [agents.permissions] section")
    judge(call, root, permissions)


def main(argv: Sequence[str], environ: Mapping[str, str] | None = None) -> int:
    """Run ``devloop hook pre-tool``: 0 when the call may go on, 2 when it is refused.

    Every failure of the hook is a refusal: any exit other than 0 and 2 would let the
    call go on.
    """
    if list(argv) != ["pre-tool"]:
        print("usage: devloop hook pre-tool  (a Claude Code PreToolUse hook)", file=sys.stderr)
        return 2
    try:
        try:
            stdin = sys.stdin.read().encode("utf-8")
        except UnicodeError as exc:  # read strictly, or with surrogates the encode refuses
            raise Refused(f"the hook input is not UTF-8 text: {exc}") from exc
        pre_tool(stdin, os.environ if environ is None else environ)
    except Refused as refused:
        print(f"devloop hook: refused: {refused}", file=sys.stderr)
        return 2
    except BaseException as exc:  # noqa: BLE001 - any failure refuses; exit 1 would allow
        print(f"devloop hook: refused, the hook could not judge the call: {exc!r}", file=sys.stderr)
        return 2
    return 0
