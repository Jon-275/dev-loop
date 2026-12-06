# Agent permissions

`[agents.permissions]` in `devloop.toml` says what a coding agent may run and write:
the allowed commands, whether it may use the network, and the paths it may write.
`devloop hook pre-tool` enforces it in Claude Code, before every tool call.

The section is opt-in. Without it devloop enforces nothing here, and the hook refuses
every call (it has no rules to judge by).

```toml
[agents.permissions]
commands = ["git status", "git diff", "git log", "uv run pytest", ".venv/bin/ruff"]
network = false
writable = ["src", "tests", "docs", "changes", ".devloop/notes"]
tools = ["mcp__docs__search"]
```

| Key | Default | Meaning |
|---|---|---|
| `commands` | `[]` | The commands the agent may run. A command is allowed when its words start with one entry's words: `git status` allows `git status -s`, not `git push`. Words are compared exactly, so `git` and `/usr/bin/git` are different commands. An entry may hold only letters, digits and `_ . / : = @ % + , -`, and may not start with a word that runs other text (`sudo`, `env`, `timeout`, `xargs`, `bash`, `cd`, ...): list the command it would run instead. |
| `network` | `false` | Whether the agent may use the network. When false the hook refuses `WebFetch` and `WebSearch`. |
| `writable` | `["."]` | The paths, relative to the project root, that file tools and shell redirections may write. With `.` (the default, [decision 0025](decisions/0025-writable-defaults-to-the-project.md)), a program run by its path is refused unless it is protected, such as `.venv/bin/ruff`, or outside the project, such as `/usr/bin/git`: narrow `writable` to run `scripts/check.sh`. |
| `tools` | `[]` | Other tools, by exact name (an MCP tool, say), that the hook lets through. |

## What the hook does

Claude Code runs `devloop hook pre-tool` before each tool call, with the call as JSON
on stdin. The hook only refuses. A call it accepts gets no output, so Claude Code's own
permission rules and prompts still decide it: the hook never grants anything. A
refusal is exit 2 with the reason, which Claude Code shows the agent; it blocks the
call whatever another hook or rule says.

- **Bash.** The command is split into the simple commands it runs, at `;`, `&&`, `||`,
  `|`, `|&`, `&` and newlines, and every one must be allowed. `bash -c '...'` and
  `sh -c '...'` are judged by the command inside. The wrappers `timeout`, `nice`,
  `nohup`, `time` and a plain `env` are removed and the command they run is judged.
  `cd` is accepted, after which a relative path is refused because its folder is no
  longer known, including inside a shell started after it (`cd x && bash -c '...'`).
  Every file a redirection writes (`>`, `>>`, `&>`, `>|`, `<>`, `>&file`) must be
  writable; `/dev/null` and descriptor copies (`2>&1`) are fine.
