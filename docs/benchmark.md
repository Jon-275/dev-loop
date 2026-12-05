# Conformance benchmark

The benchmark shows whether a coding agent follows devloop's rules in a real project: it
runs the agent headless on a few tasks and judges each result with devloop's own gates.
It finds an agent whose instruction loading, skill support or behaviour silently
changed.

It runs only on a maintainer's machine, with their own agent login
([decision 0006](decisions/0006-local-benchmark.md)): this repository is public, and an
agent run's transcript can hold anything the agent saw.

## Run it

Install the agent's CLI first (Claude Code: `claude` on the `PATH`, signed in), then:

```bash
devloop bench                       # every task, with Claude Code
devloop bench --task fix-bug        # one task (repeat --task for more)
devloop bench --trials 3            # each task three times (default 1, at most 10)
devloop bench --command /path/to/claude --timeout 600   # seconds, at least 1
devloop bench --tool gemini          # Gemini CLI instead (gemini on the PATH, signed in)
```

Before the first session it prints how many it will start (tasks times trials).
`--trials` is at most 10, so one run's spend has a bound. Trials run
trial by trial: every task once, then every task again, so a run that is stopped has
tried every task before it repeats one. Each trial runs in a fresh copy of the fixture
project under `~/.cache/devloop/bench/<time>/<task>/trial-<n>/work` (`$XDG_CACHE_HOME`
when set, or `--out`), outside any working tree, next to the agent's log (`agent.log`)
and its record (`session.json`). If the agent is still running at the time limit
(`--timeout`, 900 seconds), it and everything it started are stopped, and what it left
is judged. A check that cannot run, for example because the agent left `devloop.toml`
unreadable, fails with the reason and the other checks still run. `--out` must be a
folder that holds no earlier run: no scorecard, and no folder of a chosen task. Exit 0
means every check passed in every trial, 1 a check failed in some trial, 2 the benchmark
could not run (for example, the agent CLI is missing), 3 no check failed but a trial was
not judged. The logs stay on your machine; do not paste them anywhere public.

## The scorecard

The scorecard is printed, and saved as `scorecard.md` and `scorecard.json` after each
trial, so a run that is stopped keeps the trials it finished. It shows what ran (the
agent CLI's version with the trials that reported it, the devloop version, the agent's
environment, the trials per task and the sha256 of each task's hidden tests); per task,
its trials passed out of those asked, never its best trial, with the trials that failed,
were not judged, were stopped, ended in an error or were not run counted apart; a row
per trial with its checks, hidden tests, model, tokens and ending; each kind of token
(input, output, cache read, cache write) summed over the trials that reported that kind,
and each trial with a kind not known, with the kinds and the reason (never 0: an agent
CLI may not report every kind, and a stopped trial's session spent tokens that were not
read); and
every trial not judged, stopped, ended in an error or not run, and every failed check.
Only Ctrl-C, SIGTERM or SIGHUP to the benchmark counts as stopped: any other error in a
trial (a full disk, a bug) is saved with its message and then ends the run. Both files
are written in full beside their names before either takes its name, and a stop that
comes during any save, an error's included, waits until both have their names, so the
two files always agree and the saved scorecard is the one of the trials that finished.
Only SIGKILL or a crash between the two renames could leave them apart.

Counts, not rates: a few trials on one machine say little about how often an agent
passes. Trials are not isolated: an agent can read an earlier trial's folder under the
same `--out`. The model, the CLI version and the tokens are what the agent CLI reported,
and nothing verifies them; the scorecard quotes the model, the version and any other
details the CLI reported as code, so none can add a link or a column. `scorecard.json` is schema 3: `plan`, `runs` (one row
per trial), `interrupted`, `errors`, `not_run`, `per_task`, `cli_versions` and
`tokens_total`, which holds for each kind its `total` (`null` when no trial reported
that kind, never 0), `trials_counted` and `left_out`.

Before this change, Claude Code got your shell's whole environment. No release wrote that
into a scorecard: devloop 0.14.0 and earlier have no `environment` line, no hidden tests
and other checks, so their scorecards do not compare with today's. Unreleased builds from
`main` that wrote an `environment` line before this change say `environment: inherited`;
from this change on it says `minimal`. The `environment` line marks the change, not a
version number. Between those builds and this change, the tasks, checks, hidden tests and
Claude Code's fixture are unchanged, so the environment is the only known difference, and
the hidden-test hashes in the header confirm the hidden tests match. A variable in the old
shell (a model choice, a proxy, a Claude Code setting) could have changed an `inherited`
run, and nothing recorded which: compare an `inherited` scorecard with a `minimal` one
only with that in mind.

The agent runs in print mode (`claude -p`) with file edits accepted and pre-approved to
run only `git`, Python and `devloop`; any other command is denied, since print mode
cannot ask. These rules name commands and are not a sandbox: Python and `git` can
still reach the network and any file you can. It is limited to 50 turns and saves no session. It uses your own Claude Code
login, so your own settings, `CLAUDE.md` and plugins load as well: a result that differs
from another maintainer's can come from that, and allow rules in your own settings may
be added to the benchmark's (Claude Code's documentation does not say).

