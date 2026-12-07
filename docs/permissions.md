# Agent permissions

`[agents.permissions]` in `devloop.toml` limits what a coding agent may run and write.
`devloop hook pre-tool` enforces it in Claude Code before every tool call. Use it when an
agent works in your project and you want its commands and writes checked.

The section is opt-in. Without it, `devloop sync` installs no hook and nothing is
limited. The rules and the reasons are [decision 0018](decisions/0018-agent-permissions.md).

```toml
[agents.permissions]
commands = ["git status", "git diff", "git log", "uv run pytest", ".venv/bin/ruff"]
network = false
writable = ["src", "tests", "docs", "changes", ".devloop/notes"]
tools = ["mcp__docs__search"]
```

| Key | Default | Meaning |
|---|---|---|
| `commands` | `[]` | Allowed commands. A command is allowed when its words start with an entry's words: `git status` allows `git status -s`, not `git push`. Words are compared exactly, so `git` and `/usr/bin/git` differ. An entry may not start with a word that runs other text (`sudo`, `env`, `timeout`, `xargs`, `bash`, `cd`, ...): list the command it would run. |
| `network` | `false` | When `false`, the hook refuses `WebFetch` and `WebSearch`. |
| `writable` | `["."]` | Paths, relative to the project root, that file tools and redirections may write ([decision 0025](decisions/0025-writable-defaults-to-the-project.md)). |
| `tools` | `[]` | Other tools, by exact name (an MCP tool, say), the hook lets through. |

