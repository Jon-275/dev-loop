# Per-tool setup matrix

Where each supported coding agent reads its instructions and its [skills](skills.md),
and what `devloop sync` writes for it. Read it when you choose `agents.skills_targets`
or add a tool. Checked against each tool's own documentation on 2026-11-22; the same
sources are recorded in `src/devloop/tools.py`. Support changes fast: re-check on every
release.

| Tool | Reads `AGENTS.md` | Adapter written | Skills folder devloop relies on |
|---|---|---|---|
| Claude Code | Only when no `CLAUDE.md` exists | `CLAUDE.md` containing `@AGENTS.md` | `.claude/skills` |
| Codex | Yes | none | `.agents/skills` |
| Gemini CLI | Only when `context.fileName` names it | `.gemini/settings.json` with `context.fileName` | `.agents/skills` (alias of `.gemini/skills`) |
| Antigravity CLI | Yes (and `GEMINI.md`) | none | `.agents/skills` |
| Cursor | Yes | none | `.agents/skills` (also reads `.cursor/skills`, `.claude/skills`) |
| GitHub Copilot | Yes (cloud agent, CLI, code review) | none | `.github/skills` |

The default `agents.skills_targets` are `.claude/skills`, `.agents/skills` and
`.github/skills`: the fewest folders that serve every supported tool.

## Notes

- **Claude Code.** A `CLAUDE.md` that imports `@AGENTS.md` loads it in every case, and
  the docs say it is never read twice. `.agents/skills` is not a Claude Code skills folder.
- **Gemini CLI.** The settings key is nested, `context.fileName`, not a top-level
  `contextFileName`; it may be a list. devloop adds `AGENTS.md` and keeps the other names
  (default `GEMINI.md`) and every other setting. Gemini CLI was replaced by Antigravity
  CLI on 2026-06-18. The conformance benchmark's `--tool gemini` renders
  `.gemini/settings.json` for its fixture; that Gemini CLI loads `AGENTS.md` through it
  has not been checked in a signed-in run.
- **Antigravity CLI** (`agy`, tool name `antigravity`). Reads `AGENTS.md` and `GEMINI.md`
  natively in the workspace and each parent up to the repository root, so it needs no
  adapter. Workspace skills come only from `.agents/skills`: a project's `.gemini/skills`
  must be renamed. Its docs do not say whether it honours `.gemini/settings.json`, which
  devloop writes for Gemini CLI only.
- **Copilot.** The cloud agent and CLI also read `.agents/skills` and `.claude/skills`,
  but Copilot in VS Code reads only `.github/skills`, so devloop requires that folder.
- **Duplicates.** Cursor and the Copilot cloud agent read more than one of the default
  folders, so they may list a skill once per folder. The copies are identical and
  `devloop doctor --check` fails if they ever differ.
- **Frontmatter.** Only `name` and `description`, with the agentskills.io rules for
  `name`: 1-64 lower-case letters, digits and single hyphens, matching the folder.
  Copilot in VS Code silently skips a skill that breaks them.

## Permissions and hooks

Whether each tool has, at project level (a file checked into the repository), the
controls `[agents.permissions]` needs, and whether devloop renders them. Checked
against each tool's own documentation on 2026-12-02. "User level" means the control
exists only in a per-user file or a command-line flag, which devloop does not write.

