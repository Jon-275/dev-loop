# 0018: Agent permissions: code runners allowed, `.git` closed to the sandbox, and three refusals kept

Status: accepted, 2026-12-03.

## Decision

On 3 December 2026 the owner answered three questions about `[agents.permissions]` and
`devloop hook pre-tool`:

1. Asked whether `commands` may list code runners (interpreters and test runners, such
   as `uv run pytest`, which run code the agent wrote): "Allow, warn in docs
   (Recommended)".
2. Asked whether the sandbox's `denyWrite` should keep `.git` denied whole, so that
   `git add` and `git commit` cannot run inside the sandbox: "Accept (Recommended)".
3. Asked whether to keep refusing unknown and MCP tools unless listed, keeping devloop's
   `deny` entries when the section is removed, and refusing here-documents: "Keep all
   three (Recommended)".

## Why

The owner gave no reason with the answers. The reasons the design gives for the
behaviour the answers keep are:

- A code runner on the allowlist runs whatever code it is given, so the allowlist cannot
  bound it; the operating system's sandbox does. Refusing runners would leave most
  projects unable to run their tests.
- Inside `.git`, git reads config and commands from many files (`config`, `hooks`,
  `commondir`, `modules/*/config`, `worktrees`, `info`, `objects/info/alternates`). A
  sandboxed command that could write any of them could make the owner's next `git
  status` run its code outside the sandbox; denying the folder whole is the rule that
  cannot miss one.
- Each of the three refusals fails closed: a tool, a removed setting or a shell form
  the hook cannot judge is refused rather than let through.

## How to apply

The decision is the section above. What follows is how the code keeps it, and can
change without a new decision.

- Code runners are accepted by `_command` in `src/devloop/config/permissions.py`; only
  words that run other text (`sudo`, `env`, `bash`, ...) are refused.
  [What it does not do](../permissions.md#what-it-does-not-do) says the allowlist is not
  a code boundary.
- `deny_paths` in `src/devloop/hook/__init__.py` lists `.git` whole for the sandbox
  settings `devloop sync` renders. Git writes then need the owner, or the git commands
  listed in `sandbox.excludedCommands`, about which sync warns.
- `judge` in `src/devloop/hook/__init__.py` refuses a tool that is neither read-only nor
  listed in `tools` ([What the hook does](../permissions.md#what-the-hook-does)); the
  splitter in `src/devloop/hook/shell.py` refuses here-documents and names
  `git commit -F <file>` ([It fails closed](../permissions.md#it-fails-closed)); sync
  never removes a `deny` entry, its own included.

## Scope

`[agents.permissions]`, `devloop hook pre-tool` and the Claude Code settings
`devloop sync` renders from them. These hold for attended use until sessions run in
isolation, the owner's "Attended now, isolate next" in decision 0017; the hook cannot
stop an allowed program from building a repository whose config git runs later.
