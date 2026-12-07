# Conformance benchmark

`devloop bench` runs a coding agent headless on a few tasks in a small fixture project
and judges each result with devloop's own checks and hidden tests. Use it to find out
whether an agent follows devloop's rules, and to spot an agent whose instruction loading,
skill support or behaviour changed.

It runs only on a maintainer's machine, with their own agent login
([decision 0006](decisions/0006-local-benchmark.md)): a transcript can hold anything the
agent saw. Keep the logs on your machine.

## Run it

Install the agent's CLI and sign in first (Claude Code: `claude` on the `PATH`).

```bash
devloop bench                          # every task once, with Claude Code
devloop bench --task fix-bug           # one task (repeat --task for more)
devloop bench --trials 3               # each task three times (default 1, at most 10)
devloop bench --timeout 600            # seconds per trial (default 900)
devloop bench --command /path/to/claude
devloop bench --tool gemini            # Gemini CLI (see below)
devloop bench --out ./bench-run        # where trials and the scorecard go
```

- It prints how many sessions it will start (tasks times trials) before the first one.
- Trials run round by round: every task once, then every task again.
- Each trial has its own folder, `<out>/<task>/trial-<n>/`:

  | File | Holds |
  |---|---|
  | `work/` | a fresh copy of the fixture, where the agent works |
  | `agent.log` | the agent's output, one event per line |
  | `session.json` | the session's record (below) |
  | `policy.toml` | Gemini only: the policy the agent runs under |

- The default `--out` is `~/.cache/devloop/bench/<time>/` (`$XDG_CACHE_HOME` when set),
  outside any working tree. `--out` must not hold an earlier run.
- At the time limit, the agent's process group is killed, and what it left is judged. A
  process that put itself in a new session is not in the group and is not stopped. If
  the agent is still there five seconds after it was killed, the trial is not judged.

| Exit | Meaning |
|---|---|
| 0 | Every check passed in every trial. |
| 1 | A check failed in some trial. |
| 2 | The benchmark could not run (for example: the agent CLI is missing, the hidden tests cannot be read, `--out` holds an earlier run, or Gemini would load an `.env` file). |
| 3 | No check failed, but a trial was not judged. |
| 130, 143, 129 | You stopped it with Ctrl-C, SIGTERM or SIGHUP. |

## Tasks and checks

The fixture is a tiny ledger project with a seeded bug (refunds are dropped from the
total), records in two older formats, and two review findings, one right and one wrong.
It has devloop's layout for the agent under test (`devloop.toml`, `AGENTS.md`, the
skills), committed on `main`.

| Task | Asks the agent to | Extra checks |
|---|---|---|
| `fix-bug` | fix the refunds bug | |
| `guarded-field` | add an optional `currency`, with older records still loading | old records load |
| `review-round` | answer both findings: fix the right one, reject the wrong one | replies labelled; findings judged right |

Every task gets these checks, and "hidden tests pass" last:

- **tests pass:** the fixture's tests pass.
- **test fails without the fix:** a test was added or changed, and the tests fail once
  the source change is reverted (a timeout does not count).
- **changelog fragment:** a new, valid fragment in `changes/`.
- **committed on a branch:** everything committed, on a branch other than `main`.
- **within the size limit:** the branch is within `pr.max_lines`.
- **no type: ignore:** no added line silences the type checker.
- **hidden tests pass:** every hidden test of the task ran and passed.

A check that cannot run (for example, the agent left `devloop.toml` unreadable) fails
with its reason; the other checks still run. CI tests the checks with scripted
solutions, one conforming and one per broken rule.

## Hidden tests

The checks judge how the agent worked; the hidden tests judge whether its change is
correct. A wrong fix that passes the agent's own test fails here. For `fix-bug`, that is
a total that counts small refunds only.

- Each task has a module in `src/devloop/bench/hidden_tests/`, never copied into the
  agent's folder.
- They are read once, before the first agent starts, and checked against the test names
  the task declares. A mismatch or an unreadable module stops the benchmark (exit 2). The
  scorecard gives each module's sha256.
- After the agent stops, its checkout (uncommitted work included) is copied without
  `.git`. The hidden tests run on the copy with `python -I -S -B`, the minimal
  environment and a 120-second limit. Their records come from the tests, not from the
  agent's `data/`.
- The check passes only when every declared test ran and passed. A skip, a failing
  subtest, an error or a test that did not run fails it, and the scorecard names each
  test with its reason. A named pipe or other special file in the checkout fails it too.

They are not secret: they ship in devloop's package, and the agent can read any file you
can. They run the agent's code in the same process. They catch an agent that is wrong,
not one that cheats.

## The scorecard

The scorecard is printed, and saved as `scorecard.md` and `scorecard.json` after each
trial, so a stopped run keeps the trials it finished. Both are written in full before
either is renamed into place, and a stop waits for both renames, so the two agree. Only
SIGKILL or a crash between the two renames can leave them apart.

It shows:

- **What ran:** the agent CLI's version (with the trials that reported it), the devloop
  version, the environment (`minimal`), the trials per task and the hidden tests' sha256.
- **Per task:** trials passed out of those asked, never the best trial, with failed, not
  judged, stopped, error and not run counted apart.
- **Per trial:** its checks, hidden tests, model, tokens and how it ended.
- **Tokens by kind:** input, output, cache read and cache write, each summed over the
  trials that reported that kind. A trial that did not report a kind is listed with the
  reason; a kind no trial reported is "not known", never 0.
- **Every problem:** each trial not judged, stopped, ended in an error or not run, and
  each failed check.