| Tool | Command allowlist | Blocking pre-tool hook | Network off | Writable paths | devloop enforces |
|---|---|---|---|---|---|
| Claude Code | Yes: `permissions.allow`/`deny` in `.claude/settings.json` | Yes: `hooks.PreToolUse`, exit 2 blocks | Yes: `sandbox` (Bash only) | Partly: `sandbox.filesystem` (Bash only) | Yes: `devloop hook pre-tool` |
| Codex | Not verified: no allow/deny key in the config reference; its rules page was not read | Not verified: `hooks.PreToolUse` exists in `.codex/config.toml`, blocking not documented there | Yes: `sandbox_workspace_write.network_access` | Yes: `sandbox_mode`, `sandbox_workspace_write.writable_roots` | No |
| Gemini CLI | User level only: project policy files are documented as not working yet | Yes: `hooks.BeforeTool` in `.gemini/settings.json`, `decision: "deny"` or exit 2 | Yes: `tools.sandboxNetworkAccess` | Yes: `tools.sandboxAllowedPaths` | No |
| Antigravity CLI | User level only: `permissions` in the global settings file | Yes: `PreToolUse` in `.agents/hooks.json`, `decision: "deny"` | User level only | User level only | No |
| Cursor | Not verified: its documentation site redirected elsewhere when checked | Not verified | Not verified | Not verified | No |
| GitHub Copilot | User level only: `--allow-tool`/`--deny-tool` flags | Yes: `preToolUse` in `.github/hooks/*.json`, fails closed on a non-zero exit | User level only (the cloud agent's firewall is an organisation setting) | User level only | No |

devloop enforces permissions for Claude Code only. For every other tool,
`[agents.permissions]` is instruction only: the agent is not stopped. The hooks marked "Yes" are where devloop
could add enforcement next; each needs its own adapter, checked against its docs.

Claude Code details: a `PreToolUse` command hook that exits 2 blocks the call even when
another hook allows it; any other failure, or a timeout, lets the call go on unless the
hook sets `"onFailure": "block"` (Claude Code 2.1.295 and later). A hook's "allow" only
skips the prompt: deny and ask rules still apply, in every settings scope. The sandbox
covers Bash and its child processes, not the file tools, MCP servers or hooks.

## Sources

- Claude Code: <https://code.claude.com/docs/en/memory>, <https://code.claude.com/docs/en/skills>
- Codex: <https://learn.chatgpt.com/docs/agent-configuration/agents-md>,
  <https://learn.chatgpt.com/docs/build-skills>
- Gemini CLI: <https://geminicli.com/docs/cli/gemini-md/>,
  <https://geminicli.com/docs/cli/skills/>,
  <https://antigravity.google/docs/cli/gcli-migration.md>
- Antigravity CLI: <https://antigravity.google/docs/rules>,
  <https://antigravity.google/docs/skills>,
  <https://antigravity.google/docs/cli/gcli-migration.md>
- Cursor: <https://cursor.com/docs/context/rules>, <https://cursor.com/docs/context/skills>
- GitHub Copilot: <https://docs.github.com/en/copilot/reference/custom-instructions-support>,
  <https://docs.github.com/en/copilot/concepts/agents/about-agent-skills>,
  <https://code.visualstudio.com/docs/copilot/customization/agent-skills>
- Agent Skills specification: <https://agentskills.io/specification>

Permissions and hooks:

- Claude Code: <https://code.claude.com/docs/en/hooks>, <https://code.claude.com/docs/en/settings>,
  <https://code.claude.com/docs/en/permissions>, <https://code.claude.com/docs/en/sandboxing>
- Codex: <https://learn.chatgpt.com/docs/config-file/config-reference>
- Gemini CLI: <https://geminicli.com/docs/cli/settings/>,
  <https://geminicli.com/docs/reference/policy-engine/>, <https://geminicli.com/docs/hooks/reference/>
- Antigravity CLI: <https://antigravity.google/docs/permissions/>,
  <https://antigravity.google/docs/hooks/>
- Cursor: not verified (<https://cursor.com/docs> redirected to another site on 2026-12-02)
- GitHub Copilot: <https://docs.github.com/en/copilot/reference/hooks-reference>,
  <https://docs.github.com/en/copilot/how-tos/copilot-cli/use-copilot-cli/allowing-tools>,
  <https://docs.github.com/en/copilot/how-tos/cloud-and-local-sandboxes/configuring-local-sandbox-settings>
