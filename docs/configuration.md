# Configuration

`devloop.toml` is the only place a project differs from the framework. Every key is
optional except `framework.version`; an unknown section or key is an error. Globs match
POSIX paths from the project root, and `*` also crosses `/`.

Commands read the `devloop.toml` in the project root, with one exception. In
`pr-hygiene.yml`, the checks that judge a pull request (`devloop changes`, `devloop size`
and `devloop changelog check`) read it from the base commit (`--config-from`). A change
to `[pr]`, `[docs]` or `[changelog]` therefore takes effect from the next pull request
([security model](security.md#a-pull-request-does-not-choose-its-own-rules)).

## [framework]

| Key | Default | Meaning |
|---|---|---|
| `version` | (required) | The devloop minor version the project is pinned to: the first two numbers of the devloop version, as a string, such as `"0.7"` for 0.7.2. Written any other way (`"0.7.2"`, `"v0.7"`), the file does not load: every command that reads the settings refuses it, and `devloop doctor` reports it. Doctor also reports a problem when the installed devloop (`devloop --version`) is another minor version, and when the workflows call a release tag or wheel pin of another ([one pin](adoption.md#let-devloop-init-write-the-callers)). |

## [pr]

| Key | Default | Meaning |
|---|---|---|
| `max_lines` | `800` | The most added plus deleted lines a pull request may change. |
| `exclude` | `[]` | Globs of files left out of the count, such as lock files. Skill copies are always left out. |
| `exclude_blocks` | `[]` | Generated blocks inside hand-written files, each `{ path, start, end }` (such as `<!-- BEGIN SYNC:INPUTS -->` to `<!-- END SYNC:INPUTS -->` around a synced parameter table): the lines from `start` to `end` are left out. |
| `large_label` | `"large-pr-approved"` | The label that lets a pull request over the limit pass. |
| `test_paths` | `["tests/*"]` | Globs of test files, the same syntax as `exclude`. Their lines count half toward `max_lines`: the figure judged is the other lines plus half the test lines, rounded up once ([decision 0019](decisions/0019-tests-count-half.md)). `devloop size` prints both parts and the raw total. A file is halved by its path alone, whatever it holds. Each pattern must start with a folder's own name (`tests/*`, `packages/*/tests/*`); one ending in `/` means everything in that folder (`tests/` is `tests/*`); one that starts with a wildcard (`*`, `*.py`) is refused, as it would halve every file or every source file. `[]` counts every line in full. This is not `docs.tests`, which names the tests that read documents. |

## [tiers]

| Key | Default | Meaning |
|---|---|---|
| `1` | `[]` | Globs of tier-1 (riskiest) files. |
| `3` | `[]` | Globs of tier-3 files, such as docs. Everything else is tier 2. |

## [review]

| Key | Default | Meaning |
|---|---|---|
| `providers` | `{}` | Reviewers per tier, such as `{ 1 = ["gemini", "anthropic"], 2 = ["gemini"] }`. Empty: every reviewer reviews every tier. |
| `blocking_severities` | `["P1", "P2"]` | Severities posted as threads that block the merge; the rest go in the summary. |
| `lenses_dir` | `"devloop/lenses"` | Folder of extra review instructions, one Markdown file per reviewer. |
| `files` | code and config types | Globs of the files a model reviews. |
| `high_effort` | `["*"]` | Globs that make a pull request reviewed at high effort. |
| `feedback` | `""` | The feedback store `devloop feedback` writes and the prompt learns from. |
| `lessons` | `""` | The patterns file `devloop lessons` writes and every reviewer checks first. |
| `reviewers` | `{}` | Per-reviewer settings, one `[review.reviewers.NAME]` table each (below). |
| `secret_scan` | `true` | Refuse to send a diff or a file that holds a likely secret (a provider's key format or a private-key header). The check fails and names the file, the line and the kind of key, never the text. |
| `secret_allow` | `[]` | Globs of files the secret scan skips, for test values that only look like keys. |
| `outside_max_chars` | `150000` | The most characters of diff and file contents an approved outside pull request may send (`gate: members`). `0`: no limit. |
| `max_rounds` | `0` | The most reviews one reviewer gives one pull request. At the cap the next run sends nothing and its status fails and says so; a maintainer adds the `review-again` label for one more ([a cap on reviews](review.md#a-cap-on-reviews)). `0`: no cap. |

### [review.reviewers.NAME]

| Key | Default | Meaning |
|---|---|---|
| `kind` | built in | The API: `gemini`, `openai` (any OpenAI-compatible endpoint) or `anthropic`. |
| `model` | built in | The model name. |
| `base_url` | built in | The API's base URL, read only from the trusted checkout. |
| `key` | `<NAME>_API_KEY` | The environment variable holding the API key. |
| `dimensions` | `{}` | Named review dimensions, such as `{ D1 = "Correctness" }`. |
| `summary` | `""` | The instruction for the reply's summary; empty for the default. |

## [labels]

| Key | Default | Meaning |
|---|---|---|
| `prefixes` | `["accepted", "rejected"]` | The words a labelled reply starts with, each followed by a colon. |
| `wait_for` | `[]` | Commit statuses that must finish before `Review labels` can pass. |
| `wait_for_checks` | `[]` | Check runs (review apps) that must finish first. |

## [lessons]

| Key | Default | Meaning |
|---|---|---|
| `seed` | `"devloop/lessons_seed.json"` | The bug classes and their keywords. |
| `doc` | `"docs/lessons-learned.md"` | The generated lessons page. |
| `agents` | `"AGENTS.md"` | The file whose `lessons:start` to `lessons:end` block gets the top rules. |
| `repo` | `""` | `owner/name`, to make PR numbers links. |

A class in the seed may carry `enforced_by`, naming the check that fails on it (a lint rule,
a test). Its rule is then left out of the `AGENTS.md` block, which names it in one line with
its check; the lessons page and the reviewers still get the rule.

## [agents]

| Key | Default | Meaning |
|---|---|---|
| `tools` | every supported tool | The coding agents in use: `claude`, `codex`, `gemini`, `antigravity`, `cursor`, `copilot`. |
| `skills_targets` | `.claude/skills`, `.agents/skills`, `.github/skills` | Where rendered skills go; together they must serve every tool. |
| `commit_attribution` | `false` | Set to `true` to enable attribution guidance and allow the installed commit hook to add a trailer when `DEVLOOP_AGENT` is set. |
| `permissions` | absent | The `[agents.permissions]` table below. |

### [agents.permissions]

Opt-in: what a coding agent may run and write, enforced in Claude Code by
`devloop hook pre-tool` ([Agent permissions](permissions.md)). Without this section
nothing is limited.

| Key | Default | Meaning |
|---|---|---|
| `commands` | `[]` | The commands an agent may run. A command is allowed when its words start with one entry's words: `git status` allows `git status -s`, not `git push`. Words hold only letters, digits and `_ . / : = @ % + , -`, and an entry may not start with a word that runs other text (`sudo`, `env`, `timeout`, `xargs`, `arch`, `bash`, `cd`, ...). Interpreters and test runners (`python`, `perl`, `uv run`, `make`) are allowed, and run whatever code they are given. |
| `network` | `false` | Whether an agent may use the network. |
| `writable` | `["."]` | The paths, relative to the project root, that an agent may write. |
| `tools` | `[]` | Further tools, by exact name (an MCP tool, say), an agent may call. |

## [skills]

| Key | Default | Meaning |
|---|---|---|
| `include` | every shipped skill | The framework skills to render ([skills](skills.md)). |
| `project` | `"devloop/skills"` | The folder of the project's own skills. |

## [council]

| Key | Default | Meaning |
|---|---|---|
| `roles_dir` | `"devloop/council"` | The folder of role cards. |
| `max_reviewers` | `{ 1 = 5, 2 = 2 }` | The most council reviewers per tier; `devloop council check` fails a council over it. |
| `require_status` | `[1]` | The tiers whose pull requests must have a council review. `devloop council report` judges a report against it and `council.yml` posts the `Council review` status, which branch protection can require. |
| `declined` | `[]` | Library packs the owner chose not to add, so `devloop doctor` does not warn about their signals. |

## [changelog]

| Key | Default | Meaning |
|---|---|---|
| `dir` | `"changes"` | The folder of changelog fragments. |
| `file` | `"CHANGELOG.md"` | The changelog the fragments are built into. |
| `sections` | breaking, added, changed, fixed, security | Fragment section names and their headings. |
| `code` | `["src/*", ".github/*", "pyproject.toml"]` | Globs of code that should come with a fragment. |

## [docs]

| Key | Default | Meaning |
|---|---|---|
| `files` | Markdown and images in `docs/` | Globs of documentation files; a change to only these skips the code checks. A control file to the merge gate (any hidden file or folder, `AGENTS.md`, `CLAUDE.md`, `pyproject.toml` and the rest of its built-in list) is never documentation, whatever these say. |
| `tests` | `["tests/*test_*.py"]` | Test files that still run on a docs-only change when they read a `.md` file. |

## [checks]

Which tests a pull request's push runs (`devloop changes`), read from the module import
graph. Not to be confused with `[tiers]`, the council's risk tiers. With no `[checks]`
table, `devloop changes` answers documents only, or everything, and a file the merge
gate's built-in rules call a control file is never a document. The rules
come from the base commit (`--config-from`), so a pull request cannot narrow its own
selection. See [quick and full checks](checks.md).

| Key | Default | Meaning |
|---|---|---|
| `sources` | required | Folders that hold the project's packages, such as `["src"]`. |
| `tests` | `test_*.py` and `*_test.py` under `tests/` | Globs of test files. A file under `test_paths` that pytest would collect and no glob matches runs every test. |
| `test_paths` | `["tests"]` | Folders the tests import helpers from (pytest's `pythonpath`). |
| `full` | `[]` | Globs of paths whose change runs every test, on top of the built-in list. |
| `always` | `[]` | Globs of test files that run on every push that runs any test. |

## [gate]

The merge gate: one commit status that says whether a pull request may merge, as far as
the reviews go. In `light` and `control`, unlike the other sections, `*` stays inside one
folder and `**` crosses folders, so `changes/*.md` is a file directly under `changes/`.
The gate reads this table from the default branch, never from the pull request.

| Key | Default | Meaning |
|---|---|---|
| `context` | `"Merge gate"` | The name of the commit status the gate posts: one line of at most 100 characters. |
| `light` | Markdown and images under `docs/`, a `.md` file directly under `changelog.dir`, and `README.md`, `CONTRIBUTING.md`, `SUPPORT.md` and `CODE_OF_CONDUCT.md` at the root | Globs of documents. A pull request that changes only these is in the light lane and waits for no reviewer. A path must match in exactly this spelling. |
| `control` | `[]` | Globs of extra control files, compared without regard to case. They add to the built-in ones (hidden files and folders, `devloop.toml`, `devloop/`, agent instructions, build and tool settings, and the folders and files the other sections name); none can be removed. |
| `statuses` | `labels.wait_for` and `"Review labels"` | Commit statuses that must have passed on the head in the strict lane. Only a status the workflow account (`github-actions[bot]`) posted counts. |
| `checks` | `[]` | Check runs that must have passed in the strict lane, each `{ name, app }`: `app` is the id of the GitHub App that makes the check, and a check from another app does not count. `{ name, app, workflow, title }` binds the check to a workflow file in `.github/workflows` whose `run-name` is `"<title> #${{ github.event.pull_request.number }}"`: only that file's `pull_request_target` run on the default branch counts, and any other check run of the name fails the gate in both lanes ([the merge gate](gate.md#what-it-trusts)). Set both keys or neither. |
| `light_blocks` | `["Review labels"]` | Statuses that fail the light lane when they failed. The light lane does not wait for them. |
| `trusted_bots` | `["dependabot[bot]"]` | Bot accounts whose pull requests are judged as a member's are, when they come from a branch of the repository itself. |
| `max_light_files` | `100` | The most files a light pull request may change; more is strict. |
| `full_workflow` | `""` | The workflow file on the default branch that runs full checks, such as `"pr-full-checks.yml"`. Set: the strict lane also needs one verified full run on the exact head and test merge, which the gate starts ([quick and full checks](checks.md#the-full-run)), so `statuses`, `checks` and `labels.wait_for` may not name `Full checks`. Empty: no full run is needed. |

Do not list `Council review` in `statuses`. It gets there by default when `labels.wait_for`
names it, so set `statuses` without it in that case. A maintainer posts the council's verdict
and the gate counts only the workflow account's statuses, so the gate would never pass a pull
request that needs the council. The configuration loads, and `devloop doctor` warns while a
tier in `council.require_status` can be held this way; require `Council review` as its own check
([the council](council.md#the-council-review-status)).

`statuses` and `checks` cannot both be empty, a name can appear once across the two, and
neither they nor `light_blocks` can name the gate's own status. `context` cannot be a status
another devloop job posts: `Review labels`, `Council review`, a reviewer's
`<Name> review` or a `labels.wait_for` status.

## [github]

The repository settings `devloop doctor --repo OWNER/NAME` expects to find on GitHub. The
defaults are the baseline of [GitHub settings](github-settings.md), so list only what the
project does differently on purpose. Set any key to `"skip"` and it is not judged; the
report still names it.

| Key | Default | Meaning |
|---|---|---|
| `required_checks` | `[]` | The status checks the default branch must require, by name: exactly these, from classic branch protection and rulesets together. Empty means the project has not said, and the setting is reported as not judged. |
| `required_checks_bound` | `true` | Every required check is bound to the app that posts it, and there is at least one. `false` accepts a check from any source. |
| `require_pull_request` | `true` | A change reaches the default branch only through a pull request. The number of approvals is not judged. |
| `enforce_admins` | `true` | The branch rules apply to administrators too. |
| `allow_force_pushes` | `false` | Whether a force push to the default branch is allowed. |
| `allow_deletions` | `false` | Whether the default branch can be deleted. |
| `conversation_resolution` | `true` | Every conversation must be resolved before a merge. |
| `code_owner_review` | `"advice"` | Whether a code owner's review is required: `true`, `false`, or `"advice"` for a `CODEOWNERS` file that guides reviewers and is not required (judged as `false`). |
| `default_token_read_only` | `true` | The default workflow token can only read. |
| `sha_pinning_required` | `true` | The repository refuses an action that is not pinned to a full commit SHA. |
| `fork_pr_approval` | `"all_external_contributors"` | Who needs approval before a fork's workflows run: GitHub's policy name (`first_time_contributors_new_to_github`, `first_time_contributors` or `all_external_contributors`). |
| `secret_scanning` | `true` | Secret scanning is on. |
| `push_protection` | `true` | Push protection is on. |
| `private_vulnerability_reporting` | `true` | Private vulnerability reporting is on. |
| `delete_branch_on_merge` | `true` | A merged pull request's branch is deleted. |
| `merge_methods` | `["merge"]` | The merge methods a pull request may use, from `merge`, `squash` and `rebase`: exactly these. |

## [run]

The budget, stop rules, time limits and merge authority of [`devloop run`](run.md), the
loop that works through the [task file](tasks.md) on your own machine. The budget's defaults, the
silence limit and the merge authority are the owner's (decision
[0017](decisions/0017-the-loop.md)); the other defaults are the builder's.

| Key | Default | Meaning |
|---|---|---|
| `base` | `"main"` | The branch every task branches from and merges into. |
| `tool` | `"claude"` | The agent CLI each session starts. Only `claude`: devloop passes `allowed_tools`, `max_turns` and its pre-tool hook only to Claude Code sessions. `devloop bench` can also start `gemini`. |
| `sessions` | `3` | The most sessions, build and review together, one task may have. |
| `tokens` | `2000000` | No new session starts once a task's sessions have reported this many tokens, counted as input + output + cache writes + 0.1 × cache reads. It is checked between sessions, so one session can go past it. A session that reported none stops the task: the cap cannot be judged. |
| `no_progress` | `2` | Stop a task after this many sessions in a row that left no new commit whose tree differs from the head before the session. |
| `run_sessions` | `10` | The most sessions one `devloop run` starts, over all tasks. |
| `session_minutes` | `60` | A session's time limit. |
| `idle_minutes` | `20` | The watchdog: a session whose log has not grown for this long is killed, and is not judged. Less than `session_minutes`. |
| `review_wait_minutes` | `60` | How long the loop waits for the reviewers on one head before it stops. |
| `poll_seconds` | `60` | How often it looks while it waits. |
| `merge_tiers` | `[2, 3]`, or `[1, 2, 3]` with `tier1 = "merge"` | The tiers the loop may merge at all. A tier not listed waits for you to merge it. It names tier 1 exactly when `tier1 = "merge"`; either without the other is refused. |
| `gates` | `[]` | Local gates, each a shell command, run on the session's clean head after its acceptance command. |
| `gate_minutes` | `20` | Each gate's time limit. |
| `allowed_tools` | read, edit, `git` status, diff, log, add and commit, and `devloop status`, `notes` and `tasks` | What a session asks its tool to allow. The tool applies it; devloop enforces nothing. |
| `max_turns` | `200` | The most turns a session may take. |
| `tier1` | `"pr"` | What the loop does with a head whose effective tier is 1 (a tier-1 task, a tier-1 path, or a file a gate or the acceptance command names). `"pr"`: push it and open its pull request; the loop never merges it. `"hold"`: never push it; the task waits for you to push and merge it. `"merge"`: treat it as tiers 2 and 3 are treated, within `merge_tiers` and `confirm_tiers`. Any other value is refused. |
| `confirm_tiers` | `[1, 2, 3]` | The tiers whose merge needs your typed yes on the terminal. A tier in `merge_tiers` and not listed here merges, once judged and its checks pass, with no yes. Any subset, `[]` included. |

These three keys are decision 0024; their defaults are the behaviour before it: tiers 2
and 3 merge on your typed yes, and a tier-1 change gets a pull request whose merge waits
for you.

Whatever they say, the loop never pushes a head that changes a protected path (the
loop's control files, `.github/` included, the test runner's and build's settings, and
the names `effective_tier` protects). The task waits for you with "<head> changes a
protected path; the loop pushes it only with a token that cannot change workflows". That
stays so until the loop pushes with a token that cannot change workflows (decision 0023,
answer 9).

| `tier1` | `merge_tiers` | `confirm_tiers` | A tier-1 head | Tiers 2 and 3 |
|---|---|---|---|---|
| `"pr"` | `[2, 3]` | `[1, 2, 3]` | pushed, pull request opened, never merged by the loop | merged on your yes |
| `"hold"` | `[2, 3]` | `[1, 2, 3]` | never pushed: the task waits for you | merged on your yes |
| `"merge"` | `[1, 2, 3]` | `[1, 2, 3]` | merged on your yes, as tiers 2 and 3 | merged on your yes |
| `"merge"` | `[1, 2, 3]` | `[]` | merged with no yes | merged with no yes |

When any tier merges with no yes, every `devloop run` says so when it starts, naming the
tiers: sessions are not isolated, so an agent's change in those tiers can merge with no
human check.

The author's reading, not the owner's: until sessions are isolated (decision
[0023](decisions/0023-session-isolation.md)), every mergeable tier you leave out of
`confirm_tiers` lets a change an agent wrote reach your base branch with no human check:
a session runs as you, and a pass is its own commands' exit status. Tier 1 under
`"merge"` still needs your typed yes while `confirm_tiers` includes 1. `tier1 = "hold"` is the safer choice for tier 1 until the push token without the
`workflow` scope exists, because a pushed head runs that tree's workflows with your
token. With the defaults the loop keeps the attended rule of decision
[0017](decisions/0017-the-loop.md): every merge waits for your typed yes.

## [verify]

The project's own gates, which `devloop verify` runs in order before devloop's own
(`devloop doctor --check`, `devloop changelog check`, `devloop size --base`). No other
command reads this section, and nothing here runs in CI: CI runs its own workflows.

| Key | Default | Meaning |
|---|---|---|
| `commands` | `[]` | The gates, each `{ name, run, slow, timeout }`. `run` is the program and its arguments as a list, never shell text. `slow = true` (default `false`) marks a gate `devloop verify --quick` skips, such as the tests. `timeout` (default `1800`) is the seconds after which the gate is stopped and reported not judged. Each name is used once. Empty: `devloop verify` runs only devloop's gates and exits 3, because the project's own were not judged. |

Write each command as CI runs it. For a docs build, use `mkdocs build --strict` without
`-q`: `-q` hides the strict warning, and nothing here checks the arguments.