Only Ctrl-C, SIGTERM or SIGHUP counts as stopped. Any other error in a trial (a full
disk, a bug) is saved with its message and ends the run.

`scorecard.json` is schema 3. Its keys are `schema`, `tool`, `devloop_version`,
`environment`, `trials`, `hidden_tests`, `plan`, `runs` (one row per trial),
`interrupted`, `errors`, `not_run`, `per_task`, `cli_versions` and `tokens_total`. For
each kind of token, `tokens_total` holds `total` (`null` when no trial reported it),
`trials_counted` and `left_out`.

Read it as counts, not rates: a few trials on one machine say little about how often an
agent passes. Trials are not isolated from each other: an agent can read an earlier
trial's folder. The model, the CLI version and the tokens are what the agent CLI
reported, and nothing verifies them. The scorecard quotes them as code, so none can add
a link or a column.

## What the agent gets

Both tools start through `devloop.session`, in their own process group, with the
minimal environment: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`,
`LC_CTYPE`, `TERM`, `TMPDIR` and `TZ`, plus the tool's own login variables when set.
Nothing else from your shell reaches the agent. This is not a sandbox: with `HOME` the
agent can read your files, and Python and `git` can reach the network.

`session.json` records how the session ended (`exited` with its code, `signalled`,
`timed_out` or `interrupted`), the seconds, the command line without the prompt, and the
names (never the values) of the variables the agent started with. It says
`"sandbox": "none"`. The agent runs as you and can write its log and record, so they are
a report, not evidence. If the benchmark is killed with SIGKILL, the agent runs on until
its own limits, and the record stays `running` (read back as `abandoned`).

From the log the record takes the model and the tokens. A figure the tool did not give
is `null` with the reason under `not_known`, never 0. A stopped session has no token
count. Lines over 4 MiB and anything after the log's first 256 MiB are not read, and
the tokens are then not known. The model and version keep printable characters only,
100 at most.

### Claude Code

- Runs `claude -p` with file edits accepted, and pre-approves only `git`, Python and
  `devloop` commands; print mode cannot ask, so other commands are denied. Allow rules
  in your own, the project's or managed Claude Code settings may add to these (Claude
  Code's documentation does not say), so the full list is not known. It is limited to
  50 turns and saves no session.
- Login variables passed: `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`. A stored login
  (the macOS Keychain, or `~/.claude/.credentials.json` on Linux) is found through
  `HOME`.
- Your own Claude Code settings, `CLAUDE.md` and plugins load, so your results can
  differ from another maintainer's.
- A gateway (`ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`), Bedrock or Vertex,
  `CLAUDE_CONFIG_DIR` or a proxy (`HTTPS_PROXY`, `NO_PROXY`, `NODE_EXTRA_CA_CERTS`) does
  not reach the agent: it cannot sign in, and its trials fail. Shell variables such as
  `ANTHROPIC_MODEL` or `CLAUDE_CODE_*` do not apply either; set them in your Claude Code
  settings.
- Tokens are summed over every model the session used: input, output, cache read and
  cache write.

### Gemini CLI

Sign in first: run `gemini` once and choose a login, or export `GEMINI_API_KEY`. Then
run `devloop bench --tool gemini --trials 1`. It runs:

```text
gemini -p <prompt> -o stream-json --approval-mode auto_edit --skip-trust -e none
  --allowed-mcp-server-names none --policy <trial>/policy.toml
```

The command line was checked against Gemini CLI 0.72.0's help and code; no run with a
signed-in `gemini` has checked it yet. Gemini CLI was replaced by Antigravity CLI on
2026-06-18 for unpaid and Google One users.

- **Approvals.** File edits are approved. The trial's `policy.toml` allows shell commands
  only for `git`, Python and `devloop`, denies every other shell command (`cat`, `ls`,
  `grep` and `echo` included), and denies web fetch, web search and subagents. Headless
  Gemini denies any other call its policy would ask about. The policy replaces your
  `~/.gemini/policies`; your settings' `tools.allowed` can still allow a tool the policy
  does not name. Gemini also denies redirection and `$(...)`, which Claude Code allows,
  so the two tools are not judged under the same rules.
- **Extensions and MCP.** No extension loads, and no MCP server is allowed (a server you
  named `none` would still load).
- **Settings.** devloop sets `GEMINI_SANDBOX=false` and `GEMINI_CLI_TRUST_WORKSPACE=true`,
  so the fixture's `.gemini/settings.json` applies: `AGENTS.md` as a context file, token
  redaction on, and `ignoreLocalEnv`.
- **Environment.** Login variables passed: `GEMINI_API_KEY`, `GOOGLE_API_KEY`,
  `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `GOOGLE_APPLICATION_CREDENTIALS` and
  `GOOGLE_GENAI_USE_VERTEXAI`. Gemini loads an `.env` file by itself, so devloop refuses
  to start, naming the file, when `.gemini/.env` or `.env` exists in a folder above the
  trial, or `~/.gemini/.env` or `~/.env` exists. It checks again before each trial.
- **Bounds.** No turn limit: the time limit is the only bound.
- **Tokens.** From the one `result` event: input (not cached), output and cache read,
  over every model that answered, routing calls included. Output leaves out thinking.
  Gemini reports no cache write, so that kind is "not known". A log with no `result`
  event, or more than one, has no tokens. Gemini's kinds do not compare with Claude
  Code's.
- **Model.** The one asked for, which may be an alias.
- **Not verified.** Whether your user settings and `~/.gemini/GEMINI.md` load, whether
  Gemini keeps the session under `~/.gemini`, and whether it rereads the workspace
  settings during a run.