Types and validation: [configuration](configuration.md#agentspermissions).

## What the hook does

Claude Code runs the hook before each tool call, with the call as JSON on stdin. The
hook only refuses: it exits 2 with the reason, which blocks the call. A call it accepts
gets no output, so Claude Code's own rules and prompts still decide it.

| Tool | Rule |
|---|---|
| `Bash` | Split at each shell operator (below) and at newlines; every simple command must be allowed. `bash -c '...'` and `sh -c '...'` are judged by the command inside. `timeout`, `nice`, `nohup`, `time` and a plain `env` are removed and the command they run is judged. After `cd`, a relative path is refused. Every file a redirection writes must be writable; `/dev/null` and `2>&1` are fine. |
| `Edit`, `Write`, `MultiEdit`, `NotebookEdit` | The file must be writable. |
| `WebFetch`, `WebSearch` | Only with `network = true`. |
| Tools that only read or plan (`Read`, `Glob`, `Grep`, `TodoWrite`, `Task`, ...) and the tools in `tools` | Pass. |
| Any other tool, MCP tools included | Refused. |

The shell operators that split a `Bash` command are `;`, `&&`, `||`, `|`, `|&` and `&`.

**Writable** means inside a `writable` path (or `/dev/null`) and not a protected path.
Links are followed, case is ignored, and a file with a second hard link is refused.

**Protected paths**, which no agent may write:

- rules and instructions: `devloop.toml`, and `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and
  `.github/copilot-instructions.md` at any depth;
- tool settings, hooks and skills: `.claude/`, `.devloop/` (except `.devloop/notes/`),
  `.mcp.json`, `.gemini/`, `.codex/`, `.agents/`, `.cursor/`, `.github/workflows/`,
  `.github/hooks/`, `.github/skills/`;
- files that run code later: `.git/` and any `.git` part at any depth, `.gitattributes`,
  `.pre-commit-config.yaml`, `.husky/`, `.envrc`, `.vscode/`, `.idea/` and `.venv/`.

**A program run by its path** (`.venv/bin/ruff`, `./scripts/check.sh`, an absolute path)
is refused from any folder but the project root. It is also refused when the file is
inside the project, under a `writable` path and not protected, since the agent could
have written it. `.venv/bin/...` passes because `.venv` is protected; `/usr/bin/git`
passes because it is outside the project. To run `scripts/check.sh`, narrow `writable`
so it does not cover `scripts/`.

**A bare command** (`git`) that the hook finds on its own `PATH` inside the project is
refused. The hook's `PATH` may differ from the agent's shell.

**Bare repositories.** The hook refuses a write that would make a folder hold `HEAD`,
`objects` and `refs`, or a `config` file with any one of them, since git takes such a
folder for a bare repository and runs what its config names. An allowed program can
still build one, so set git's own fix; `devloop sync` warns when it is not set in your
system or global config:

```bash
git config --global safe.bareRepository explicit
```

## It fails closed

A call the hook cannot judge is refused, with the reason
([decision 0003](decisions/0003-fail-closed.md)):

- input that is not a JSON object, or lacks a tool, input, command, file or absolute
  working folder; a working folder outside the project;
- `CLAUDE_PROJECT_DIR` unset, or a `devloop.toml` there that is missing, invalid or has
  no `[agents.permissions]`;
- shell text outside the plain subset it reads: `$` or a backtick outside single quotes,
  globs (`* ? [ ]`), `~`, `!`, `( ) { }`, comments, here-documents, process
  substitution, zsh's `>!`, `&|` and `&!`, `VAR=x cmd`, shell keywords (`if`, `for`,
  ...), a shell started any way but `-c`, and any character other than printable ASCII,
  tab and newline. For a commit message, use `git commit -F <file>` or
  `git commit -m '...'`;
- an error of the hook's own. It always exits 0 or 2, because Claude Code lets a call
  through on any other exit code.

## What `devloop sync` writes

When `claude` is in `agents.tools`, `devloop sync` merges into `.claude/settings.json`:

- `permissions.allow`: `Bash(<command>)` and `Bash(<command> *)` for each allowed command;
- `permissions.deny`: `WebFetch` and `WebSearch` when `network = false`;
- `hooks.PreToolUse`: the hook entry below, with `"onFailure": "block"` (Claude Code
  2.1.295 or later), so a hook that cannot start blocks the call;
- `sandbox`: `enabled` and `failIfUnavailable` on, `allowUnsandboxedCommands` off,
  `autoAllowBashIfSandboxed` off unless the project set it, and the protected paths
  (except `.venv`, which `uv sync` must write) in `filesystem.denyWrite`.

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

`.git` is in `denyWrite` whole, so inside the sandbox `git status`, `diff` and `log`
work but `git add` and `git commit` do not. Commit yourself, or list those commands in
`sandbox.excludedCommands` (they then run outside the sandbox, and sync warns).

Sync never weakens a setting:

- It keeps every key it does not manage, every other hook entry, and every `deny` and
  `ask` rule. Claude Code applies deny, then ask, then allow, so the project's own deny
  or ask wins.
- It removes only the `allow` entries it added, which it lists in
  `.devloop/permissions.json`.
- A sandbox switch set to the weaker value, or to something other than `true` or
  `false`, stops sync with an error, and nothing is written.
- Removing the section, or `claude` from `agents.tools`, removes the `allow` entries and
  the hook. The `deny` entries, sandbox switches and `denyWrite` paths stay; remove them
  by hand if you mean to.
- It writes only `.claude/settings.json`, and refuses one that is a link.

Sync also warns, without changing anything, when a settings file turns hooks off
(`disableAllHooks`, also in `~/.claude/settings.json`), runs `sandbox.excludedCommands`
outside the sandbox, or weakens a sandbox switch in `settings.local.json`.

## What it does not do

The hook limits what the agent types, not what runs.

- **An allowed command can run code the agent wrote.** `uv run pytest` runs its
  `conftest.py`, `make` its `Makefile`, `python x.py` its script; `uv sync` rewrites
  `.venv`. Claude Code's sandbox, for Bash, is the boundary for what those can reach.
- **A sandboxed command can still write `.venv`**, and you later run its programs
  outside the sandbox, the pre-push guard's `.venv/bin/devloop` included.
- **An allowed program can make a nested `.git` or a bare repository** whose config git
  runs later for you. `safe.bareRepository explicit` closes the bare half; only an
  isolated copy per session ([decision 0023](decisions/0023-session-isolation.md))
  closes the rest. Until then, watch sessions that use the hook.
- **`writable` limits file tools and redirections, not programs.** An allowed `cp` or
  `git checkout` writes wherever the operating system lets it, and an option value
  (`git diff --output=FILE`) is not judged as a path.
- **A protected name linked to a writable file** is only as safe as that file.
- **A link made and used in one call** is not caught; across two calls it is.
- **Only Claude Code.** Other tools get no enforcement
  ([tool matrix](tool-matrix.md#permissions-and-hooks)).
- **Settings outside the project win.** `.claude/settings.local.json` and user settings
  can turn hooks off; sync only warns.
