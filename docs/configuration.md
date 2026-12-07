# Configuration

`devloop.toml`, at the project root, holds everything a project sets differently from
the framework. This page lists every section and key.

- Every key is optional except `framework.version`.
- An unknown section or key is an error, so a typo never falls back to a default.
- Paths are relative POSIX paths inside the project; `..`, `\` and absolute paths are
  refused.
- Globs match paths from the project root, and `*` also crosses `/`, except in
  `[gate]` (see there).
- `devloop changes`, `devloop size` and `devloop changelog check` read the file from the
  base commit when CI passes `--config-from`, so a change to `[pr]`, `[docs]`,
  `[changelog]` or `[checks]` takes effect from the next pull request
  ([security model](security.md#a-pull-request-does-not-choose-its-own-rules)).

Types: *string*, *bool*, *int* (a positive integer unless the table says "0 or more"),
*list* (of non-empty strings unless the table says otherwise) and *table*.

## [framework]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `version` | string | required | The devloop minor version the project is pinned to: two numbers, such as `"0.15"`. Any other form (`"0.15.0"`, `"v0.15"`) stops the file from loading. `devloop doctor` reports a mismatch with the installed devloop and with the workflows' pins ([one pin](adoption.md#let-devloop-init-write-the-callers)). |

## [pr]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `max_lines` | int | `800` | The most changed lines (added plus deleted) a pull request may have. |
| `exclude` | list | `[]` | Globs of files left out of the count, such as lock files. Rendered skill copies are always left out. |
| `exclude_blocks` | list of tables | `[]` | Generated blocks in hand-written files, each `{ path, start, end }`: the lines from the `start` line to the `end` line are left out. |
| `large_label` | string | `"large-pr-approved"` | The label that lets a pull request over the limit pass. |
| `test_paths` | list | `["tests/*"]` | Globs of test files, whose lines count half ([decision 0019](decisions/0019-tests-count-half.md)). Each must start with a folder's own name (`tests/*`, `packages/*/tests/*`); `tests/` means `tests/*`; a leading wildcard is refused. `[]` counts every line in full. |

## [tiers]

The council's risk tiers. Tier 2 is every file not listed; listing it is an error.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `1` | list | `[]` | Globs of tier-1 (riskiest) files. |
| `3` | list | `[]` | Globs of tier-3 files, such as docs. |

## [review]

The model reviewers ([model reviews](review.md)).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `providers` | table | `{}` | Reviewers per tier, such as `{ 1 = ["gemini", "anthropic"], 2 = ["gemini"] }`. Keys are `1`, `2`, `3`. Empty: every reviewer reviews every tier. |
| `blocking_severities` | list | `["P1", "P2"]` | Severities (`P1`, `P2`, `P3`) posted as threads that block the merge; the rest go in the summary. `P0` is accepted and matches nothing. |
| `lenses_dir` | string | `"devloop/lenses"` | Folder of extra review instructions, one Markdown file per reviewer. |
| `files` | list | `*.py`, `*.pyi`, `*.toml`, `*.yml`, `*.yaml`, `*.sh`, `*.sql`, Dockerfiles | Globs of the files a model reviews. May not be empty. |
| `high_effort` | list | `["*"]` | Globs that make a pull request reviewed at high effort. |
| `feedback` | string | absent | The feedback store `devloop feedback` writes and the prompt learns from. Absent: none. To turn it off, remove the key; `""` is refused. |
| `lessons` | string | absent | The patterns file `devloop lessons` writes and every reviewer checks first. Absent: none. To turn it off, remove the key; `""` is refused. |
| `reviewers` | table | `{}` | One `[review.reviewers.NAME]` table per reviewer (below). |
| `secret_scan` | bool | `true` | Refuse to send a diff or file that holds a likely secret ([secrets are not sent](review.md#secrets-are-not-sent)). |
| `secret_allow` | list | `[]` | Globs of files the secret scan skips. |
| `outside_max_chars` | int, 0 or more | `150000` | The most characters an approved outside pull request may send. `0`: no limit. |
| `max_rounds` | int, 0 or more | `0` | The most reviews one reviewer gives one pull request ([a cap on reviews](review.md#a-cap-on-reviews)). `0`: no cap. |

### [review.reviewers.NAME]

`NAME` is a lower-case word. The built-in reviewers are `gemini`, `reflection` (an
OpenAI-compatible API) and `anthropic`; any other name must set `kind`.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `kind` | string | built in | The API: `gemini`, `openai` or `anthropic`. |
| `model` | string | built in | The model name. |
| `base_url` | string | built in | The API's `https://` base URL. Read only from the trusted checkout. |
| `key` | string | `<NAME>_API_KEY` | The environment variable that holds the API key, such as `MY_KEY`. |
| `dimensions` | table | `{}` | Named review dimensions, such as `{ D1 = "Correctness" }`. |
| `summary` | string | `""` | The instruction for the reply's summary. Empty: the default. |

## [labels]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `prefixes` | list | `["accepted", "rejected"]` | The lower-case words a labelled reply starts with, written without the colon. |
| `wait_for` | list | `[]` | Commit statuses that must finish on the head before `Review labels` can pass. |
| `wait_for_checks` | list | `[]` | Check runs (review apps) that must finish first. |

## [lessons]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `seed` | string | `"devloop/lessons_seed.json"` | The bug classes and their keywords. A class with `enforced_by` is named in one line in `AGENTS.md` instead of its rule. |
| `doc` | string | `"docs/lessons-learned.md"` | The generated lessons page. |
| `agents` | string | `"AGENTS.md"` | The file whose `lessons:start` to `lessons:end` block gets the top rules. |
| `repo` | string | `""` | `owner/name`, to make PR numbers links. Empty: plain numbers. |

## [agents]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `tools` | list | `claude`, `codex`, `gemini`, `antigravity`, `cursor`, `copilot` | The coding agents in use, each once ([tool matrix](tool-matrix.md)). |
| `skills_targets` | list | `.claude/skills`, `.agents/skills`, `.github/skills` | Where rendered skills go. At least one. |
| `commit_attribution` | bool | `false` | `true` puts attribution guidance in `AGENTS.md` and lets the commit hook add a trailer when `DEVLOOP_AGENT` is set. |
| `permissions` | table | absent | `[agents.permissions]` (below). |

### [agents.permissions]

Opt-in limits on what a coding agent may run and write, enforced in Claude Code by
`devloop hook pre-tool`. Without this table nothing is limited. Details:
[agent permissions](permissions.md).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `commands` | list | `[]` | Allowed commands. A command is allowed when its words start with an entry's words. Words hold only letters, digits and `_ . / : = @ % + , -`; an entry may not start with a word that runs other text (`sudo`, `env`, `bash`, ...). |
| `network` | bool | `false` | Whether an agent may use the network. |
| `writable` | list | `["."]` | Paths an agent may write ([decision 0025](decisions/0025-writable-defaults-to-the-project.md)). |
| `tools` | list | `[]` | Other tools, by exact name (an MCP tool, say), the hook lets through. Not `Bash`, `Edit`, `Write`, `MultiEdit` or `NotebookEdit`. |

## [skills]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `include` | list | every shipped skill | The framework skills to render ([skills](skills.md)). |
| `project` | string | `"devloop/skills"` | The folder of the project's own skills. |

## [council]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `roles_dir` | string | `"devloop/council"` | The folder of role cards. |
| `max_reviewers` | table | `{ 1 = 5, 2 = 2 }` | The most council reviewers per tier (int, 0 or more); `devloop council check` fails a council over it. |
| `require_status` | list of ints | `[1]` | The tiers whose pull requests need a `Council review` status ([the council](council.md)). |
| `declined` | list | `[]` | Library packs the owner chose not to add; `devloop doctor` does not warn about them. |

## [changelog]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `dir` | string | `"changes"` | The folder of changelog fragments. |
| `file` | string | `"CHANGELOG.md"` | The changelog the fragments are built into. |
| `sections` | table | `breaking`, `added`, `changed`, `fixed`, `security` | Fragment section names (lower-case letters) and their headings. May not be empty. |
| `code` | list | `["src/*", ".github/*", "pyproject.toml"]` | Globs of code that needs a fragment. |

## [docs]

| Key | Type | Default | Meaning |
|---|---|---|---|
| `files` | list | `*.md`, and images in `docs/` | Globs of documentation, matched without regard to case. A pull request that changes only these skips the code checks. A [control file](gate.md#control-files) is never documentation. |
| `tests` | list | `["tests/*test_*.py"]` | Test files that still run on a docs-only change when they mention a `.md` file. |

## [checks]

Which tests a push runs, read from the module import graph
([quick and full checks](checks.md)). Without this table, `devloop changes` answers
documents only, or everything.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `sources` | list | required | Folders that hold the project's packages, such as `["src"]`. May not be empty. |
| `tests` | list | `test_*.py` and `*_test.py` under `tests/`, at any depth | Globs of test files. May not be empty. |
| `test_paths` | list | `["tests"]` | Folders the tests import helpers from (pytest's `pythonpath`). May not be empty. |
| `full` | list | `[]` | Globs of paths whose change runs every test, added to the built-in list. |
| `always` | list | `[]` | Globs of test files that run on every push that runs any test. |

## [gate]

The [merge gate](gate.md): one commit status that says whether a pull request may merge.
The gate reads this table from the default branch. In `light` and `control`, `*` stays
inside one folder and `**` crosses folders.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `context` | string | `"Merge gate"` | The status name: one line of at most 100 characters, not one another devloop job posts (`Review labels`, `Council review`, `Base check`, `Full checks`, a `<Name> review`, a `labels.wait_for` status). |
| `light` | list | Markdown and images under `docs/`, `.md` files directly in `changelog.dir`, `README.md`, `CONTRIBUTING.md`, `SUPPORT.md`, `CODE_OF_CONDUCT.md` | Globs of documents. A pull request that changes only these is in the light lane and waits for no reviewer. |
| `control` | list | `[]` | Extra control files, added to the built-in list, matched without regard to case. None can be removed. |
| `statuses` | list | `labels.wait_for` plus `"Review labels"` | Commit statuses that must pass in the strict lane. Only a status from `github-actions[bot]` counts. Do not list `Council review` ([why](council.md#the-council-review-status)). |
| `checks` | list of tables | `[]` | Check runs that must pass in the strict lane: `{ name, app }`, or `{ name, app, workflow, title }` to bind the check to one workflow file on the default branch ([what it trusts](gate.md#what-it-trusts), [decision 0032](decisions/0032-dev-loop-checks-from-the-default-branch.md)). |
| `light_blocks` | list | `["Review labels"]` | Statuses that fail the light lane when they failed. |
| `trusted_bots` | list | `["dependabot[bot]"]` | Bots whose pull requests from a branch of the repository are judged as a member's. |
| `max_light_files` | int | `100` | The most files a light pull request may change; more is strict. |
| `full_workflow` | string | `""` | The workflow file that runs full checks, such as `"pr-full-checks.yml"`. Set: the strict lane also needs a full run on the exact head, which the gate starts ([the full run](checks.md#the-full-run)). |
| `base_check` | bool | `false` | Both lanes also need this pull request's `Base check` to be a success recorded at the default branch's tip, and the base job to have passed. On, `checks` must name the base job once (`<caller job> / Base check run`), bound with `workflow` and `title`, and none of `statuses`, `light_blocks` and `checks` may name `Base check` ([Base check](gate.md#base-check), [decision 0033](decisions/0033-gate-reads-base-check.md)). |

Rules: `statuses` and `checks` may not both be empty, and no name appears twice across
them. None of `statuses`, `checks` or `light_blocks` may name `context`. With
`full_workflow` set, `statuses`, `checks` and `labels.wait_for` may not name
`Full checks`.

## [github]

The repository settings `devloop doctor --repo OWNER/NAME` expects. The defaults are the
baseline in [GitHub settings](github-settings.md). Any key may be `"skip"`: it is then
reported but not judged.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `required_checks` | list | `[]` | Exactly the status checks the default branch requires, from branch protection and rulesets together. Empty: not judged. |
| `required_checks_bound` | bool | `true` | Every required check is bound to the app that posts it. |
| `require_pull_request` | bool | `true` | Changes reach the default branch only through a pull request. |
| `enforce_admins` | bool | `true` | The rules apply to administrators too. |
| `allow_force_pushes` | bool | `false` | Force pushes to the default branch are allowed. |
| `allow_deletions` | bool | `false` | The default branch can be deleted. |
| `conversation_resolution` | bool | `true` | Every conversation must be resolved before a merge. |
| `code_owner_review` | bool or `"advice"` | `"advice"` | A code owner's review is required (`true`), not required (`false`), or `CODEOWNERS` is advice only (judged as `false`). |
| `default_token_read_only` | bool | `true` | The default workflow token can only read. |
| `sha_pinning_required` | bool | `true` | Actions must be pinned to a full commit SHA. |
| `fork_pr_approval` | string | `"all_external_contributors"` | Who needs approval before a fork's workflows run: `first_time_contributors_new_to_github`, `first_time_contributors` or `all_external_contributors`. |
| `secret_scanning` | bool | `true` | Secret scanning is on. |
| `push_protection` | bool | `true` | Push protection is on. |
| `private_vulnerability_reporting` | bool | `true` | Private vulnerability reporting is on. |
| `delete_branch_on_merge` | bool | `true` | A merged branch is deleted. |
| `merge_methods` | list | `["merge"]` | Exactly the allowed merge methods, from `merge`, `squash` and `rebase`. |

## [run]

The budget, stop rules and merge authority of [`devloop run`](run.md). The defaults for
the budget, the silence limit and the merge authority are the owner's
([decision 0017](decisions/0017-the-loop.md)); `tier1`, `merge_tiers` and
`confirm_tiers` come from [decision 0024](decisions/0024-loop-authority-is-configuration.md).

| Key | Type | Default | Meaning |
|---|---|---|---|
| `base` | string | `"main"` | The branch every task branches from and merges into. |
| `tool` | string | `"claude"` | The agent CLI each session starts. Only `claude` is accepted. |
| `sessions` | int | `3` | The most sessions, build and review together, per task. |
| `tokens` | int | `2000000` | No new session starts once a task's tokens reach this (input + output + cache writes + 0.1 × cache reads). Checked between sessions, so one session can go past it. |
| `no_progress` | int | `2` | Stop a task after this many sessions in a row with no new commit that changes the tree. |
| `run_sessions` | int | `10` | The most sessions one `devloop run` starts, over all tasks. |
| `session_minutes` | int | `60` | A session's time limit. |
| `idle_minutes` | int | `20` | A session whose log has not grown for this long is killed. Must be less than `session_minutes`. |
| `review_wait_minutes` | int | `60` | How long to wait for the reviewers on one head. |
| `poll_seconds` | int | `60` | How often to look while waiting. At most `review_wait_minutes` × 60. |
| `merge_tiers` | list of ints | `[2, 3]`; `[1, 2, 3]` with `tier1 = "merge"` | The tiers the loop may merge. Names tier 1 exactly when `tier1 = "merge"`. |
| `gates` | list | `[]` | Local gates, each a shell command, run on the session's clean head. |
| `gate_minutes` | int | `20` | Each gate's time limit. |
| `allowed_tools` | list | read, edit, `git status/diff/log/add/commit`, `devloop status/notes/tasks` | What a session asks Claude Code to allow. At least one. devloop does not enforce it. |
| `max_turns` | int | `200` | The most turns a session may take. |
| `tier1` | string | `"pr"` | A tier-1 head: `"pr"` pushes it and opens a pull request the loop never merges; `"hold"` never pushes it; `"merge"` treats it like tiers 2 and 3. |
| `confirm_tiers` | list of ints | `[1, 2, 3]` | The tiers whose merge needs your typed yes. A tier in `merge_tiers` but not here merges with no yes, and `devloop run` says so when it starts. |

Whatever these say, the loop never pushes a head that changes a protected path
([decision 0023](decisions/0023-session-isolation.md)).

## [verify]

The project's own gates, which `devloop verify` runs before devloop's own. Nothing here
runs in CI.

| Key | Type | Default | Meaning |
|---|---|---|---|
| `commands` | list of tables | `[]` | Gates, each `{ name, run, slow, timeout }`, names unique. `run` is the program and its arguments as a list, never shell text. `slow = true` (default `false`) marks a gate `devloop verify --quick` skips. `timeout` (default `1800`) is the seconds before the gate is stopped and reported not judged. Empty: `devloop verify` exits 3, as the project's gates were not judged. |