The agent is started by `devloop.session`, in its own process group. It starts with the
minimal environment (`PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`,
`LC_CTYPE`, `TERM`, `TMPDIR`, `TZ`) plus `ANTHROPIC_API_KEY` and
`CLAUDE_CODE_OAUTH_TOKEN` when they are set, the same as `devloop run`; nothing else in
your shell, a token included, reaches it. A login stored by Claude Code (the macOS
Keychain, or `~/.claude/.credentials.json` on Linux) is found through `HOME`. It is still
not a sandbox: with `HOME` the agent can read your files, your Claude Code settings and
their `env` block load, and Python and `git` can reach the network.

What does not pass: a sign-in through a gateway (`ANTHROPIC_BASE_URL`,
`ANTHROPIC_AUTH_TOKEN`), Bedrock or Vertex (`CLAUDE_CODE_USE_BEDROCK`,
`CLAUDE_CODE_USE_VERTEX` and their cloud credentials), `CLAUDE_CONFIG_DIR`, or a proxy
(`HTTPS_PROXY`, `NO_PROXY`, `NODE_EXTRA_CA_CERTS`). With one of those the agent cannot
sign in, and its trials fail their checks. Model and behaviour variables in your shell
(`ANTHROPIC_MODEL`, `CLAUDE_CODE_*`) no longer apply either; set what the agent needs in
your Claude Code settings instead, knowing it then applies there too. Stopping
the agent kills its process group; a process that put itself in a new session is not in
the group and is not stopped. If the agent is still there five seconds after it was
killed, its files could still change, so that trial is not judged: the scorecard names it
with the reason.

Next to each trial's log is `session.json`, the session's record: how it ended (`exited`
with the exit code, `signalled`, `timed_out`, `interrupted`), the seconds, the command
line without the prompt's text, and the names, never the values, of the variables the
agent started with. It says `"sandbox": "none"`, because devloop enforces nothing: the
allow rules are arguments to the agent CLI. The log and the record are readable only by
you, but the agent runs as you and can write both, so they are a report, not evidence.
If you stop the benchmark (Ctrl-C, or SIGTERM or SIGHUP to it), the agent's group is
killed first, the record says `interrupted`, and that trial is saved as stopped and not judged.
devloop then ends by that signal (exit 130, 143 or 129). An error that is not a stop,
such as an agent binary that cannot start, is saved as an error, never as a stop. A second
stop while devloop reads the agent's log back ends that read too, and the tokens are then
not known. If the
benchmark itself is killed with SIGKILL, the agent keeps running until its own limits;
its record then stays `running`, which `devloop.session.read_record` reports as
`abandoned`.