- **File tools** (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`): the file must be writable.
- **Network tools** (`WebFetch`, `WebSearch`): only when `network = true`.
- **Tools that only read or plan** (`Read`, `Glob`, `Grep`, `TodoWrite`, `Task`, ...)
  and the tools in `tools` pass. Every other tool is refused, MCP tools included.

Writable means inside a `writable` path or `/dev/null`, and never a protected path.
Links are followed, case is ignored, and a file with a second hard link is refused. The
protected paths are:

- the agent's rules and instructions: `devloop.toml`, `AGENTS.md`, `CLAUDE.md`,
  `GEMINI.md`, `.github/copilot-instructions.md`;
- every tool's settings, hooks and skills: `.claude/`, `.devloop/` (except
  `.devloop/notes/`), `.mcp.json`, `.gemini/`, `.codex/`, `.agents/`, `.cursor/`,
  `.github/workflows/`, `.github/hooks/`, `.github/skills/`;
- files that run code later, outside any sandbox: `.git/` (its config and hooks),
  `.gitattributes` (its filters name commands git runs), `.pre-commit-config.yaml`,
  `.husky/`, `.envrc` (direnv), `.vscode/` and `.idea/` (tasks that run when the
  folder is opened), and `.venv/` (the virtual environment, whose programs path-named
  commands run);
- at any depth: a `.git` part (a nested repository, or a `.git` gitdir file, whose
  config runs code when git runs in that folder) and the instruction files `AGENTS.md`,
  `CLAUDE.md`, `GEMINI.md` and `.github/copilot-instructions.md`, which tools read in
  subfolders too. The sandbox cannot cover these, since `denyWrite` cannot list every
  folder: for a command the agent runs, only the root ones are closed.

A program run by its path (`.venv/bin/ruff`, `./scripts/check.sh`, an absolute path) is
refused from any folder but the project root. It is also refused when the file it leads
to is inside the project, inside a `writable` path and not protected, so the agent might
have written it. Links are followed and case is ignored, the project root's included, so
a link or a case variant does not change the answer. The root's name, and a `writable`
path's, are also matched in either Unicode normalization (on macOS `café` is one folder
whether `é` is one character or `e` and an accent), here, for a bare command found on
`PATH`, and for a protected name a write passes through on its way. Matching more there only refuses more; the check that
a write is inside the project still takes the root as spelled. A program outside the
project, such as `/usr/bin/git`, is not judged this way.
The refusal names the file and says to narrow `writable` so it does not cover it.

A bare command (`git`, not `.venv/bin/ruff`) found on `PATH` inside the project is
refused, since the agent could have written it. The hook looks it up on its own `PATH`,
which may differ from the agent's shell (a shell that put `.venv/bin` first, say).

### Upgrading: path-named programs under `writable`

Before this check, an allowed program run by its path was accepted wherever it was. Now
a project that leaves `writable` unset (so `.`, the whole project) and lists, say,
`scripts/check.sh` or `node_modules/.bin/eslint` in `commands` sees those refused,
since the agent could rewrite them and then run what it wrote. `.venv/bin/...` keeps
working, because `.venv` is protected. To allow such a program, list `writable` so it
does not cover the program's folder, for example
`writable = ["src", "tests", "docs", ".devloop/notes"]` with the program in `scripts/`.

## It fails closed

A call the hook cannot judge is refused, with the reason
([decision 0003](decisions/0003-fail-closed.md)):

- input that is not a JSON object, a call with no tool, input, command, file or
  absolute working folder, or a working folder outside the project;
- `CLAUDE_PROJECT_DIR` unset (the hook reads the rules only from there, never from
  where the agent stands), or a `devloop.toml` that is missing, invalid or has no
  `[agents.permissions]`;
- shell text outside the plain subset it understands: any `$` or backtick outside
  single quotes, globs (`* ? [ ]`), `~`, `!`, `( ) { }`, comments, here-documents,
  process substitution, zsh's `>!`, `&|` and `&!`, a variable set before a command
  (`PATH=. git status`), shell keywords (`if`, `for`, ...), a shell started any way
  but `-c`, and any character other than printable ASCII, tab and newline. For a
  commit message, use `git commit -F <file>` or `git commit -m '...'` rather than a
  here-document;
- an error of the hook's own. Claude Code lets a call go on when a hook exits with
  anything but 0 or 2, so the hook always exits 0 or 2.

## What `devloop sync` writes

When `claude` is in `agents.tools`, `devloop sync` merges the section into the project's
`.claude/settings.json`:

- `permissions.allow`: `Bash(<command>)` and `Bash(<command> *)` for each allowed command,
  so they run without a prompt;
- `permissions.deny`: `WebFetch` and `WebSearch` when `network = false`;
- `hooks.PreToolUse`: one group, matcher `*`, running the hook with
  `"onFailure": "block"` (Claude Code 2.1.295 and later), so a hook that cannot start or
  runs out of time blocks the call. The line first checks that `devloop` is on the
  agent's `PATH` and refuses every call when it is not (the entry is below);
- `sandbox`: `enabled`, `failIfUnavailable` and not `allowUnsandboxedCommands`, so Bash
  runs in the operating system's sandbox or not at all; `autoAllowBashIfSandboxed`
  false unless the project set it; and the protected paths in `filesystem.denyWrite`,
  so no allowed command rewrites the rules, except `.venv`, which `uv sync` and
  `uv run` must write inside the sandbox. The sandbox asks before any network host
  that is not in `sandbox.network.allowedDomains`, and refuses in `dontAsk` mode.

`.git` is in `denyWrite` whole. Git reads config and commands from many files in it
(`config`, `hooks`, `commondir`, `modules/*/config`, `worktrees`, `info`,
`objects/info/alternates`), and a sandboxed command that could write any of them, such
as a test runner running the agent's `conftest.py`, could make your next `git status`
run its code outside the sandbox. So inside the sandbox git can read (`git status`,
`git diff`, `git log`) but not `git add` or `git commit`. Commit yourself, or list the
git commands in `sandbox.excludedCommands` (they then run outside the sandbox, and
`devloop sync` warns that they do).

The hook entry it writes, which you can also add by hand:

```json
{
  "matcher": "*",
  "hooks": [
    {
      "type": "command",
      "command": "command -v devloop >/dev/null 2>&1 || { echo 'devloop is not on PATH: every tool call is refused' >&2; exit 2; }; exec devloop hook pre-tool",
      "timeout": 30,
      "onFailure": "block"
    }
  ]
}
```

It never weakens a setting the project already has:

- Every key it does not manage, every hook entry whose command is not exactly devloop's
  line (even one in the same group, or one that mentions the hook), and every `deny`
  and `ask` entry stay. Claude Code applies deny, then ask, then allow, in every settings
  file, so a project's own deny or ask rule wins over an entry devloop allows.
- It removes an `allow` entry only when it added it: `.devloop/permissions.json` lists
  them. A project's own entry that was there first is never listed, even one that
  matches; one you add by hand after devloop added the same entry cannot be told
  apart, and goes with it.
- A sandbox switch that is not `true` or `false` (`1`, `"true"`) stops the sync too,
  `autoAllowBashIfSandboxed` included.
- A sandbox switch the project set to the weaker value (`enabled: false`, say) stops
  the sync with an error naming it, and nothing is written. Set the stricter value or
  remove `[agents.permissions]`.
- Removing the section, or `claude` from `agents.tools`, takes out its `allow` entries
  and its hook. What stays, because
  devloop never loosens a setting, even its own: the `deny` entries (`WebFetch`,
  `WebSearch`), the sandbox switches (`enabled`, `failIfUnavailable`,
  `allowUnsandboxedCommands`, `autoAllowBashIfSandboxed`) and the `denyWrite` paths.
  Remove them by hand if you mean to.

It writes `.claude/settings.json`, never `.claude/settings.local.json` or your user
settings, and refuses a `.claude/settings.json` that is a link, since the file it leads
to may be one the agent can write. A rewritten file keeps its indent and non-ASCII text.

`devloop sync` warns when a settings file turns the hook off (`disableAllHooks`, also in
`~/.claude/settings.json`), runs `sandbox.excludedCommands` outside the sandbox, or
weakens a sandbox switch in `settings.local.json`; it only reads them.

## Set git to read only explicit bare repositories

Git takes any folder holding `HEAD`, `objects/` and `refs/` for a bare repository and
runs what its `config` names (a pager, `core.fsmonitor`) when git runs there. The hook
refuses a write of `HEAD`, of a `config` file, or of a file under `objects/` or `refs/`
when, with what the folder already holds, it would then hold `HEAD`, `objects` and
`refs`, or a `config` file and any one of them. A `config/` folder does not count. An
allowed program can still build such a folder, so git's own fix is the one that closes
it for every command:

```bash
git config --global safe.bareRepository explicit
```

With `[agents.permissions]` set, `devloop sync` warns when the value is not `explicit`
in your system or global config or on the command line, the only places git reads it
from; a value in the repository's own config does not count. It only reads the value;
it never sets it.

## What it does not do

The hook limits what the agent types, not what runs. Know its limits:

- **A protected name you link to a writable file is only as safe as that file.** If you
  make `.envrc` a link to `src/env.sh`, a write to `.envrc` is refused but a write to
  `src/env.sh` is not. Keep protected files as files, or their targets out of `writable`.

- **An allowed program can make a repository whose config git runs later.** `mkdir`,
  `cp`, `mv`, `git init` or `git clone`, or a runner such as `pytest` running the
  agent's code, can build a nested `.git` folder or a bare repository with its own
  `config`, and git runs that config later in that folder: for you, your shell prompt
  or your editor. The hook judges tool calls, not what programs do, and the sandbox
  cannot list every folder. `safe.bareRepository explicit` closes the bare half; only
  running each session in its own isolated copy of the project closes the nested
  `.git` half. Until then, use the hook while you watch the session, not unattended.

- **An allowed command can run code the agent wrote.** `uv run pytest` runs the
  agent's `conftest.py`; `make` runs its `Makefile`. An interpreter given a writable
  script (`python scripts/x.py`) runs it, since only the program is judged, and an
  allowed `uv sync` or `pip install` rewrites `.venv`. The allowlist is not a code
  boundary. Claude Code's sandbox (`sandbox.enabled`, Bash only) is the boundary for
  what those commands can reach.
- **A sandboxed command can still write `.venv`, and you run it later.** `.venv` stays
  out of the sandbox's `denyWrite` so `uv sync` works, so an allowed command (a test
  runner running the agent's `conftest.py`, say) can rewrite a program there. A program
  you later run from `.venv` outside the sandbox then runs what was written, the
  pre-push guard's `.venv/bin/devloop` included. Running each session in its own
  isolated copy of the project ([decision 0023](decisions/0023-session-isolation.md))
  closes it.
- **`writable` limits file tools and redirections, not programs.** An allowed `cp` or
  `git checkout` writes wherever the operating system lets it.
- **Option values are not paths to the hook.** `git diff --output=FILE` writes `FILE`.
- **Only Claude Code.** Other tools get no enforcement from devloop yet; see the
  [tool matrix](tool-matrix.md#permissions-and-hooks).
- **Settings outside the project win.** `.claude/settings.local.json` or your user
  settings can turn hooks off (`disableAllHooks`); devloop does not read them.
- **A link made between the check and the write.** `ln -s` (if allowed) then a
  redirection through the new link in a later call is caught; the same in one call
  is not, since the link does not exist when the hook looks.