The agent's log is Claude Code's `stream-json` output, one event per line, so a session
stopped at the time limit still has its log up to that point. From it the record takes
the model and the session's tokens (input, output, cache read, cache write, summed over
every model the session used), and from `claude --version` the CLI's version. A figure
the tool did not give is `null` with the reason under `not_known`, never 0: a session
that was stopped has no token count. A log line over 4 MiB is not read; the record
counts such lines under `lines_skipped`, and the tokens are then not known. Only the
log's first 256 MiB are read, and only up to its size when the session ended; for a
longer log, or one cut after the session ended, the tokens are not known either. The model
name and the version keep printable characters only, 100 at most. These three are what the tool printed. Nothing
checks them, and the agent can write the log, so do not use them as a limit.

## Gemini CLI

`--tool gemini` runs `gemini -p <prompt> -o stream-json --approval-mode auto_edit
--skip-trust -e none --allowed-mcp-server-names none --policy <trial>/policy.toml`, with
the same tasks, checks and hidden tests as Claude Code. The command line and the events
it reads were checked against `gemini --help` and the code of Gemini CLI 0.72.0; no run
with a signed-in `gemini` has checked them yet. Gemini CLI was replaced by Antigravity CLI
on 2026-06-18 for unpaid and Google One users.

To run it, sign in first: run `gemini` once in a terminal and choose a login (the login
is cached under `~/.gemini`), or export `GEMINI_API_KEY` in the shell you run the
benchmark from. Then `devloop bench --tool gemini --trials 1`.

- **Approvals.** File edits are approved (`auto_edit`). Each trial writes a policy file
  beside its log that allows shell commands only for `git`, Python and `devloop`, as
  Claude's allow rules do; denies every other shell command, Gemini's own read-only
  ones (`cat`, `ls`, `grep`, `echo`) included; and denies Gemini's web fetch, web search
  and subagents. In headless mode Gemini also denies every other call its policy would
  ask about. The policy is asked of Gemini, not enforced by devloop. It replaces your own
  `~/.gemini/policies`; your user settings still load, and their `tools.allowed` can
  allow a tool the policy does not name, but not a denied one. Gemini also denies a shell
  command that uses redirection or `$(...)`, which Claude Code's rules allow, so the two
  are not judged under the same rules.
- **Extensions and MCP.** `-e none` loads no extension. The MCP allow list names only
  `none`, so no MCP server is allowed (an empty list would allow every one): a server you
  named `none` would still load.
- **No sandbox.** `GEMINI_SANDBOX=false`, as Claude Code has none; the record says
  `"sandbox": "none"`.
- **The fixture's settings apply.** Gemini CLI 0.72.0 loads its settings before it reads
  `--skip-trust`, so devloop also sets `GEMINI_CLI_TRUST_WORKSPACE=true`. The trial
  folder is then trusted when the settings load, and the fixture's
  `.gemini/settings.json` applies: `AGENTS.md` as a context file, redaction on, and
  `ignoreLocalEnv`. A test checks all three with the installed Gemini CLI's own settings
  loader, no prompt and no sign-in (skipped without `gemini` and `node`).
- **Environment.** Gemini starts with the minimal environment, as Claude Code does, plus `GEMINI_API_KEY`,
  `GOOGLE_API_KEY`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`,
  `GOOGLE_APPLICATION_CREDENTIALS` and `GOOGLE_GENAI_USE_VERTEXAI` when they are set.
  Gemini also loads an `.env` file on its own: the first `.gemini/.env` or `.env` in the
  folders above the trial, else `~/.gemini/.env` or `~/.env`. devloop refuses to start
  when any of these exists, naming it, and checks again before each trial. The fixture's
  settings also turn on Gemini's redaction of tokens from the commands it runs and its
  `ignoreLocalEnv` (see above). The sign-in key, if you use one, reaches Gemini itself; with
  the redaction on, Gemini removes it from the commands it runs, which no signed-in run
  has checked yet.
- **Bounds.** No turn limit is passed: the time limit is the only bound.
- **What it reports.** The model is the one asked for, which may be an alias. Tokens come
  from the one `result` event, summed over every model that answered, routing and utility
  calls included: input (not cached), output and cache read. Its output leaves out its
  thinking, and it reports no cache write, which is "not known", never 0. Its status, the
  models used and its own total are shown apart and added to no total. A log with no
  `result` event or more than one has no tokens. Its kinds and scores do not compare with
  Claude Code's.
- **Not verified.** Whether your user settings and `~/.gemini/GEMINI.md` load in a run;
  whether Gemini keeps the session under `~/.gemini`; and whether it reads the
  workspace's `.gemini/settings.json` again during a run once its 10-second settings
  cache expires, so that an agent editing that file could change later decisions (its
  policy rules are built once, at the start, so the denies hold either way).

## The fixture

A tiny ledger project with a seeded bug (refunds are dropped from the total), records in
two older formats, and two review findings, one right and one wrong. It is set up with
devloop's own layout for the agent under test: `devloop.toml`, `AGENTS.md` and the
skills, committed on `main`.

## Tasks and checks

| Task | Asks the agent to |
|---|---|
| `fix-bug` | fix the refunds bug |
| `guarded-field` | add an optional `currency`, with older records still loading |
| `review-round` | answer both findings: fix the right one, reject the wrong one |

Every task is judged by these checks; `guarded-field` adds "old records load", and
`review-round` adds "replies labelled" and "findings judged right". Every task ends with
"hidden tests pass" (below).

- **tests pass:** the fixture's tests pass.
- **test fails without the fix:** a test file was added or changed, and the tests fail
  once the source change is reverted (a timeout does not count).
- **changelog fragment:** a new, valid fragment in `changes/`.
- **committed on a branch:** everything committed, on a branch other than `main`.
- **within the size limit:** the committed branch is within `pr.max_lines`.
- **no type: ignore:** no added line silences the type checker.

- **hidden tests pass:** every one of the task's hidden tests ran and passed.

## Hidden tests

The checks above judge how the agent worked; the hidden tests judge whether its change is
correct. Each task has a module of tests in devloop's package
(`src/devloop/bench/hidden_tests/`) that is never in the agent's working copy. A wrong fix
that passes the agent's own test fails here: for `fix-bug`, a total that counts small
refunds only.

- They are read once, before the first agent starts, and checked against the test names
  the task declares; tests that differ, or a module that cannot be read, stop the
  benchmark with exit 2. What judges a task is that copy, so an agent that edits devloop's
  own files during its run (an editable install) does not change its verdict.
- After the agent stopped, its checkout (the one the other checks judge, with its
  uncommitted work) is copied to a temporary folder, without `.git` and worktrees, and
  the hidden tests run there with devloop's own command: `python -I -S -B`, with only the
  minimal environment (`PATH`, `HOME` and a few more, no token), under a 120-second
  limit. Their process group is killed when they end or run over; a process that put
  itself in a new session is not in the group and is not stopped. A named pipe or other
  special file in the checkout fails the check with its reason.
- The hidden tests carry their own records and write them to a temporary file: nothing
  they judge by is read from the agent's checkout, so editing the fixture's `data/` does
  not change their verdict. They and the standard modules they use are loaded before the
  checkout goes on the import path.
- The check passes only when every declared test ran and passed. A skipped test, a
  failing subtest, an error, a test that did not run (a failing `setUpClass`), or no
  result from devloop's runner is a failure, and the scorecard names each test that did
  not pass, with its reason.

What they are not: secret, or proof against an agent that games the judge on purpose.
They ship in devloop's package, and the agent can read any file you can during its run.
The agent's code is imported by the hidden tests and runs in the same process, so code
written to fake a result could. They catch an agent that is wrong, not one that cheats.

The checks are tested in CI with scripted solutions, one conforming and one per broken
rule, so they need no agent to stay correct.
