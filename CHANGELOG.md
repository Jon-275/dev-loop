# Changelog

## [Unreleased]

### Breaking changes

### Added

### Changed

### Fixed

### Security

## 0.15.0 - 2026-12-06

### Breaking changes

- **`devloop base` no longer takes `--root`.** It never read it: `base` reads no file
  and runs no git, only GitHub's API. A call that passes it is now refused with exit 2,
  so the Base check posts its failure rather than passing. Nothing devloop ships passes
  it, and `base.yml` does not ([decision 0028](docs/decisions/0028-base-takes-no-root.md)).
- **`devloop council library` no longer takes `--root`.** It never read it: it lists the
  roles devloop ships and reads no project. A call that passes it is now refused with
  exit 2. Nothing devloop ships passes it
  ([decision 0029](docs/decisions/0029-council-library-takes-no-root.md)).
- **A malformed `framework.version` is refused when `devloop.toml` loads.** A value that
  is not two numbers, `"X.Y"`, used to load and was reported only by `devloop doctor`;
  now every command that reads the settings refuses it with exit 2, and doctor reports
  it. In CI the review, labels, merge gate and council jobs post a failure saying the
  check could not run, and the hygiene, size and drift jobs fail. Fix the value on the
  default branch before upgrading ([upgrading](docs/upgrading.md)).
- **One pin.** `devloop doctor` holds every place a project names devloop to the ref its
  workflows call: one commit or release tag across all workflows (a branch is a
  problem), each calling job's `devloop` input at that same ref (or the release's wheel
  pin, only where decision 0013 allows it), and a tag or wheel pin of the same minor as
  `framework.version`. A workflow it cannot read for this is named, never skipped.
  `devloop init --callers` now also names a caller it did not write that is pinned to a
  branch.
- **The size check fails when it cannot read git.** In CI, `devloop size` passed, marked
  advisory, when git failed, did not answer or gave output it could not read, and when
  a shallow checkout stopped at HEAD. It now exits 3, not judged, and the `PR size` job
  fails, saying why; the `large-pr-approved` label does not change that. A pull request
  that adds a file name that is not UTF-8 now fails there until it is renamed.
  `devloop size --base` names git and its reason when git fails, and asks "is it
  fetched?" only when the base is not a commit here; it refuses a `--base` that starts
  with `-` ([decision 0030](docs/decisions/0030-size-fails-closed-on-git.md)).
- **The size check fails on any doubt about the pull request.** In CI, `devloop size`
  passed with a note when the labels of a pull request over the limit could not be read,
  when a re-run had only the event payload's stale labels, on an event other than
  `pull_request` that carries a pull request (`issue_comment`, `workflow_run`, the check
  events, `merge_group`), and when HEAD was not this pull request's merge ref. Each
  now exits 3, not judged, and the `PR size` job fails, saying why. A consumer whose size
  job checks out something other than the merge ref, or runs on another pull request
  event, goes from green to red. Only `push`, `schedule`, `workflow_dispatch`,
  `release` and `create`, with a readable payload naming no pull request, still pass;
  every other event, `merge_group` included, is not judged. `pull_request_target` is measured, and `devloop size --merge REV` measures the
  merge `REV` rather than HEAD. A git timeout no longer says a re-run will help when the
  file cannot be diffed in time
  ([decision 0030](docs/decisions/0030-size-fails-closed-on-git.md)).

### Added

- **`[agents.permissions]` and `devloop hook pre-tool`.** A project can list the commands an agent may run, whether it may use the network and the paths it may write. `devloop hook pre-tool`, a Claude Code `PreToolUse` hook, refuses every tool call outside them and fails closed: shell text it does not understand, input it cannot read and its own errors are refused with a reason. See [Agent permissions](docs/permissions.md); the tool matrix records which other tools have such controls.
- **`devloop sync` renders `[agents.permissions]` into Claude Code's settings.** The allowed commands become `permissions.allow` entries, the hook is registered on every tool call and blocks when it cannot run, and the sandbox is turned on with the rules' own files write-protected. A setting the project already has is never weakened: its deny and ask rules stay, only entries devloop added are removed, and a weaker sandbox switch stops the sync. The tool matrix records which other tools have such controls.
- **Gemini CLI in the benchmark.** `devloop bench --tool gemini` runs `gemini -p` headless on the same tasks, judged by the same checks and hidden tests. Each trial writes a policy file that allows the same shell programs as Claude Code's rules, denies every other shell command and Gemini's web and subagent tools; extensions and MCP servers are off. It starts from the minimal environment plus the variables Gemini signs in with, with its sandbox off; the benchmark refuses to start while an `.env` file Gemini would load exists above the run or in the home folder, and the fixture's Gemini settings, which apply because devloop trusts the trial folder with `GEMINI_CLI_TRUST_WORKSPACE=true`, name `AGENTS.md` as a context file and turn on Gemini's redaction of tokens from the commands it runs. Gemini reports no cache write, so that kind shows as not known; its model is the one asked for, and its own total, status and models used are shown apart. No signed-in run has checked it yet.
- **Hidden tests in the benchmark.** `devloop bench` now judges whether the agent's change is correct, not only how it worked: each task has hidden tests that are never in the agent's working copy, read before the first agent starts and run after it stopped, in a copy of its checkout, with their own records, devloop's own command and the minimal environment. The new check "hidden tests pass" passes only when every declared test ran and passed, and names each one that did not. Every task now has one more check, so a task's checks-passed count is out of one more than before.
- **The box contract for session isolation.** `devloop.run.box` defines the states a box goes through, records each move in the run ledger, and sweeps what a killed run left. `devloop.run.imports` is the only way a box's work enters the clone: a bundle checked by fsck, ancestry, prerequisites and two size caps, then a compare-and-set on `run/<task>`. Nothing uses them yet (decision 0023).
- **The `Plain` box backend.** Today's behaviour behind the box contract: each box is a folder under the clone's common dir, run as the owner, and every start says that sessions are not isolated. Nothing uses it yet (decision 0023).
- **`devloop changes` says which tests a push needs.** With `[checks]`, it writes
  `scope` (`docs`, `selected` or `full`), `reason` and the counts, writes the selected
  test files with `--selection FILE`, and lists every selected and deselected file in
  the job summary. A partial run says coverage and the time budget are not judged. The
  rules come from the base; any other event, or rules not from the base, runs
  everything. `--local --base REV` previews the working tree. See
  [quick and full checks](docs/checks.md).
- **`[checks]` and the module import graph.** A new, optional `[checks]` table names
  where a project's packages and tests are, and `devloop.import_graph` reads every
  import (inside functions too, relative ones, a test's `conftest.py` and
  `pytest_plugins`, helpers beside a test, and modules a test names by a string) and
  marks each file that reaches code another way (a process, an import by name, a file
  read beside it or by a path into the source tree). What it cannot read is a doubt,
  such as a `pytest_plugins` bound any way but a literal assignment, or a star import
  of a package beside a test; with a test root at the top, every file gets a test's
  checks. Nothing uses it yet.
- **Test selection by the module import graph.** With `[checks]`, the selector picks
  the tests whose imports reach a changed module, and a changed test file selects the
  tests that import it. Any doubt runs everything: a new, removed or renamed module, a
  control or lock file, a workflow, an unknown path, a file that cannot be parsed, a
  changed module no test imports, a file pytest would collect that `checks.tests`
  misses, or doctests set in any of pytest's settings files (`.pytest.ini` and
  `.pytest.toml` included). Tests that reach code past their imports, or import no module of the project,
  always run, each named with the reason. Without `[checks]`, nothing changes.
- **`devloop ci-time`.** Reads a repository's newest completed workflow runs and shows,
  per job, how long it waited for a runner and how long it ran, and the share of job
  time spent waiting. It says whether fewer, larger jobs or fewer tests per push would
  save more. Every job or run it leaves out is counted and named.
- **Decision 0024: the loop's push and merge authority is the project's configuration.** What `devloop run` pushes and merges, and which merges wait for a typed yes, become `[run]` settings whose defaults keep today's behaviour.
- **Decision 0023: session isolation for `devloop run`.** The owner accepted the design's nine recommendations: a separate macOS user inside a Seatbelt profile, a one-time admin setup devloop prints but never runs, an API-only network through a metering proxy, and a push token without the `workflow` scope.
- **`full-checks.yml`: every check once on a pull request's exact head.** A shared
  workflow, started by `workflow_dispatch` on the default branch, that binds the run to
  the pull request's current head and test merge, runs the project's commands with only
  a read token (no secret, no OIDC token, no cache restored or saved), and posts `Full
  checks` from a job with no checkout. A run whose head or test merge has moved posts
  nothing; a cancelled or timed-out job otherwise is a failure. dev-loop calls it from
  `pr-full-checks.yml`; nothing starts it yet but a maintainer.
- **The merge gate can need one verified full run.** With `[gate] full_workflow` set and
  `gate-full.yml` called in place of `gate.yml`, the strict lane passes only on a run of
  that workflow, started from the default branch at a commit it contains, that names the
  pull request, its head and its current test-merge tree, and passed. The gate starts
  the run when the reviews are done (a job that holds only `actions: write` and
  `pull-requests: read`, and starts nothing once the head or test merge has moved), never trusts
  a `Full checks` status, and never starts a run again after one failed.
  A start that fails posts a failure while the gate's newest status on the head is
  still its own (the refresh retries it), and a second start finds the first run.
  `gate-wake.yml`, as the last job of the full-checks caller, starts the gate again when
  the run has reported, and `gate-refresh.yml` starts it again on each push to the
  default branch for pull requests whose result may be stale. Unset, the gate is as
  before.
  The gate judges a run by its bind and test jobs, reads the workflow file at the
  run's commit, and bounds how many runs it starts for one head.
- **The pre-push guard reminds you to review locally.** A completed
  `devloop review --local` (one that asked the model) records the commit it reviewed in
  the clone's git folder: the reviewer, base, time and number of finding threads, never
  the key, diff or findings. `devloop pr-open` reads it for a branch with no pull request
  yet: it warns when no review is recorded for any of the branch's own commits (those
  no other remote branch holds, up to 50), and notes how many commits ago the last one
  was. It never refuses a push and calls no
  model. The record is a note that a review ran, not proof.
- **`devloop doctor --repo` checks the Actions policy for `pull_request_target`.** A new
  line, `pull_request_target_allowed`, names each workflow of the checkout on that event
  that no active repository policy allows, in a public repository, where GitHub has not
  started such workflows without one since 2 December 2026. It is "not judged" when the
  policies cannot be read (GitHub answers them only to a token with Administration
  write), a policy has a rule it does not read, or two policies disagree. The callers `devloop init` writes on that event say so in a
  comment (so the next `devloop init --callers` updates the `base`, `council` and
  `reviews` callers it wrote), and the 0.13 to 0.14 upgrade note names every caller on the event
  ([GitHub settings](docs/github-settings.md#check-the-settings)).
  The settings-check workflow passes `--informational pull_request_target_allowed`, as
  its token can never read the policies: there the line is reported but its "not
  judged" does not count, while `devloop doctor --repo` run locally still exits 3 for it.
  `--json` records gain `informational`.
- **Decision 0020: quick checks on every push, full checks once before merge.** Records
  the owner's decision of 3 December 2026 and how the code keeps it.
- **What the coming `devloop run` decides over** (`devloop.run.api`): every read and
  write the loop makes, as one interface, so its rules are tested against a fake world.
  Not yet a command.
- **The coming `devloop run`'s side of git.** The trusted base fetched from `origin` (an
  address a setting rewrites is refused), a worktree and a `run/<id>` branch per task, a
  pushed commit that is never forced and sends only that branch (no tags, submodules or
  signing, whatever the owner's settings), a catch-up merge whatever `merge.ff` says, the
  design check, what a head changes (both sides of a move, new files, submodule
  pointers), git run with hooks, `core.fsmonitor` and the attributes file off and the
  owner's settings held in memory from the start, and a fingerprint of every git settings
  file, hook, attributes file, graft and alternate. Not yet a command.
- **`devloop run`**: works through `.devloop/tasks.json` on your own machine. Each task
  gets an agent session in its own worktree, is judged by the loop itself (its
  acceptance command and the local gates, in a fresh checkout), opened as a pull request
  with your `gh` login and reviewed; with the default settings every merge asks you on
  the terminal (`run.confirm_tiers`), and a merge that asks never happens with no
  terminal. A task that waits for you is set aside with its dependents, and
  `devloop run --release <id>` ends the wait. See `docs/run.md`.
- **`[run]` in `devloop.toml`, and decision 0017.** The budget, stop rules, time limits and
  merge authority of the coming `devloop run`, with the owner's numbers as defaults (3
  sessions and 2,000,000 weighted tokens per task, cache reads counting a tenth, stop
  after 2 sessions with no progress, a 20-minute silence limit, merge tiers 2 and 3
  only). `run.merge_tiers` cannot name tier 1, and `run.base` must be a branch name git
  allows. dev-loop's own `[tiers]` now put the loop's code (`src/devloop/run/`,
  `session.py`, `task_*.py`) in tier 1.
- **The coming `devloop run`'s side of GitHub**, through `gh` in the clone and naming
  its repository: the task's pull request (only from its own `run/<id>` branch, to the
  base, not from a fork), the gate's status at a head (only the workflow account's)
  and the council's (the workflow account's, or a council's verdict posted with
  `devloop council report --post` for this pull request, merge base and tier), a merge
  only at the judged head, and the review replies a session left, posted once and only
  to the threads it was given, each as its label then its text in a code block, so it
  links and mentions nothing. A reply a reviewer answered after a crash leaves its
  thread open; a reply that repeats an earlier round's is still posted. Not yet a
  command.
- **The run ledger and the merge tier of the coming `devloop run`.** A ledger of sessions,
  waits and stops outside the work tree, sealed so that a byte the loop did not write
  stops the run, during it or at the next (a write a crash cut short is undone); and the
  tier a change is merged as, where the loop's control files, agent instructions, the
  test runner's settings, start-up files, lock files, `*.mk` files, any top-level
  Python module or package, every file a dotted `-m` module is imported from, submodule
  pointers and the files the acceptance command and gates name (by path, folder, `.` or
  glob) are tier 1, in any letter case; a command word devloop cannot follow as a path
  makes the whole change tier 1. Not yet a command.
- **The rules of the coming `devloop run`**: which task next, when a session may start,
  when a pull request may merge (only with the owner's typed yes, and only onto a base
  its judging saw), which task waits for the owner while the others go on, and when the
  loop stops; tested over 400 random runs with crashes, GitHub faults, a moving base and
  a forged ledger. Not yet a command.
- **A watchdog for agent sessions.** `devloop.session` can stop a session whose log has
  had no new byte for a set time: its whole process group is killed and the session is
  recorded `stalled`, never as passed. The benchmark sets no silence limit and is
  unchanged. With it come the coming `devloop run`'s session starter (tokens weighted as
  the owner chose) and its judge, which runs in a fresh checkout of the head with
  `PYTHONSAFEPATH=1`.
- **Selection needs the full run.** `devloop doctor` warns about `[checks]` set without
  `gate.full_workflow`: without a full run, a selection could decide a merge.
  `docs/checks.md` describes the merge gate's part in the full run, the refresh and its
  cost, and the accepted limits.
- **`devloop status`: one screen to start a session.** It prints the task to work on and
  its acceptance command, the tasks' figures, the branch's pull request, its unresolved
  review threads and failing checks, and the newest hand-off note, reading only. A part
  it could not read (no `GITHUB_TOKEN`, no network, a broken file) says "not read" with
  its reason and makes the exit code 3; it is never shown as none. `--json` prints one
  record. The new `session-start` skill makes it the first step of a session; a new
  project gets it by default, and an existing one adds `"session-start"` to
  `[skills] include` and runs `devloop sync` ([upgrading](docs/upgrading.md)).
- **`devloop upgrade`.** With the new release installed, it renders every caller
  `devloop init --callers` wrote again at the release's commit, moves only the refs in
  any other workflow that names devloop, sets `framework.version`
  to its minor version (changing only that line), runs sync, and prints the sections of
  `docs/upgrading.md` between the old version and the new, which it does not check (exit
  3). It refuses before any write a workflow it may not move, naming each, and a run
  stopped part-way is finished by running it again. `--dry-run` writes nothing
  ([upgrading](docs/upgrading.md#devloop-upgrade)).
- **`devloop verify`.** One command runs every local gate the way CI runs it: the
  project's own commands from the new `[verify]` section of `devloop.toml` (lint, types,
  tests, the docs build), then `devloop doctor --check`, `devloop changelog check` and
  `devloop size --base`. Each gate prints its output and one line with its real exit
  code. The exit is 1 if any gate failed, 3 if none failed but one was not judged (it
  could not start, timed out or was killed) or skipped (`--quick` skips the gates marked
  `slow`), and 0 only when every gate ran and passed. The `pr-workflow` and
  `review-locally` skills use it.

### Changed

- **Benchmark tokens by kind.** A session's tokens can now have a kind not known (an agent CLI that does not report it) without the other kinds being lost, never as 0. The scorecard sums each kind over the trials that reported that kind and names the trials left out, with the kinds and the reason. `scorecard.json` is schema 3: `tokens_total` holds a `total` (`null` when no trial reported that kind), `trials_counted` and `left_out` for each kind, in place of one count and one list for all four. The owner approved the change to the token figures on 2026-12-03 (decision 0005).
- **Benchmark trials and a fuller scorecard.** `devloop bench --trials N` runs each task N times, trial by trial, and the scorecard shows every trial, each task's trials passed out of those asked (never its best trial), the agent CLI's version, the devloop version, the environment, each trial's model and tokens, and the tokens summed over the trials that reported them with the rest named. Each trial's files are now under `<task>/trial-<n>/` (they were under `<task>/`), and `scorecard.json` is schema 2: `tasks` and `chosen` are replaced by `runs` (one row per trial) and `plan`, and `not_run` lists task and trial. A trial the benchmark was stopped in is saved as stopped before it exits. The headline now counts checks over every trial that ran. `--trials` is at most 10. The owner approved the change to the headline figure on 2026-12-03 (decision 0005).
- **Without `[checks]`, a control file is never a document.** `devloop changes` counted a
  change to `.coveragerc`, `.pre-commit-config.yaml`, `.GitHub/workflows/x.yml` (only
  `.github/` in lower case was code), `AGENTS.md`, `CLAUDE.md` or `pyproject.toml` as
  documentation when a `docs.files` glob matched it, and wrote `code=false`, so the code
  checks were skipped. It now follows the merge gate's built-in control-file rules, as
  test selection does, and writes `code=true`. This changes the output for every project
  without `[checks]`: with the default `docs.files` (`*.md`), a pull request that changes
  only `AGENTS.md`, `CLAUDE.md`, a `SKILL.md`, a Markdown file under `devloop/` (council
  role cards, lenses) or a Markdown file in a hidden folder now runs every check.
- **dev-loop's own `hygiene / devloop doctor` check runs only the layout check.** The
  documents-only answer and the changelog check left it: they run from the default
  branch as `Changes from base` and `Changelog from base`.
- **dev-loop's own CI uses fewer runner slots and finishes sooner.** The tests run in
  parallel (pytest-xdist), the two longest sync tests are split into cases, and no job
  restores or saves a cache (a full run's code could write one). The documents-only
  answer, `devloop doctor` and the changelog check share one job, still reported as
  `hygiene / devloop doctor`, so an invalid changelog fragment, or a failure of the
  documents-only answer, now blocks the merge; each of the three still runs when one
  before it failed. `hygiene / Changes` and `hygiene / Changelog` are no longer separate
  checks. The council status no longer runs on a draft or on an edit that keeps the
  base. The shared workflows adopters call are unchanged.
- **The council caller skips drafts.** `devloop init --callers` writes the council caller
  with an `if:` that runs no job on a draft, or on an edit that keeps the base (the
  owner's answer of 3 December 2026, "Yes, separate PR (Recommended)"). `devloop doctor`
  warns about a caller that skips drafts without the `ready_for_review` event. See
  [upgrading](docs/upgrading.md) for a caller you wrote yourself.
- **dev-loop's own gate callers use `gate-bound.yml`.** It is `gate.yml` word for word with `actions: read`, so dev-loop's merge gate may read workflow runs; `Changes from base`, `Changelog from base` and `PR size` now wake the gate when they end. Adopters keep `gate.yml`, which asks for no `actions` scope.
- **Greptile reviews dev-loop's own pull requests when they open.** It no longer reviews every push; the maintainer asks for one more review before merge when the review rounds changed code ([decision 0027](docs/decisions/0027-greptile-reviews-on-open.md)). Projects that use devloop are not affected.
- **`devloop changes` and `devloop changelog check` take `--merge REV`, as `devloop size`
  does.** They read the pull request's merge `REV` (`REV^1..REV`) only as git objects,
  never the working tree, and accept `pull_request_target`. A merge that is not the
  event's pull request's, or a payload that cannot be read, is not judged: both exit 3,
  and `changes` answers `code=true`. `changes --merge` with a `[checks]` table is not
  judged either: its test selection still reads the working tree. Without `--merge`
  nothing changes.
- **The `reflection` reviewer is no longer offered in the documents.** It still works
  for a project that names it (decision 0021); the examples now use `gemini`,
  `anthropic` or a reviewer of your own.
  `reflection` stays a reserved name, and resolves as before. `devloop doctor` warns
  when `[review.reviewers.reflection]` sets a key of its own and no `base_url`: that
  key goes to Reflection's built-in endpoint.
- **The replay names no project of its own.** `replay.yml` takes the source repository
  as a required `repository` input (owner/name, no default) and reads it with the
  `REPLAY_READ_TOKEN` secret, in place of a fixed repository and `GTM_READ_TOKEN`.
  `scripts/replay.py` takes `--source DIR` in place of `--gtm DIR`, and its report says
  "the source".
  Manual step: create the `REPLAY_READ_TOKEN` secret before running the replay again.
- **The documentation says what is true today.** The README lists every caller
  `devloop init --callers` writes, with this repository's own copy of each, says devloop
  runs on Linux and macOS only, and points to `devloop <command> --help` for every flag;
  `pyproject.toml` has the matching operating system classifiers. The task file page
  says `files` is enforced by `devloop run`, not by `devloop tasks verify`, and the loop
  page says where session isolation stands and that a session can still reset the
  ledger and its budgets until it is built.
- **Test selection runs every test when a hidden file or folder changes.** With
  `[checks]`, a change to `.coveragerc`, `.flake8`, `.pre-commit-config.yaml`,
  `.vscode/settings.json` or anything else under a name that starts with a dot could be
  counted as a document when a `docs.files` glob matched it, and run only the document
  tests, although the merge gate calls it a control file. Selection now asks the gate's
  rule, so every file the gate's built-in rules call a control file runs everything. This
  changes which paths run everything for every project with `[checks]`: pushes that
  change a hidden file now run the whole suite.
- **The `testing-and-ci` and `address-review` skills know quick and full checks.** A
  green quick run is not the suite; the gate starts the full run, so never push to start
  one; a red `Full checks` is a failing gate, fixed with one push; never trust a status
  by its name; and `devloop ci-time` says whether to fold jobs or select tests.
- **`devloop status` gives up on GitHub sooner.** It has its own budget for GitHub's
  failures, 1 retry and 45 seconds, instead of the short jobs' 4 retries and 120 seconds,
  as the owner decided (decision 0012). Each of its requests times out after 14 seconds
  per socket operation instead of 30, so the one retry fits after an attempt that timed
  out. With no network a session's first step is told "not read" after one try, a
  15-second wait and one more try: about 43 seconds when both attempts time out.
- **Test lines count half toward the size limit.** `devloop size` counts lines in
  `pr.test_paths` (new, default `["tests/*"]`) at half: the figure judged against
  `pr.max_lines` is the other lines plus half the test lines, rounded up once. This
  changes how a reported figure is computed, which the owner approved (decision 0019).
  Every run prints both parts, the patterns and the raw total, and marks test files in
  the largest-files list. `devloop metrics` still counts the raw lines and now says so.
  Set `test_paths = []` to count every line in full.

### Fixed

- **The changelog, the benchmark's scorecards and session records are replaced whole.**
  `devloop changelog build` replaces the changelog whole, so a failed build leaves it and
  every fragment as they were; one interrupted while it deletes the fragments leaves the
  new changelog and the rest of them, which the next build deletes without adding twice. The benchmark's scorecards are written under
  random names, so a link left in the output folder is never written through, and both are
  flushed to disk before either takes its name; session records are flushed to disk too.
- **Files are replaced whole.** The feedback store, the lessons outputs and the pre-push hook are written to a temporary file and renamed into place, so an interrupted or failed write leaves the old file instead of a short one. The hook is executable from the moment it exists, and `devloop lessons` names the files it wrote and the ones it did not.
- **`Base check` no longer posts an unreadable mark when the runner cannot compute a digest.** The step that reports a failed run made the `at` mark's digest with a pipe, and a step with no `shell:` runs without `pipefail`, so a failed `shasum` left the digest empty and the mark unreadable: a later run could then settle an older record to a pass. The step now checks the digest; with none it says so and posts "cannot stand for one another", which only a new head clears.
- **A stacked pull request no longer fails `Base check` when its parent merges while a job waits.** A job whose event's base branch was merged and deleted before it ran read the branch as gone and posted "cannot stand for one another", which only a new head cleared (seen on #165). It now takes the tip the branch had when deleted from GitHub's activity log, only when the log shows one life of the branch that only moved forward; otherwise it fails as before. Never a pass it did not prove.
- **The benchmark never follows a link the agent left.** "test fails without the fix" copied the checkout following links, so a link to `/dev/zero` filled the disk, and "no type: ignore" opened untracked links, so one to a named pipe hung the run. Links are now copied as links, and an untracked link is read as its target, as git records it.
- **A benchmark scorecard that is true when the run stops.** `devloop bench` writes both scorecard files in full before either replaces the last one, and holds a Ctrl-C, SIGTERM or SIGHUP that comes during a save until both are in place, so the two always agree and a stop never leaves a finished trial named as not run. SIGTERM and SIGHUP save the stopped trial before the run ends by them. Only a stop counts as "stopped": any other error in a trial is saved under `errors` with its message. A stopped or failed trial's session is counted in the token line and named as not read.
- **The benchmark's stop-signal tests pass under nohup.** The test that sends SIGHUP to `devloop bench` starts its child with the stopping signals at their defaults, so a test run started with `nohup` or `&` no longer waits it out; a new test shows that a signal the caller ignores stays ignored.
- **`--root` means one thing on every command.** Wherever it is taken it is the
  project's folder, relative to the current folder, links followed. `devloop run` and
  `devloop notes` now resolve it too, so what they print and record names the full
  folder. `devloop changelog check --root X` works, as does `changelog --root X check`.
  `devloop main-health --root X` now runs gh in X, so without `GH_REPO` it names X's
  repository (CI sets `GH_REPO`, so nothing changes there). The commands that parse
  their own arguments no longer carry a `--root` in the top-level parser they never
  read.
- **The commit-msg hook reads the clone's `devloop.toml` from any folder.** `devloop agent
  --commit-msg` reads the file at the top of the clone git names, not in the current
  folder, so a run from a subfolder adds the trailer when the project opts in; outside a
  clone it adds none and says so. Each git call stops after the local time limit and
  says git did not answer, never blocking the commit. `devloop agent --install` writes
  the hook whole and executable; a write that fails keeps the old hook and exits 2
  naming the file, not a traceback.
- **The `run.poll_seconds` refusal names its unit:** both values, in seconds.
- **A stalled `gh` or `git` stops and says so.** `devloop main-health`, `devloop council
  report --post` and `devloop ci-time` stop each `gh` or `git` call after a bound (30 s
  for `gh`, 5 s for local `git`) and exit 2 naming the command, instead of hanging until
  the job is killed or reading the silence as "not signed in" or "no origin". An empty
  or malformed answer for main's head is exit 2 too, not "main has moved on".
  `main-health` now reads every open `main-red` issue (it read only the first 100),
  matches the title exactly, names an extra open issue with the same title when red and
  closes them all when green, and runs one report at a time for each workflow, queued,
  so two runs no longer both open the issue.
- **The merge gate's full-run reader says "could not check" where it guessed.** The
  bind and test jobs were found by the end of their names, so a job such as
  `full / Not Every check` could stand in for the test job, and with a passing result
  the gate passed. Only a maintainer could cause this, since the job must be in the
  default branch's workflow file; now the last ` / ` part of the name must be the job's
  name exactly. A comparison of a full run's commit with the default branch that was not
  one of GitHub's four answers read as "not on the default branch": the gate could start
  another run and later say it "did not finish cleanly", or pass on another, verified run
  beside it. Such an answer on any run named for this tree is now "could not check" and
  blocks a pass, and the request asks for one commit and one file. A test merge with no
  commit date counted every finished run of the head toward the start bound, so starts
  stopped early (never a pass); the test merge's date, and the creation time of each
  finished run the bound may count, must now be in GitHub's form, or the gate says
  "could not check". The start-bound count changes only in that last case. Runs for this
  head but another tree are still counted without an id check (a known limit, for its
  own change).
- **The merge gate reads every page of a full run's jobs, and skips runs of an old workflow path.** A full run with more than 100 jobs was judged by its first 100 only. With the bind job past the first 100, it read as missing: the gate started another run and ended "did not finish cleanly". With only the test job past the first 100, the gate posted "full checks missing; re-run it", which a re-run could not clear, since the re-run has the same jobs. Now every page is read, and a page that cannot be read, or fewer jobs than GitHub's `total_count`, is "could not check". A run named for the head whose workflow path is not the configured one (a run from before the workflow file was renamed) made the gate read the configured file at its commit, and fail "could not check" when that file did not exist there. Such a run can never count, so nothing more is read for it. It still counts toward the start bound, and one with no id or commit is still "could not check".
- **`devloop run` stops when git cannot read a history, and never merges after it.** Asking whether a commit is in a branch's history read every git failure (an unknown commit, a corrupt repository: exit 128) as "not in history", so the loop merged the base into the task's branch after a read that failed. Now only git's own "no" (exit 1) is "not in history"; any other failure stops the run not judged (exit 3), naming git's message, with nothing merged, pushed or opened. One case only sets its task aside: a pull request whose head on GitHub is a commit this clone does not have (pushed outside the loop, with "Update branch" say). That task waits, its replies kept, with the pull request, its head and `devloop run --release <id>` named, and the other tasks go on. A commit of the loop's own that is gone, or one git cannot open, still stops the run; a commit a partial clone lacks is never fetched to answer, and is just missing. In `devloop tasks verify`, the tasks after such a failure say `not run: git cannot read a history`. A recorded pass on a commit this clone does not have still reads as stale in `devloop status` and `devloop tasks verify`. The judging checkout that a stopped `git worktree add` left locked is now made again by the next judge, as the base checkout already was; before, every later judge of that task failed. The message for a task whose worktree folder is gone now names `git worktree unlock <path>; git worktree prune && git worktree add <path> run/<id>`, which, unlike the `git worktree add -f -f` it named before, still refuses a branch checked out elsewhere.
- **`devloop init --callers` sees more ways YAML writes a call.** A workflow that already calls one of devloop's shared workflows with a quoted `"uses":` key, an anchor or alias, a block scalar, an escape in a double-quoted string, or a `#` that is not a comment is now refused, as a plain `uses:` call was, so init no longer writes a second caller that runs the same checks. Init reads no YAML, so any mention outside a comment refuses (a `run:` line naming the call too), and the refusal says so. Still not seen: a call on the same line as, and after, a quoted string that runs over several lines and has a line starting with `#`.
- **A box's import and git reads keep their promises.** When an import's ref transaction
  fails, times out, or is killed after it commits, the refs are read back: if the import
  ref and `run/<task>` both name the head, the import stands and its record is kept,
  never over another's; if the import ref does not, the bundle is refused, and a refusal
  still writes no ref. It raises `Unsettled` when the read fails, when the record cannot
  be placed, or when the import ref names the head but `run/<task>` does not, and the
  next call, in the same process too, records the bundle. Plain's git reads its output
  against a deadline, so a process that left git's group (`setsid`) and holds the output
  no longer outlasts the time limit, and a git that closed its output is let exit before
  its group is killed.
- **A local git or ssh that does not answer is an error, never an empty answer (the rest).** The task records' git reads (`devloop status`, `devloop tasks verify`, `devloop run`) now stop after 60 s with `git <command> did not answer within 60s`: `tasks verify` exits 2 before any task runs; once one has run, it marks the task where git stalled not judged, runs no more and reports what already ran (exit 3); `status` shows the part not read; a run stops not judged and never merges the base into a branch from a history read that did not answer. The pre-push guard refuses a push, overridably, when `ssh -G` or a local git does not answer within 5 s, instead of reading the remote as "not a GitHub repository" or a stalled `git symbolic-ref` as "HEAD is detached" (exit 0); the local-review note names the timeout, and `--install` says git did not answer instead of "not inside a git repository". `devloop status`, `devloop ci-time` and `devloop run` say the remote was not read when `ssh -G` stalls. `devloop size --base` names a git timeout instead of asking whether the base is fetched, and a failure measuring the branch is exit 2, not a traceback. The model sender closes every error response it gets. The agent hook matches the project root, and a `writable` path's name, in either Unicode normalization (NFC or NFD) where a match refuses: a program reached through a link, a bare command on `PATH`, a protected name on a write's way. A git that does not answer anywhere else in a command now ends it with `devloop: git <command> did not answer within 60s` and exit 2, not a traceback.
- **A git that does not answer is stopped, and never read as an empty answer.** Every git call devloop makes through `devloop.git`, the review's reads of the pull request, the incremental review's checks and the benchmark's base reads now stops after 60 s (`git ls-remote` for a release, 120 s, with git told not to prompt for a password). The command fails with `git <command> did not answer within 60s`: `--config-from` exits 2 instead of judging the pull request by its own rules, a hosted review fails its check with an annotation, a benchmark check fails with the reason, and the council never lists the project by a walk that includes ignored files. The settings check now reads every open `repository-settings` issue, a page at a time, so it never opens a second issue when the open one is past the first 100.
- **A caller with Ctrl-C at its default is not killed by `tasks verify`.** A caller that set SIGINT to `SIG_DFL` was treated as having its own handler, so a Ctrl-C during a command was sent back to it after the command was killed, and the process ended by the signal instead of getting the interrupted result. Only a handler function the caller set, other than Python's own, now gets the stop back.
- **The one-sender test sees wrapped and hidden programs.** The test that only the GitHub client connects now also finds `gh`, `curl` or `wget` started through a wrapper (`timeout`, `sudo`), a shell script where a string reaches a shell (`bash -c`, `shell=True`, `os.system`), `os.spawn*` or `os.exec*` arguments, a spread (`[*prefix, "curl"]`), bytes, an f-string, `args=`, `.exe` or another case, and code in a string (`exec`, `eval`, `compile`, `python -c`), and a few more network modules (`smtplib`, `xmlrpc.client`, `webbrowser`). Code it cannot read is reported. A message that names `gh` no longer keeps a module's exemption for running it alive. One site is allowed by its line, counted: the benchmark's `python -c` probe.
- **`.pytest.ini` and `.pytest.toml` run every test.** pytest reads its settings from
  both, but they were missing from the control file names, so a change to one alone
  could be counted as a document when a `docs.files` glob matched it, and run only the
  document tests.
  Both are now control files by name, like `pytest.ini` and `pytest.toml`.
- **A blocked task is left alone by `devloop run`.** A task its record marks `blocked` is no
  longer judged, reviewed or merged through its open pull request, and the loop reads the
  record again before each push, reply and merge.
- **`devloop run`'s own git is bounded, and a git that does not answer is never an answer.** Every git command the loop runs in its clone now stops after 120 s for `fetch`, `push`, `worktree add` and `merge` (a filter such as git-lfs can download during the last two), 60 s for every other (`diff`, `status`, the settings it saves and its fingerprint). Before the loop starts that is exit 2, `devloop run: git fetch did not answer within 120s`; inside the loop it is a not-judged stop (exit 3), written to the ledger and noted, where before it was raised as an error the loop did not expect. A stall is never read as a conflict, as "no merge in progress" or as unchanged settings. A merge or a worktree that a stopped git (or a session) left unfinished is never used: that task waits for you, with the git commands that clear it, and the others go on. Before, the next run read the old merge's files as a conflict and aborted it, or started a session in a half-made worktree. The loop's own checkout of the base, which it makes again for each check of merged work, is cleared of a lock a stopped `git worktree add` left, so a stall never strands the runs after it.
- **The pre-push guard reads only git's own "no" as absent.** By hand outside a repository, `devloop pr-open` said "HEAD is detached" and exited 0, because any git failure read as "absent". Now only git's documented "no" (exit 1: a detached HEAD, no such branch, a setting not set) is absent; any other exit, or a git that cannot start, refuses the push (exit 1 by hand, 3 as the hook) with `git <command> exited <code>`, unless `ALLOW_PUSH_TO_FINISHED_PR=1`. A `--remote` that is not there now refuses, naming it (`remote 'nosuch' has no push URL here`), where it was read as "not a GitHub repository" and passed. The local-review note stays a note, and `--install` outside a repository still exits 2.
- **The model sender reads a capped body.** A Gemini or OpenAI-compatible reviewer's answer over 4 MiB now fails the request as `AnswerTooLarge` (not retried, its tokens counted as unknown), never a partial or empty review, and its message holds no byte of the answer; only the first 64 KiB of an error's body is read, and a longer one keeps its status, so a retry by status still works. Before, both were read whole into memory.
- **A task blocked while its checks stay pending is left aside.** When `devloop run` waits on a pull request's checks for `run.review_wait_minutes` and they are still pending, it reads the task's record again: a task you blocked meanwhile is left aside, with a warning that its reviewers had not finished, instead of stopping the whole run as not judged. A task not blocked still stops the run not judged.
- **`devloop run` keeps a review session's replies in its ledger until they are posted.** A crash between the push and the post no longer loses them: the next run posts them before anything else, so a `rejected:` reply still holds the task, and the loop refuses to merge a task whose replies are not posted. A session that left no replies posts nothing and holds nothing. Replies left for another pull request wait for the owner; `devloop run --release <id>` then drops them, and the next run records and says which replies it dropped. The ledger refuses to write an event it would refuse to read. `src/devloop/git.py`, which accepts `run.base`, is now tier 1 in dev-loop's own `devloop.toml`.
- **The loop still starts only Claude Code.** `run.tool` stays `claude` now that `devloop bench` can also start `gemini`: devloop passes `allowed_tools`, `max_turns` and its pre-tool hook only to Claude Code sessions. A test that required the two lists to be equal failed on main once the Gemini adapter merged.
- **The run says what a wait holds, and stops waiting for a blocked task.** A stop that lists a task waiting for you now says when the replies of its last review session are held by that wait and will be posted once you release it (while its pull request is open and the task is not blocked), and `--release` says so too. A task you block while its pull request's checks are pending is set aside at the next look instead of after `run.review_wait_minutes`. A judging checkout that git refuses says git's reason instead of the whole command line, with its paths.
- **The test guard against hand-made shells sees more forms.** `tests/test_runner_shell.py`
  now catches a shell after a wrapper (`env -i`, `timeout 5`, `sandbox-exec -p ...`), before
  a flag, in a split string (`shlex.split("bash -eo pipefail -c ...")`), and from a bare
  import (`getoutput`, `system`); its docstring names the forms it still cannot see. The
  check that keeps a whole-file exemption from hiding a workflow harness now has its own test.
- **A session test no longer fails now and then under load.** The test that checks a process which left the agent's group cannot hold the launch let the agent end before that process had left; the launch then killed the group, process included, and the test waited for a file it never wrote. The agent now ends only once the process has left. No devloop code changed.
- **Reviews work in SHA-256 repositories.** `devloop review` read attributes from the SHA-1
  empty tree and checked tree ids as 40 digits, so in a SHA-256 clone every review diff and
  incremental review failed. The empty tree now comes from one resolver, keyed by the
  repository's object format; an unknown format stops the size check, review and council
  with the reason.
- **`devloop tasks verify` and `devloop verify` always kill a stopped command's group.** SIGTERM, SIGHUP or Ctrl-C that landed while an acceptance command or a gate was starting could skip the kill, so it and what it started kept running. Both now note the signal and act on it inside the wait, where the group is always killed, a stop noted before a command starts starts nothing, and a command that ends just after a stop is not judged; what is not yet run is still reported as not run, and `devloop verify` still exits 130. A signal the caller ignores stays ignored (SIGHUP under `nohup` no longer stops the run), and a caller's own handler gets its stop once the group is killed.
- **A review names feedback it could not read.** A review whose feedback store or lessons
  file cannot be used says so in its summary and its log, naming the file and why, instead
  of running without suppressions or failure patterns in silence. A store that is not
  UTF-8, is nested too deeply, holds a number too long to read or has a list of the wrong
  type no longer stops the review. A missing file is still silent (decision 0026).
- **Workflow step tests run each step as GitHub does.** The tests ran the shared workflows' steps with `pipefail` (some with `-u`), which the runner does not use for a step with no `shell:` set, so a pipe that hid a failure passed the tests and failed open on the runner. One shared test helper now takes each step's shell from its workflow, the step's own setting first, and refuses a shell, step or working directory it cannot place.

### Security

- **The benchmark's Claude Code agent no longer gets your shell's tokens.** It starts with the minimal environment and only `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN`, as `devloop run` does; its scorecard's `environment` line says `minimal` (docs/benchmark.md says what that line marks and which older scorecards compare).
- **dev-loop's own changes, changelog and size checks are judged by the default branch.**
  They run on `pull_request_target` from the default branch's workflow and code, and read
  the pull request only as git objects, so its own code no longer runs them. A workflow
  the pull request adds can still post a check of the same name
  ([decision 0032](docs/decisions/0032-dev-loop-checks-from-the-default-branch.md)).
- **The merge gate checks where dev-loop's own checks came from.** `Changes from base`, `Changelog from base` and `PR size` count only from the default branch's `pull_request_target` run for this pull request and head; a check run of the same name from any other workflow or app fails `Merge gate` in both lanes. `gate.checks` entries take `workflow` and `title` to bind a check this way. People with push access stay trusted (decision 0032).
- **The hook refuses a program the agent could have written, run by its path.** `devloop hook pre-tool` now refuses an allowed command run by a path (`scripts/check.sh`, `./x`, an absolute path, through `timeout`, `env`, `sh -c` and the other wrappers) when the file it leads to, links followed and case ignored, is inside `agents.permissions.writable` and not protected: the agent could rewrite it and then run what it wrote. `.venv` is now protected from file tools (not from the sandbox, so `uv sync` still works), so `.venv/bin/<tool>` keeps working. Breaking for some projects: with `writable` unset (the whole project, [decision 0025](docs/decisions/0025-writable-defaults-to-the-project.md)), a listed `scripts/*.sh` or `node_modules/.bin/*` is refused after upgrading; to allow it, list `writable` so it does not cover that program's folder.
- **Model requests follow no redirect.** A reviewer endpoint that answers with a redirect now fails the request with its status; before, the Anthropic reviewer resent the prompt to the redirect's host, and the other reviewers read the redirect host's answer as the review.
- **`devloop run` never pushes a head that changes a protected path, and three `[run]` keys set what it does with tier 1 and which merges need your yes.** The loop pushed a session's commit before checking it, so a session that added a `.github/workflows` file with `on: push` had it run with the repository's secrets under the owner's token. Now a head that changes a protected path (`.github/` included) waits for the owner in every mode, until the loop pushes with a token that cannot change workflows. `run.tier1` (`"pr"`, the default: push and open the pull request, never merge; `"hold"`: never push; `"merge"`: as tiers 2 and 3), `run.confirm_tiers` (default `[1, 2, 3]`: the tiers whose merge needs the typed yes) and `run.merge_tiers`, which may name 1 only under `"merge"`, are decision 0024. The merge itself refuses a tier it may not merge, whatever path led there, and a run that may merge any tier with no yes says so at every start.
- **A pull request's `.gitattributes` and binary files no longer hide its size.**
  `devloop size` read attributes from the checkout, so a pull request that added
  `* -diff` or `* binary` counted 0 lines and passed any limit; one NUL byte near a
  file's start did the same. Attributes now come from the empty tree, so no
  `.gitattributes` changes the count, and a file git calls binary has its lines counted
  as text and is named, with its lines
  ([decision 0031](docs/decisions/0031-size-counts-every-file.md)). A submodule counts
  even when `.gitmodules` says `ignore = all`, a colored-diff or `diff.relative` setting in git config
  hides no lines, and a project in a repository subfolder counts its binary files and
  marked blocks in full. A text file kept out of the count with
  `-diff`, and a real binary such as an image, now count: list them in `pr.exclude`.
  `devloop size` needs git 2.41 or later; an older git leaves the size not judged.

## 0.14.0 - 2026-12-02

### Breaking changes

- **`devloop size` reads labels from github.com only: GitHub Enterprise Server is no longer supported.** Its label read now goes through devloop's one GitHub client, so the token goes only to `https://api.github.com/`, no redirect is followed, and a read that fails in passing is tried again within a short job's budget. A `GITHUB_API_URL` that names another host is not followed and nothing is sent: the check uses the event payload's labels and says why, as it does when the read fails. See decision 0012.

### Added

- **`Base check` is documented, and `devloop doctor` checks its caller.** A new page, `docs/base-check.md`, says why the status exists, what each text means and what to do, the rule, how to set it up and what it does not cover. `devloop doctor` and `devloop council check` warn about a workflow that calls `base.yml` without all seven of its `pull_request_target` types. `docs/status-checks.md` gains the queue (rule 4) and two facts about events (rule 11): a run started by an edit tests the old merge, and a job skipped by a condition reports success. Decision 0011 records what the owner accepted.
- **The rules of the `Base check` status** (`devloop.base_check`). Most checks on a pull request depend on its base, and when the base changes with the head unchanged they cannot be run again against the new one (a run started by the edit tests the old merge). `Base check` keeps, on each head, the newest base its checks ran against, and is a success only while the pull request's base contains it and no file the pull request changes was changed between the two; the record then moves forward. Otherwise it fails until the base contains the record again, or the branch is pushed to or updated. If checks on the head ran against bases that cannot stand for one another, only a new head clears it. A read that fails is a failure the next run can clear, and the base a check ran against is kept as a mark on the commit so that it is not forgotten. An event that changes none of this posts nothing. Nothing calls it yet: the command and the workflow are the next change.
- **The record a `Base check` status will keep, and the reads it needs** (`devloop.base_record`): a status description that ends with the pull request's number and a base commit, read back by one function; a mark of the same shape for a base a check ran against that is not settled into the record yet; both found through every status on a commit, so one posted on top erases nothing; and a comparison of two commits. Nothing calls it yet: the check itself is the next change.
- **The reads the `Base check` needs to know which commit the tests ran against** (`devloop.base_record`): a branch's tip, read by its name as one percent-encoded segment of the path after the name is checked against git's own rules, with a reply for another branch refused and a branch that is gone (GitHub's 404 "Branch not found") told apart from a read that failed, any other 404 included; and a third ending for a status, `[#<number> at <40 hex>]`, a digest of an event's base commit and base branch for when that branch could not be read. A refused call now carries its HTTP status and GitHub's message. Nothing uses the new reads or writes the new ending yet, and a run that meets one fails instead of passing over it: the rule that closes the gap for the tests is the next change.
- **`devloop base` and the shared `base.yml`: the `Base check` status on pull requests.** `base.yml` runs `devloop base` on every event that runs a check and on `edited` (which a change of base sends), and posts whether the head's checks ran against a base the pull request's base contains. Runs for one pull request wait in a queue (`queue: max`, which GitHub documents for github.com and Enterprise Cloud): none overlaps another and up to 100 wait their turn; GitHub cancels any beyond that. Seen on dev-loop in a trial workflow with the same kind of group: four pushes within six seconds ran one after another and none was cancelled. When devloop could not say what it did, or the run was cancelled after it started or timed out, the workflow's last step writes a failure; for an event on which a check ran that is a mark of the event (a digest of its base commit and base branch) on the event's own head, so a later run that knows that event settles it, and for a fork's pull request it writes nothing on a commit a branch of the repository heads, unless that cannot be read. dev-loop calls it on its own pull requests (`base-trusted.yml`). The status is reported only: no gate or branch protection waits for it yet, and a pull request with no record is pending until it is pushed to.
- **`docs/council.md` describes proof blocks**: the form of a block, what `devloop council report --require-proof` refuses, what the check shows and what it does not (it checks the form, it runs no command), and that the default is off. The section was held back from the pull request that added the flag, to keep that one within the size limit.
- **A council report can carry its proof in a form `devloop council report` checks.**
  A fenced block per finding, `` ```proof P1 open F1 ``, holds the command that was run
  and its output. With `--require-proof`, a report that counts a P0 or P1 with no such
  block, or whose blocks say a finding is open that the counts leave out, is refused:
  exit 2, not judged, nothing posted. devloop checks that the proof is there, well
  formed and counted; it does not run the command. Without the flag the verdict
  and the exit code are unchanged, and `devloop council report` prints one new line,
  `Proof: not checked…`, before the verdict line: read the verdict from the last line.
  With the flag, a report that counts no P0 or P1, holds no proof fence and has no odd
  line break gives the same verdict; one that quotes a proof fence or holds a form feed
  is refused.
- **`devloop --version`, and a named problem for a malformed `framework.version`.** `devloop --version` prints the installed version as `devloop X.Y.Z` and exits 0. `devloop doctor` now says when `framework.version` is not written as two numbers (`"0.13.0"`, `"v0.13"`), and what to write, where it used to say only that another devloop was installed. The value is shown escaped and cut to 40 characters. Every `devloop.toml` that loaded still loads: only `doctor` judges the form.
- **`devloop doctor` warns when the merge gate is told to wait for `Council review`** while a tier in `council.require_status` needs the council. A maintainer posts the council's verdict, and the gate counts only statuses the workflow account posted, so such a gate never passes a pull request that needs the council. The configuration still loads, as it did, and the warning says to set `gate.statuses` without it and require `Council review` as its own check.
- **`devloop init --callers` writes five more callers.** `validation` (`pr-validation.yml`), `size` (`pr-size.yml`), `drift` (`drift-check.yml`), `metrics` and `settings` join `council` and `base`. `validation` and `drift` run on pushes to the default branch, so they need its name: `--default-branch`, which has no default (decision 0016). A workflow that already calls `pr-hygiene.yml` refuses `validation` and `size`, whose checks it runs.
- **`devloop init --callers reviews,review-replies` writes the model review callers.** `reviews` calls `unapprove.yml`, `review.yml` once for each reviewer of `--reviewers` (each passed its own key's secret by name, never `secrets: inherit`), then `labels.yml` and `gate.yml`; `review-replies` runs the labels check and the gate on reviews and replies. The key-holding caller is pinned to a commit and a tag is refused (decision 0016). Reviewer names are capped at 90 characters, secret names at 100.
- **`devloop init --callers` writes the caller workflows.** `devloop init --callers council,base` writes a caller file for each name from templates that ship with devloop, all pinned to one ref (`--ref`, or the commit an install from `Jon-275/dev-loop` records), with the events and permissions each shared workflow needs. It replaces only a file it wrote and nobody changed, refuses the whole run when another file or another caller of the same workflow stands in the way, and a stopped run is finished by running the same command again. `devloop init` without `--callers` writes no workflow, as before. See [adoption](docs/adoption.md).
- **`devloop notes add`.** A session appends a hand-off note for its branch to `.devloop/notes/` in the main checkout (never committed): the commit and the count of uncommitted paths devloop saw (each new file counts), and what the caller said it tried, what is next, the gate results it reports and its tokens. The add that creates the file writes a line saying it is data, not instructions, first (a file that existed empty or was written by an older version has none, and two first adds at once can put a note above it); a read skips that line wherever it is. Nothing is written through a link or into a file git would commit, an append changes no earlier note, and `devloop.notes.read` returns the newest notes and counts everything it leaves out.
- **`devloop notes show`.** The next session prints the branch's newest hand-off notes (3 unless `--last` says otherwise) under fixed lines that say they are data, not instructions, with what devloop saw apart from what the caller said, and a count of every note or line it leaves out. The `lessons-intake` skill runs it at the start of a task and leaves a note at the end ([notes](docs/notes.md)).
- **dev-loop has its own council.** Ten role cards in `devloop/council/`, tier-1 paths in `devloop.toml`, and decision 0007: a tier-1 or tier-2 change to dev-loop is designed with its summoned reviewers before it is written and reviewed by them before merge.
- **A release carries its wheel.** The release job builds one wheel from the tagged commit, under the build tools fixed by hash, and publishes it as the release's one file, in the same command that creates the tag. `devloop release-wheel` records it: the release notes end with the wheel's pin, `dev-loop==X.Y.Z --hash=sha256:<hex>`, the SHA-256 of the file that was uploaded. The job's last step downloads the published wheel and fails if it is not the file it built. Releases up to 0.13.0 have no wheel.
- **A record of every agent session.** `devloop.session.launch` writes `session.json` beside the agent's log: how the session ended, the seconds, the command line without the prompt's text, and the names, never the values, of the variables the agent started with. It is written when the session starts and replaced in one step when it ends, also when the benchmark is stopped; a record left `running` by a harness that died reads `abandoned`. It says `"sandbox": "none"`: devloop enforces nothing.
- **Model, CLI version and tokens of each agent session.** `devloop bench` now runs Claude Code with `--output-format stream-json --verbose`, so `agent.log` is one event per line, and each task's `session.json` records the CLI's version, the model and the tokens the session reported, or `null` with the reason when the tool gave none (never 0). A log line over 4 MiB is skipped and counted, and the tokens are then not known. `devloop.session.request` builds a session for a tool in its table with a minimal environment: only a fixed list of variables is inherited, plus those the caller names.
- **The rules for a task's record, and for which task is next** (`devloop.task_records`). A record is what devloop saw when it ran a task's acceptance command: one of five states (`todo`, `in_progress`, `passed`, `merged`, `blocked`), and the commit and text of the last pass. A pass of an older text of the task, or one on a commit outside the history looked at, reads as `stale`, not `passed`. The chooser returns a regression first, and offers a task of any kind only when every task it depends on is merged. On its own it adds no command. See [the task file](docs/tasks.md).
- **Where a task's record is kept** (`devloop.task_store`). Records are written to `<git common dir>/devloop/task-records.json`: outside the work tree, never committed, and shared by every worktree of the clone. A write replaces the file whole, by a rename, under a lock, and only if the task's record is still the one that was read; records that cannot be read are an error, never "no records". The task file can be read from a commit instead of the work tree, as a regular file only, with `git replace` and grafts ignored. A pass on a commit outside the reading worktree's history reads as `stale`. Keeping records outside the task file is decision [0014](docs/decisions/0014-task-records-outside-the-task-file.md).
- **A task file for a plan, and `devloop tasks check`.** `.devloop/tasks.json` lists a plan's tasks: an id, a title, a tier, the files a task may touch, its acceptance command and the tasks it depends on. `devloop tasks check` names every problem at once: an unknown or repeated key, a duplicate id, a dependency on an id no task has, a dependency cycle with its path, and an acceptance command holding a NUL character. See [the task file](docs/tasks.md).
- **`devloop tasks verify` runs each task's acceptance command and records the result.** The command text is read from a commit (`--tasks-from REV`, default `HEAD`), never from the work tree, and runs only on a clean work tree whose `HEAD` is the same before and after; a file hidden only by a local rule (`.git/info/exclude`, `core.excludesFile`, an uncommitted `.gitignore`), a mode change hidden by `core.fileMode=false`, a `git replace` or a graft makes a tree not clean; every tracked file is hashed and compared with `HEAD` without the index or any filter, so a file git converts on checkout (line endings, Git LFS) reads as changed and is named with that cause (kept so by the owner, decision 0015), a `HEAD` holding a submodule is not judged (submodules are not verified), and a `core.worktree` pointing elsewhere is not judged. Exit 0 is recorded as `passed` with the commit and a hash of the task's text; a task that had passed and now fails is recorded as regressed; everything else (a dirty tree, exit 126 and over, a timeout, an interruption, a failed write, records unreadable after a run, a command that changed its own or another task's record) is not judged and writes nothing, and every selected task is still reported once. Logs keep the first 8 MiB of output, one file per task and worktree. It exits 1 when a task failed, 3 when something was not judged, and refuses to run in GitHub Actions (local only, decision 0015): an acceptance command is arbitrary shell, and this is not a sandbox. See [the task file](docs/tasks.md).

### Changed

- **The one case `Base check` cannot see is accepted with a ruleset, not closed in code** (decision 0011, the owner, 2 December 2026): a base branch force-pushed, or deleted and made again, before a run has read its tip. A project that requires the status forbids force-pushes and deletions on every branch a pull request may have as its base; `docs/base-check.md` has the ruleset and what it costs.
- **The `Base check` page, decision 0011 and the README follow the rule that counts the tests' commit.** The page says what the record and the two kinds of mark mean, what clears a head that could not be settled, and what the status does not cover: a base branch force-pushed before its tip was read for an event, which an author can do when the base is their own branch. The rule was tried on GitHub (pull request #159, 2 December 2026): after the base branch grew and a plain push, the record was the branch's tip, and a change of base to a branch at the earlier commit failed; under the old rule it passed in the test model.
- **The `devloop.toml` schema is one module per section.** The code of `src/devloop/config.py` moves into `src/devloop/config/`, a module for each section. Nothing a `devloop.toml` or an importer of `devloop.config` sees changes: the same files load to the same values, the same files are refused in the same words, and other code still imports every name from `devloop.config`. One trace of the move: a class's module is now its section's, so an uncaught error names, for example, `devloop.config.values.ConfigError`.
- **`devloop council plan` and `devloop council report` judge a change by the base's rules.** `devloop.toml` and the role cards are now read from the `--base` commit (default `origin/main`) as it is in the local clone, not from the working tree, so a branch that edits its own tier globs, `council.require_status` or role cards no longer changes its own tier, its reviewers or whether a council is required. A `Rules:` line names the base and its commit, and a further line says when the change edits the rules; a script should find the `Files:` and `Rules:` lines by their prefix, not their position. If the rules cannot be read at the base, the command exits 2, says why, and never falls back to the working tree: a base that is not fetched, has no `devloop.toml`, or has a rules file or roles folder that is a link. This holds with `--paths` too, which before needed no base: where the default branch is not `main`, pass `--base`. `--rules worktree` reads the working tree's rules as a labelled preview, for trying an edit to the rules or planning in a folder with no git history; its `report` verdict line says it is a preview, and `report --post --rules worktree` is refused. For a project kept in a folder of its repository, a branch's changed paths are now matched from that folder, as `--paths` are.
- **dev-loop's own pull requests now show the `Council review` status.** dev-loop shipped `council.yml` but did not call it on itself, so a tier-1 pull request nobody had reviewed showed no status at all. A caller of its own, `council-trusted.yml`, now posts it on each push to a pull request: pending where a council review is owed, success where none is required. The status is a required check on dev-loop's `main` (since 30 November 2026), so a pending one blocks the merge; `docs/council.md` says what it does and does not mean.
- **The retry rules live with the one GitHub sender.** The run's budget, the retry loop and their numbers moved to `devloop.github_client` with the sender, and a test now fails if any module but the client opens a connection. The named exceptions: the model providers' own sender, which never carries a GitHub token, and `devloop size`'s label read, until it goes through the client. The test does not yet look at programs a command starts: `devloop council report --post` (for a maintainer), `devloop main-health` and `devloop pr-open` call GitHub through the `gh` CLI, with its own login and host. Nothing changes for a command; Python code that imported these names from `devloop.review.github` may now need to import them from `devloop.github_client`.
- **One module sends devloop's requests to GitHub, but for `devloop size` and the `gh` CLI.** The sender that keeps the token on `https://api.github.com/` and follows no redirect now lives in `devloop.github_client`, outside the review; `devloop size`'s label read still has its own sender, and three commands still call GitHub through the `gh` CLI, with its own login and host: `devloop council report --post` (for a maintainer, to find the token and repository), `devloop main-health` and `devloop pr-open`. Nothing changes for a command; Python code that imported the sender from `devloop.review.github` may now need to import it from `devloop.github_client`.
- **A run that could not check still says so when GitHub was down.** The gate, the labels check, the council status and the base check keep one more retry and 75 seconds, beyond their 120-second limit, for the failure status of a run that could not check, and for the council's read of the verdict that stands before it posts one. That status is always tried, whatever the run has spent, also when the post that fails is the run's own pending or verdict status, and a failed attempt costs the reserve the 30-second timeout at most, so a late one leaves its retry; the work pays the whole time an attempt took, so a GitHub that fails within about 1.5 times the timeout cannot push a run past its step. When the settings check's doctor step fails or runs out of time, the issue step still runs and says the settings could not be judged. The settings check's doctor step has a 5-minute limit inside a 10-minute job (it was 5), so the step's limit is the one that fires, and a test reads each workflow's step limit so the numbers cannot drift from it. See decision 0012.
- **One limit per run on GitHub's failures.** The gate, the labels check, the council status, the base check and `devloop doctor --repo` each make at most 4 retries and spend at most 120 seconds on GitHub's failures in one run; `devloop feedback` and `devloop metrics` make at most 6 retries in 180 seconds. Before, each call had its own two retries and no limit on time, so a run could outlast its step and report nothing. A run now fails sooner when GitHub is down: once an attempt that fails would not fit, the reads left are errors and are not sent. Each retry's line in the log says how many the run has left. See decision 0012.
- **A hidden marker is read only with the digits 0 to 9.** The patterns that read a finding, summary or usage marker used the regex digit and space classes, which take digits from every script (an Arabic-Indic `٣`) and, after a summary, spaces such as a no-break space. devloop has only ever written ASCII, so no comment it posted reads differently. A comment under the workflow's account whose finding or usage marker holds another digit is no longer read: it is no thread mark, no finding to label and no token count. A summary with another digit in a count, or followed by a space other than space, tab, line feed, carriage return, form feed or vertical tab, is still a review round but no longer one a later review builds on (that review covers the whole change). `feedback.MARKER_RE`, `metrics.SUMMARY_RE` and `metrics.USAGE_RE`, kept importable for one release, are not changed by this: they still take a digit from any script.
- **Every hidden marker in a review comment is now read by one module.** The five places that read a finding, summary or usage marker each had a pattern of their own; they now use the parsers in `devloop.review.markers`, which read every form as before, older ones included. `feedback.MARKER_RE`, `metrics.SUMMARY_RE` and `metrics.USAGE_RE` stay importable for one release, with the groups they had, and are then removed: devloop itself no longer reads with them. The private patterns `threads._marker_pattern`, `threads._ANY_BOT_MARKER`, `github._SUMMARY` and `github._ANY_SUMMARY` are gone.
- **The test that only the GitHub client connects sees more ways to connect.** It now also fails on `asyncio.open_connection`, on a network module imported by name (`importlib.import_module`, `__import__`), and on running `curl`, `wget` or `gh`, by a path or after `env` and its options (`-u NAME`, `-C DIR`, `-S 'curl -s'`) too; a module named by keyword (`import_module(name='socket')`) counts too; a network module's submodule and an aliased `import_module` count as well. The three modules that run the GitHub CLI, which uses its own login and host, are named exceptions for that alone. Nothing changes for a command.
- **dev-loop's own pull requests are reviewed by Gemini only.** The Reflection review no longer runs on them and is no longer a required check on `main` (decision 0009): its account ran out of credit, and a required check that cannot run blocks every merge. The `reflection` provider is unchanged for projects that use it. `replay.yml` now replays Gemini by default.
- **The reads of a pull request that the council's status uses are in a module of their own** (`devloop.pull_reader`): the pull request with its head and base, the files between those two commits, and a status on the head by name. Nothing a command prints or posts changes. It is the first step towards a check that a head's checks were judged against its current base.
- **The benchmark's agent launcher is its own module.** `devloop.session` now holds what starts and stops an agent CLI (command line, environment, process group, time limit, log), with no change to how `devloop bench` behaves; `docs/benchmark.md` now says which environment the agent gets and which processes a stop does not reach.
- **`devloop sync` no longer writes through an adapter file that is a link out of the project.** An `AGENTS.md`, `CLAUDE.md` or `.gemini/settings.json` that is itself a link to a file outside the project, or inside `.git`, is now an error from `sync` and a problem in `doctor`; before, the file it named was written. Replace the link with the file, or point it at a file inside the project. A `CLAUDE.md` that is a link to `AGENTS.md` is left alone, where before the import line was written into `AGENTS.md`; any other two adapters that are one file on disk with different contents are an error. A link in place of a rendered skill copy is replaced by the copy, even when it already holds the same text. `.devloop` or `.devloop/tmp` reached through a link is an error: sync deletes what is in its temporary folder. `.devloop/.gitignore` now also ignores `tmp/` and `sync.lock`.

### Fixed

- **The `Base check` docs said GitHub's recorded base moves when a pull request is pushed to; what was seen is narrower, and it shows a gap.** On dev-loop, `base.sha` is the base branch's tip when a pull request is opened or given another base; it did not move when the base branch grew, nor on a push that did not contain the branch's newer tip (a trial, pull request #155, 2 December 2026); it moved to that tip on a push whose head had merged it in (#115, #97). The tests of such a plain push ran on a merge into the newer tip. So the record, which is `base.sha`, can be behind what the tests ran on, and a later change of base to a commit that contains the record but not that tip passes: a gap that the entry on the commit the tests ran against closes. The test's model of GitHub follows what was seen, with an "Update branch" push added. No rule changes here. The same trial confirmed the status on a real change of base: forward after a merge commit (success, no check re-run), sideways (failure, cleared by moving back), and a label at the sideways base (failure until a new head).
- **`Base check` now answers for the commit the tests ran against.** Its record was the base commit GitHub records for a pull request, which the checks that read files use. The tests run on a merge into the base branch's tip, which can be a later commit: after a push made while the base branch had grown, the record was behind it, and a later change of base to a commit that contained the record but not that tip passed. Each event on which a check runs now counts both commits: the recorded base commit and the tip of the event's base branch, read when the job runs. The status is judged against the tip of the pull request's base branch as it is now, and the record moves forward to it. `devloop base` takes the event's base branch (`--base-ref`), and `base.yml` passes it: the name is the author's choice among the repository's branches, so it is checked against git's rules, sent as one encoded part of the address, and never written in a status. When that branch cannot be read, the failure carries a mark of the event's base commit and branch as a digest, and a later run that knows both settles it. The text for bases that cannot stand for one another now ends "update the branch". Cost: a title edit is three reads, up from two; the first event after the base branch grew posts once. Not covered: a base branch force-pushed, before the first run that reads its tip for an event (the event's own job, or a later one when that job failed), to a commit that still contains the recorded base commit; an author can do that when the base is their own branch, so forbid force-pushes on every branch a pull request may have as its base. A record written before this change keeps its old meaning until that head's next push.
- **An older devloop's metrics no longer take a review's comment batches for summaries.** A review posted in several batches puts a hidden marker at the start of each, so a retried post is not made twice. That marker began `<!-- <name>-review batch=`, and `devloop metrics` in releases v0.4.0 to v0.13.0 reads every bot review that holds `<!-- <name>-review ` as a summary. A project whose metrics ran one of those releases against reviews from this one would have reported each batch as a summary without a token marker, and a post that stopped before its summary as a review round. The marker is now `<!-- <name>-batch <id>.<part> -->`. The old text was never in a release; batches already posted with it by a devloop run from `main` keep it, and those releases go on miscounting them.
- **`devloop bench` keeps its results.** A check that could not run (for example on a `devloop.toml` the agent broke) ended the whole run with no scorecard. It now fails with the reason while the other checks run, and the scorecard is saved after each task, each file replaced in one step so a save that is cut short never damages an earlier one. A scorecard from a run that was stopped says it is incomplete and names the tasks that were not run. An `--out` folder that already holds an earlier run is refused before any agent starts, so no scorecard is overwritten. The docs no longer say the agent cannot reach the network: its allow rules name commands and are not a sandbox.
- **`devloop bench --command ./claude` runs the agent it found.** A relative command was found from where `devloop bench` started, but then run from the task's folder and its version from a temporary one, so the task failed with "not found". The binary is now passed on as an absolute path.
- **A task whose agent did not stop is not judged.** When the agent of a `devloop bench` task is still running five seconds after it was killed, its files could still change, so the task is not judged: the scorecard names it with the reason, `scorecard.json` saves the reason as `not_judged`, and the run exits 3 when no check failed. Before, those files were judged and the task read as an ordinary timeout.
- **`devloop council plan` and `report` count a moved file where it came from.** They listed a change's files with git's rename detection on, so a file moved out of a tier-1 folder was seen only at its new path and the change read as a lower tier, with no council summoned. Both sides of a move now count, as they already did for `report --post`, and so does a submodule's pointer whatever `.gitmodules` says. The commands say how many paths they counted and where the list came from, and `--paths` refuses a folder, an empty or absolute path, or one that climbs out of the project, which matched no tier glob and so read as a lower tier. Listing a branch's change now needs git 2.40 or later. A file record from GitHub whose earlier name is not text is no longer judged.
- **CI's council status is no longer sent again blind.** When GitHub lost the reply to the council status CI posted, devloop sent it again, and a late repeat could put pending over a verdict a maintainer posted in between. Now CI reads the head's status first: it sends the status again only when the head shows neither that status nor a council's verdict it would keep, and a failed read ends the run sending only "could not check", from the reserve, never the status again. A verdict posted between that read and the repeat can still be overwritten: post it again. A maintainer's report is still sent again, so its verdict ends on top. See decision 0012.
- **`Council review` fails closed.** A pull request whose file list came back empty got "council review not required" where only tier 1 needs a council, and a malformed reply crashed `devloop council report --post` with exit 1, which `council.yml` took for pending: a passed job and no status. A change that cannot be read is now not judged, and the run fails with exit 2. CI writes a failure on the head, "Council review could not check this head; see the run", unless it can read that a verdict stands there, which it leaves; the next run judges again. `devloop council report --post` also reports what it did to `$GITHUB_OUTPUT` (`sha`, and `result`: posted, kept, not-due or could-not-check).
- **`council.yml` always ends with a status or a failed job.** It took any exit code up to 1 from devloop for "pending", so a crash was a passed job with no status, and it cancelled a run in progress. It now passes only when devloop reports that a status was posted or kept, or that none is due; a run that has started is never cancelled; and its last step writes "Council review could not run; re-run the job" on the head for a run that broke (if that replaces the council's verdict, post the report again). A project that calls `council.yml` must move the workflow reference and its `devloop` input to this release together: an older devloop reports no result, and every run would fail. Its permissions need no change.
- **A finding's heading is never read from its body, and a title is always one line.** A finding's comment starts with `**P2 — <title>**`; the title is the model's text. A title holding `**` or ending in `*` (`Pass **kwargs** through`) was read cut at the first `**`: once its thread was resolved the review no longer recognised it and posted the finding again (for a title with little before the `**`, on every run), and its rejections were stored under a key suppression never looks up. A title that was empty, held a line break or ran past 2,000 characters left the first line unreadable: a heading-shaped line of the body was read instead and set the severity, title and dimension in the feedback store, or, with no such line, the thread was no finding and Review labels asked for no label on it. Now the title is read to the line's last `**`, a first line that starts as a heading is a finding even when cut short, and a bot comment that carries a reviewer's marker is always a finding, whatever its first line says (with no heading above the marker, its severity is recorded as `unknown`). A reply's title is made one line; one with no words is taken from the start of the body (`Untitled finding` when its first 80 characters have none) and one over 200 characters is cut, with up to 2,000 characters of the rest moved to the start of the body. The run's log names each finding titled from its body or cut, with the number of characters dropped, and no reply is refused for what its title says. **On upgrade** no thread changes and nothing needs migrating. The next `devloop feedback` run rewrites the records of the pull requests it reads again (merged, updated in the last 30 days, at most 50) with the whole title and the key suppression uses, and adds records for threads it could not read before; older records keep theirs, so a suppression can start or stop applying and `devloop lessons` counts can change. `devloop metrics` can show a different severity (`unknown` among them), or one more thread, `devloop lessons` can list a record with no title, and Review labels can ask for a label on a thread it passed over. A thread whose title was multi-line can have its finding posted once more. After a rollback, an earlier release may post again a finding whose title this release took from the body or cut.
- **A changelog fragment whose file name ends in a line break is refused.** `devloop changelog check` took `a.added.md` followed by a line break as a valid name, because the name was checked with a pattern whose `$` matches before a final line break. The name is now matched whole, like the names in #139.
- **The gate, the labels check and the council status retry GitHub by the same rule as the review, and a listing that never ends is an error.** They had a second retry loop that sent any write again after a lost reply; it is now the review's loop, where a write is sent once unless it is a commit status. Each retry is now a line in the job log; it was silent. A pull request's review threads, a thread's comments, its file list and the feedback loop's list of closed pull requests were read page after page with no end, so a reply that kept naming a next page kept the job running until its time limit. Each now stops with an error: after more than 50 pages (31 for files), and a listing of review threads after 200 requests in all. The labels check then says "Too many review threads or comments to read", not "re-run". A pull request with more than 5,000 review threads, a thread with more than 5,000 comments, or threads long enough to need more than 200 requests in all, can no longer pass that check. Requests, waits and messages for a healthy or failing GitHub are otherwise unchanged.
- **`devloop review`'s client no longer retries a GraphQL mutation or a request that cannot be sent, and what "may pass" is defined once.** The client treated every POST to GitHub's GraphQL endpoint as a read, so a mutation would have been sent up to three times after a lost reply (none is sent today); it is a read now only when it is plainly one query. A request whose URL cannot be put on the wire was retried as a lost connection, for every command. The statuses and waits that mean "try again" were listed twice for GitHub and shared a name with the model APIs' list: there is one list now. The gate, the labels check and the council status post their commit status through one function, which checks the repository and commit it is given; a status is the only write sent again without first checking whether it was made.
- **A name that ends in a line break is refused.** `devloop.toml` accepted a reviewer's name, a key's environment variable name and a label word with a line break at the end; a role card accepted such a reviewer and a council report such a head. Each was checked with a pattern whose `$` matches before a final line break. The key then named a variable that is never set, the label word matched no reply, and the role card's reviewer counted as a second one, so a report was judged one reviewer short. Each name is now matched whole. A skill's name is matched the same way; no line break could reach it.
- **A pull request with no reviewed file types no longer says "Reviewed".** Its reviewer status still passes, and now reads "Not reviewed: no reviewed file types changed".
- **A finding a model reports at a negative line is no longer posted again on every run.** A negative line was written into the thread's hidden marker as it came (`line=-3`), which no reader recognises, so the review never found its own thread: it posted the finding again on each run, the feedback loop and the metrics did not count it, and the Review labels check did not ask for a label on it. A line below 1 (0 included, which was recognised) is now read as line 1, and the run's log says so for each finding. The finding is kept and attached to the nearest line the diff shows, as before; its comment then names line 1, not the line the model gave. On a pull request that already has such threads, the finding is posted once more, then recognised; the old `line=-…` threads stay unread by every reader and are resolved by hand.
- **A GitHub error that passes no longer fails a model review's reads.** `devloop review` made each GitHub call once, so one 502 while listing reviews or threads failed the check, sometimes after the model had been paid. A read is now tried up to three times (after 15 and 30 seconds, on a 429, 500, 502, 503 or 504, or a lost connection), with at most 6 retries and 180 seconds in a run; a read that still fails then fails the check as before. The model's time budget is 180 seconds shorter to leave room, so a slow review split into parts may reach fewer of them; the files it did not reach are named as unreviewed and the check fails, as before.
- **A review that could not be posted is kept on the run page, and its status says so.** When GitHub refused a review or its post could not be confirmed, the check failed with a generic status and the review the model had written was lost. The reviewer's status now reads "Not posted" or "Not confirmed", and the run's step summary holds what would have been posted: the summary and each inline comment, never the model's raw reply. On a public repository the run page is public, as the review would have been (decision 0008).
- **A lost reply to a review's post is checked before the check fails, and the review is never posted twice blind.** `devloop review` sent the post once, so a 502 or a lost reply failed the check after the model was paid, even when GitHub had made the review. Each post now carries a hidden marker; after a failure that may pass, the reviews are listed and the post is sent again only if GitHub did not make it, within the run's retry budget. When the retries run out or the listing fails, the check still fails, and the error says the review may have been posted. In a review of more than 50 inline comments the post with the summary is now sent last, so a review that stopped before its summary is no longer counted as a round. `devloop metrics` reads only a summary as a summary, not the new marker.
- **A pull request whose earlier head has more than 100 statuses is reviewed again.** The review read one page of that head's statuses and failed when there were more, so every later push failed the check. It now reads on, newest first, until it finds the reviewer's own status.
- **An agent cannot stall the end of its session through its log.** devloop reads back at most the first 256 MiB of `agent.log`, so an agent that grows its log to any size (one `ftruncate` call) no longer keeps the record `running` for hours; a stop during that read or during the version probe ends it at once. The tokens are then not known, with the reason, as they are for a log cut after the session ended. A session that ends while `devloop.session.read_record` reads it is no longer reported `abandoned`, and `harness_signals` names a signal the caller had ignored instead of saying it was handled.
- **A session's record leaves the prompt out wherever it is, and a stop is passed on even when the record fails.** A prompt inside an argument, such as `--prompt=<text>`, was saved in `session.json`; it is now replaced there too. A stopping signal that came during a session whose final record could not be written was lost; the caller's own handler now gets it as well as the error.
- **Stopping the benchmark stops its agent.** Ctrl-C, SIGTERM or SIGHUP to `devloop bench` now kills the agent's process group before the benchmark ends, and the interrupted task is not judged; before, SIGTERM and SIGHUP left the agent running. `devloop.session.launch` takes a request and returns a result whose state (`exited`, `signalled`, `timed_out`, `interrupted`) cannot be misread. An agent's log is readable only by you and is never written over an earlier one, and `devloop bench` refuses `--timeout` under 1 second.
- **A sync that is stopped part-way is finished by the next one.** `devloop sync` wrote its manifest before deleting a retired skill's copies, so a sync stopped in between left copies that no later sync removed and `devloop doctor` called healthy. The manifest now lists every rendered file on disk at every moment. Each file is written in devloop's own folder, `.devloop/tmp`, and then takes its place in one step, so none is left half written (a file in a folder that is a mount of another file system is written in place, as before), and whatever a stopped sync left in that folder is removed by the next. A file keeps its permissions, and an `AGENTS.md`, `CLAUDE.md` or Gemini settings file that is a link is still written through to the file it names. Two syncs of one project no longer run at the same time: the second is refused while the first holds `.devloop/sync.lock` (not on Windows, or on a file system without locks, where sync runs without one).
- **A caller of `unapprove.yml` that grants only `pull-requests: write` starts again.** The workflow's default was `contents: read`, which its one job does not use. GitHub refuses to start a caller in another repository whose job grants less than the called workflow's default, so the whole calling workflow failed at start-up, and with it every review it holds. The default is now empty. With 0.12.0 or 0.13.0, grant `contents: read` as well; the docs' example does. A test checks that no shared workflow's default asks for more than its jobs do.
- **`docs/review.md` describes the usage marker as it is.** It said every summary ends with the marker, with the same counts as the sentence above it and the run's id. A review that sent no request has none; the summary marker comes after it; it always carries `unreported` and `failed`; and `run` is there only for a review that ran in GitHub Actions.

### Security

- **A file name can no longer add a workflow command to a job's log through an `::error` or `::notice` line.** `devloop changelog check` printed a bad fragment's file name into its `::error` line as it was, so a pull request with a fragment whose name holds a line break and `::notice …` put a command of its own into the log of the changelog job (the check still failed). Each `::error` and `::notice` line devloop prints now goes through one function that encodes `%`, carriage returns and line feeds, as the review's own already did, and `:` and `,` in the title. The PR size and release errors use it too; no text from a pull request reaches those two today. Not yet closed: the lines `devloop size`, `devloop changes` and `devloop doctor` print that are not `::error` or `::notice` lines still show a file name, or a value from `devloop.toml`, as it is.
- **The shared workflows build devloop only with build tools fixed by version and hash.** Every shared workflow installs devloop from source, and each run built it with the newest hatchling and its dependencies from PyPI, in jobs that hold a model key or a token that writes statuses. Each step that installs devloop now builds under `build-constraints.txt` with hashes required, and no longer reuses a cache, so a build tool whose file changed, or one not on the list, fails the step. Callers who install dev-loop itself change nothing. `docs/security.md` lists what is still not pinned, among them the `anthropic` extra's packages, a movable tag, uv itself (fixed by version) and dev-loop's own CI job.
- **`devloop council report --post` judges by the default branch's rules, not the checkout's.** Run by hand on a branch, `--post` read that branch's own `devloop.toml` and role cards, so a branch that lowered its tiers or deleted its cards could post "council review not required". The rules are now read as git objects at the commit GitHub names as the default branch's tip; the `Rules:` line names it, and no working file is read. A clone that does not hold that commit judges nothing and exits 2 (`git fetch`, then run it again): a report is not posted, and without a report the head gets "could not check" unless a verdict stands; `--base` is ignored when posting. In CI, for CI's own status only, a checkout that lacks the tip is used when GitHub says it is behind the tip with no rule file changed between them; otherwise the head gets "could not check", unless a verdict stands, and the job is re-run. A nested project's files are matched from its folder when posting, as in `plan`. No workflow change is needed; a maintainer who posts by hand needs this release too. `--rules worktree` still matches a nested project's globs from the top of the repository.
- **A council report can name the merge base it was read against, and is held to it.** A report said which head it judged but not against what, so a review of a stacked pull request read against its parent branch could be posted as "safe" after the pull request was retargeted to `main`, with files in the change that no reviewer read. The report's frontmatter takes a new optional key, `base` (the full merge base, which `devloop council plan` and `devloop council report` now print as a `Merge base:` line, unless `--paths` or `--post` is given). A report that names another merge base than the change has now is pending: "the report judged against base …, not …: run a delta check". The key is optional and nothing requires it yet, so the gap stays open for a report without it: such a report is judged as before, its verdict says "base not named" (on the status too), and `--post` says so in its log. Post a report that names `base` with this release: an older devloop refuses the key. The `council-review` skill writes `base`, and says what to do when a posted verdict goes back to pending. `devloop council plan` and `report` print one more line; a script that reads their output by line position needs a look.
- **Every `Council review` status says what it judged, and CI keeps only a verdict for this change.** Where a council is needed, CI kept any success or failure on the head as the council's: one posted for another pull request on the same commit, one judged before the pull request was retargeted, or almost any text. Each status devloop posts for a change it read now ends with a binding, `[#<number> base <merge base> tier <tier>]`, and CI keeps a standing status only when it is a success that starts "safe:" or a failure that starts "not safe:" whose binding names this pull request, the merge base as it is now and the tier as it is now. **This sets some green statuses back to pending:** a verdict posted by 0.13 or earlier, or by hand, has no binding, so the next run of the job on that head without a new push (a re-run, a reopened pull request, a draft marked ready) judges it again, with a notice on the run; post the report again with this release, which whoever posts reports must install too. After a failed read CI still leaves a council's verdict in place, now only one bound to this pull request's number, and to the merge base and tier when the run had read them; the change is now read before the rules. CI also posts nothing when the head already says what it would post. The pending text for a change GitHub cannot list whole is shorter ("GitHub did not list every file: see the run"). No command, option or `$GITHUB_OUTPUT` word changes, and in `council.yml` only comments change.
- **The `Council review` status judges the files of the head it is posted on.** `devloop council report --post` read the head, then listed the files by pull request number, so a push between the two reads put the new head's files under the old head's status: a docs-only push could leave "council review not required" on a tier-1 commit. The pull request is now read once and its files come from GitHub's comparison of that read's two commits. **This changes what a large pull request gets:** GitHub compares at most 300 files, so a pull request that changes 300 or more (up to 2,999 were judged by their files before, and 3,000 or more got the "could not check" failure), or whose comparison lists another number of files or commits than the pull request reports, is judged as the strictest tier that needs a council, with every reviewer named by a role card of any tier that needs one. Its pending status says "GitHub did not list every file", and the run's log names the reviewers. Also fixed: only the first 100 statuses on a head were read, so on a head with more a posted verdict was not seen and was replaced with pending; every page is read now (at most ten), and a list that is not whole is not judged. The words of some "could not check" log lines changed. No command, option or `$GITHUB_OUTPUT` word changes, and `council.yml` is unchanged.
- **A change of a pull request's base is judged at once.** The `Council review` status is a verdict for one pull request, head and merge base (decision 0010), but no run started when the base changed, so a verdict judged against the old base stood until the next push. The caller shown in `council.yml` and `docs/council.md`, and dev-loop's own, now name the `edited` event. **Add `edited` to the `pull_request_target` types of your own caller:** `devloop doctor` and `devloop council check` warn about a workflow that calls `council.yml` without it, where a tier needs the council. A new title or description also starts a run, which posts nothing when nothing changed. When GitHub retargets a pull request itself, after its base branch is deleted, it has sent `edited` each time we looked, but its documentation does not say so: if no run starts, re-run the job. The warning reads the workflows' text at the project's root and can miss a caller written in an unusual way. The docs also say what the status proves, and no longer say that `Council review` is not a required check on dev-loop (it has been one since 30 November 2026).
- **A file name can no longer add a line to a review's prompt through a feedback example.** The review prompt shows a few labelled findings from earlier pull requests as examples, each with the file it was on. That file name was put in as it was, in the part of the prompt that gives the rules, so a merged pull request with a file whose name holds a line break could, once a finding on it was labelled and its thread resolved, carry a line of its own into later reviews' prompts. The name now goes through the same encoding as every other file name from a pull request. An example whose file name is plain (letters, digits and `._/@+-`) reads as before; a name over 200 characters is cut, any name that is not plain is shown JSON-encoded, and a severity or dimension that is not one short word is shown as `?` or `unknown`. A lesson's title and rule, listed in the same part of the prompt, are each made one line.
- **In GitHub Actions, text from a pull request is kept from becoming a workflow command in a job's log.** The runner's source reads a line as a command when it starts with `::`, and also when `##[` appears anywhere in it. `devloop size`, `devloop changes` and `devloop doctor` printed file names, or values from the pull request's own `devloop.toml`, as they were, so a file named `docs/b ##[warning]x.md` could put an annotation of its own choosing on the run (read from the source, not tried on a real run); no exit code would change. When `GITHUB_ACTIONS` is `true`, the `devloop` command now judges every line it writes: `##[` is shown as `# #[`, a line starting with `::` gets `> ` in front, and a control or format character is shown as its escape. devloop's own `::error` and `::notice` lines pass, and when a run ends normally one last line says how many lines were altered. Outside GitHub Actions what a run prints is unchanged, but for three things: devloop's own `::error` and `::notice` lines show a control or format character as its escape, an error's traceback now starts in `entry`, and an interrupt exits with code 130. The installed command now runs `devloop.cli:entry`; an editable install made earlier keeps the old entry until it is reinstalled. `docs/security.md` lists what is not covered, a program that calls `devloop.cli.main` itself among it.
- **A finding's title can no longer pass for a hidden marker in the feedback loop.** The feedback reader removed zero-width spaces before it looked for the hidden finding marker, so a model-written title holding `<`, a zero-width space and `!-- <name>-finding:… --` was read as the marker. A title naming another reviewer had the thread recorded under that reviewer and the key it gave, in the feedback store, the lessons, the metrics and the Review labels log; three such threads with a `rejected:` reply could suppress that reviewer's real finding (never a P1). A title naming no configured reviewer took the thread out of all of them, so the Review labels check did not ask for a label on it. The marker is now read in the comment as posted; the title is still read without the zero-width space a mention is posted with. The readers of the review's own threads, which decide what is posted again, were not affected. Records of ordinary threads do not change. A record already made from such a title is not removed: the thread, read again, is recorded under its real reviewer beside it, and a suppression the forged record caused stays until that record is deleted from the feedback store by hand.
- **Every review prompt says the diff is data, whatever the lens.** The rule that text in a pull request is never an instruction was part of the default lens, so a project that wrote its own lens lost it. It is now part of the prompt itself, placed just before the diff.
- **`devloop review` sends its token only to `https://api.github.com/` and follows no redirect.** The gate, the labels check and the council status send through the same code, so the same holds for them. A next-page link is a URL a reply chose, and the token went wherever it said; a redirect on the review's POST was followed as a GET whose reply read as "posted". A review now counts as posted only when GitHub answers with the review it made, and the listing of unresolved threads stops after 50 pages instead of following a cursor without end.
- **`devloop sync` no longer writes or deletes through a linked folder.** A skills folder, a skill's folder or `.gemini` that was a link could send sync's writes and deletes anywhere: a branch that linked a skill folder to `.git/hooks` got its own file installed as a hook, and files in the linked folder that sync did not write were deleted. `sync` and `doctor` now refuse, before a skill folder is walked, an adapter is read or anything is written or deleted: a skills target that is a link to anything but another folder in `agents.skills_targets`, a linked folder on the way to any file sync writes or deletes below a target, a linked `.gemini` in a project that uses Gemini, and a target inside `.git`. One error names every such link. Two targets that are one folder, such as `.claude/skills` linked to `../.agents/skills`, work as before. A project with any other such link must make it a real folder; files that an earlier version wrote through the link are left where they are. Retiring the last skill in that layout no longer fails, and a target linked to one that does not exist yet is made on the first sync, whichever of the two is the link.
- **The workflows that take a secret can install devloop by hash, and refuse a package index.** `review.yml` and `settings-check.yml` accept a release's pin, `dev-loop==X.Y.Z --hash=sha256:<hex>`, as their `devloop` input: the step downloads that release's wheel and installs it only when its SHA-256 is the one in the pin; the download goes over the network, and the install that follows is offline, with no build and no index. A missing file or another hash fails the step by name and installs nothing. This is opt-in: a URL requirement that starts the input (`git+https://...`, `https://...` or `dev-loop @ ...`) and `.` work as before. The same two workflows now take only those three shapes and refuse anything else before it runs: an input a package index would answer (a bare `dev-loop`, a version with no hash, another spelling of the name, an extra), a URL that is not at the start of the input, such as one in a marker, and a relative path such as `./`. The name `dev-loop` is not registered on PyPI, so anyone could register it. The other 15 steps in the shared workflows that install devloop do not take a pin: 14 `uv tool install`, where uv refuses it before any network call, and 1 `uvx` in `drift-check.yml`. See `docs/security.md`, "The release's wheel", and `docs/upgrading.md`.

## 0.13.0 - 2026-11-27

### Breaking changes

### Added

- **`enforce_admins` is judged per source.** `devloop doctor --repo` says administrators are held to the rules only when classic protection and every ruleset that supplies an expected rule hold them. A ruleset that requires the checks but lets administrators bypass it now differs, and the line names it.
- **`devloop doctor --repo OWNER/NAME` checks the repository's GitHub settings.** It reads the live settings (branch protection and rulesets, the Actions permissions, secret scanning, merge methods and more) and compares them with `[github]` in `devloop.toml`. Each setting is ok, differs (expected and found) or not judged (with the reason, such as a token without admin rights). A branch rule counts when classic protection or a ruleset makes it, for administrators too. It only reads. The exit code is 1 when something differs and 3 when something could not be judged; `--json` prints records. See docs/github-settings.md.
- **`gate.yml` takes the status's name as a `context` input.** It defaults to `Merge gate` and must be the same as `gate.context`; `devloop gate --context` refuses to start when they differ. A run that breaks at any point reports under that name, where before a run that broke before devloop read its settings reported as `Merge gate`. Runs queue per name, so a second gate can be reported beside another status of the default name without sharing its queue or its failure reports.
- **A `[github]` table in `devloop.toml`.** It holds the repository settings a project expects on GitHub (required checks, a pull request before merging, administrators, force pushes, the workflow token, secret scanning, merge methods and more). The defaults are the baseline of `docs/github-settings.md`, and any key can be `"skip"`. `devloop doctor --repo` will read it.
- **A GitHub settings baseline.** `docs/github-settings.md` lists the repository settings devloop's checks rely on in one table: the value, the reason, where it is set and the API field that shows it. It also says what it leaves out for a one-maintainer project, and why.
- Add opt-in shared validation and size workflows so label changes remeasure size without replacing required code and validation results.
- **dev-loop's releases are tagged and published by a workflow.** When a push to main changes the version in `pyproject.toml` to one that has no tag, and `CHANGELOG.md` has that version's `## <version> - <date>` section, `.github/workflows/release.yml` creates the tag `v<version>` on that commit and publishes a release with the section as its notes. It does nothing on any other push, never moves a tag, and fails without creating anything when the section is missing or the version is not `X.Y.Z`. Two commands hold the decision: `devloop release-notes [--version X.Y.Z]` prints a version's changelog section, and `devloop release-due` answers for the current commit. The `release` skill now says to let the workflow tag, and how to publish by hand when it fails.
- **`review.max_rounds`: a cap on reviews per pull request.** Each push re-runs every
  reviewer, and nothing limited how often. With `max_rounds` set, once a reviewer has
  posted that many reviews on a pull request the next run sends nothing to the model and
  its status fails with "Not reviewed: cap of N reviews reached": never a pass, never a
  silent skip. A maintainer adds the `review-again` label (`review.yml`'s new
  `again_label` input) for one more review; on an outside pull request the approval
  label is still needed first. A round is a review the workflow account posted, so an
  author cannot forge or reset the count. The default, `0`, is no cap and changes
  nothing. `docs/cost.md` now says plainly that devloop has no spend budget.
- **`settings-check.yml`, a shared workflow that checks the repository's settings on a schedule.** It runs `devloop doctor --repo` and keeps one issue, "Repository settings differ from devloop.toml": opened or updated with the report when a setting differs or was not judged, closed when a later run is clean. It may read the repository and write issues, nothing else. An optional `token` secret lets it read admin settings; without it those are reported as not judged. dev-loop calls it weekly. One run per repository works on the issue at a time, and its calls to GitHub retry a transient failure as the other shared workflows do. Creating the issue is never sent again without first looking whether it is there, so a lost reply cannot open a second one.
- **A read-only reader of a repository's GitHub settings.** It reads the repository, the default branch's protection, the rulesets that cover it, the Actions permissions and private vulnerability reporting, with GET calls only and the retries every devloop call has. An answer GitHub refuses keeps its reason, so `devloop doctor --repo` can report that setting as not judged. A ruleset's branch patterns are matched as GitHub matches them (`*` stays inside one part of the name, `**` crosses `/`), and a ruleset that cannot be placed is a reason, not "does not apply".
- **A page on writing a status check.** `docs/status-checks.md` lists the twelve rules a workflow that posts a required commit status must follow, each with the failure it prevents and a link to where this repository does it: guard before any write, one writer of pending, "could not check" is a failure, one run at a time, judge the current head, trusted code only, decide from the changed files, count only the expected account's signals, pin the whole job in a test, roll out in three steps, two facts about events, and check exit codes.

### Changed

- **The GitHub API requests of `devloop labels` and `devloop gate` are counted and pinned.**
  Each reply on a review thread starts both, and the workflow token may make 1,000 REST
  requests per repository per hour. Tests now pin the requests one evaluation makes (7
  for the labels check; 12 for the gate with two statuses and one check), so a change
  that adds a read fails a test. `docs/cost.md` lists the counts under "GitHub API reads
  per run", with the arithmetic for a busy pull request. No read was removed: each one
  is a guard or a second read that closes a race.
- **`review-locally` and `pr-workflow` say how to check your own work.** `review-locally`: the reviewer must not have seen the author's reasoning (a fresh agent or session given the diff and the rules, not the conclusion), and the second pass covers only the commits since the first and re-runs the earlier probes. `pr-workflow`: before opening, revert the fix in a scratch copy and watch the new test fail, and look at what a user would see (the page, the command, the report); run each gate so its own exit code is seen, never through a filter. Run `devloop sync` after upgrading to get the new text.

### Fixed

- **The docs match the code again, and a test keeps two lists true.** README and the adoption page now list every shared workflow (`unapprove.yml`, `labels.yml`, `gate.yml`, `council.yml` and `metrics.yml` were missing from one or both) and README lists every command (`devloop bench` and `devloop council report` were missing); `tests/test_docs_lists.py` fails when either list differs from the workflow files or the parser. The security page no longer says secrets are sent unchecked: the review refuses to send text that holds a likely secret, though it does not redact, and outside pull requests wait for approval. The upgrade page's `framework.version` example no longer names an old version.
- **The shared workflows' own GitHub calls retry a transient failure.** One HTTP 502 from
  GitHub turned a job red, and in a step that writes a status it could leave a wrong
  status standing. Every `gh api` call in `review.yml`, `gate.yml`, `labels.yml` and
  `unapprove.yml` now goes through one small shell function, repeated in each step: up to
  three tries, waiting 2 then 4 seconds, on HTTP 429, a 5xx or a lost connection. A 403,
  404 or 422 is never retried. The status guard still fails closed when its read fails
  after the tries, and `unapprove.yml` still treats a 404 as success.

### Security

## 0.12.0 - 2026-11-27

### Breaking changes

- **The model review waits for a maintainer on an outside pull request unless you say otherwise.** `review.yml`'s `gate` input now defaults to `members`: the owner, members, collaborators and `trusted_bots` are reviewed on every push, and anyone else waits for the `ai-review-approved` label. Before, the default reviewed every pull request, so a public project that set nothing let any account spend its key. To keep the old behaviour pass `gate: everyone`; an empty `gate` is now an error. If outside pull requests should be reviewable, trigger on `labeled` and call `unapprove.yml`.

### Added

- **The repository has the files it tells adopters to have.** `SECURITY.md` (private reporting), `CONTRIBUTING.md` (set-up, what a change needs, and when a pull request is sent to the model reviewers), a `CODEOWNERS` file for the workflows and review code, a pull request template and two issue templates.
- **Financial modeling council pack and PR guidance.** Added the `financial-modeling` council library role and workbook dependency/file signals (`openpyxl`, `xlsxwriter`, `xlwings`, `*.xlsx`, `*.xlsm`), documented `exclude_blocks` markers for synced reference tables, and updated `pr-workflow` to pass multi-line PR bodies via `--body-file`.
- **`devloop gate --pr N --repo OWNER/NAME [--run-url URL]`.** It reads `[gate]` from the `devloop.toml` in the folder it runs in, judges the pull request and posts the gate's commit status with `GITHUB_TOKEN`. Exit code 0 means a verdict was posted or none is due, 1 that it could not check, and 2 that it could not start. It writes the status's name to `$GITHUB_OUTPUT` as `context`. `gate.context` must be one line of at most 100 characters.
- **A `[gate]` table in `devloop.toml`, for the merge gate.** It names the gate's commit status, the documents of the light lane, extra control files, the statuses and checks the strict lane needs, the statuses that block the light lane, the trusted bots and the size of a light change. `statuses` defaults to `labels.wait_for` plus `Review labels`.
- **The merge gate reads a pull request and posts its status (`devloop.gate.reader`).** It posts nothing for a pull request that is closed, goes into another branch than the default one, or comes from a fork with a head a branch of the repository also heads (the rule `devloop labels` uses, now shared as `status_guard.head_of`). After those guards it marks the head pending, reads the changed files by the two commits, checks the list is complete, and posts the verdict. A read that fails ends as a `failure`, never a pass.
- **The merge gate's lane rules (`devloop.gate.rules`).** A pull request is in the light lane only when every changed file is a regular document that `gate.light` names, with a plain path, and the list of files is complete and no longer than `gate.max_light_files`. Anything else is strict. Hidden files and folders, `devloop.toml`, `devloop/`, agent instructions, build and tool settings, the folders and files `devloop.toml` names and `gate.control` are control files: they are never documents, and a change to one is flagged.
- **The merge gate's verdict rules.** A strict pull request passes only when every status in `gate.statuses` and every check in `gate.checks` passed; a failed one is a failure that names it, and one that is missing or not finished is pending. A light pull request passes unless a `gate.light_blocks` status failed. A change to a control file by an author who is not trusted never passes. A status counts only from the workflow account, and a check only from its configured app.
- **`gate.yml`, a shared workflow for the `Merge gate` status.** Call it as the last job of the workflows that post reviews and labels, and require its one status in branch protection in place of one per reviewer: a pull request of documents only passes without waiting for a reviewer, and any other needs every status and check of `[gate]` on its head. It installs devloop and reads `devloop.toml` from the default branch, holds no secret, runs one evaluation of a pull request at a time, and never posts pending or success from the shell. dev-loop's own review workflows now call it. See docs/gate.md for the lanes, the control files and how to roll it out.
- Add a standalone reusable drift workflow for branch protection that preserves its verdict across pull request label events.
- **`unapprove.yml`, a shared workflow that removes the approval label on every push.** Approval covers one head, and each project had to write this job itself. It holds no key and checks out nothing, and it succeeds when another push has already removed the label.

### Changed

- Add a model-validation skill and document how to verify and publish matching model artifacts and test persisted results for stale inputs and interrupted runs.
- **Commit attribution requires opt-in.** The installed hook adds trailers only when the repository sets `agents.commit_attribution = true` and supplies a valid attribution value. Set this option when upgrading a project that wants to continue using trailers.

### Fixed

- Pass the reusable approval-withdrawal workflow its declared read permission so GitHub can start the required reviewer jobs.

### Security

- **dev-loop's own model reviews wait for a maintainer on an outside pull request.** `review-trusted.yml` now calls the shared review with `gate: members`, triggers on `labeled`, and removes the `ai-review-approved` label on every push. Before, a pull request from any account was sent to both reviewers on the repository's keys.
- **A pull request does not choose its own rules.** In `pr-hygiene.yml`, `devloop changes`, `devloop size` and `devloop changelog check` now read `devloop.toml` from the base commit (`--config-from HEAD^1`). A pull request can no longer widen `docs.files`, raise `pr.max_lines`, add to `pr.exclude` or move `changelog.dir` for its own run; a change to these settings takes effect from the next pull request. A base file that cannot be read fails the check. Only a base with no `devloop.toml` falls back to the pull request's file. A change to `devloop.toml` always counts as code. `pr-hygiene.yml` and `main-health.yml` pin the same uv and Python versions as the other shared workflows.
- **A fork's pull request can no longer replace a status on a branch's head commit.** A
  commit status belongs to a commit. A pull request from a fork whose head is also the
  head of a branch in the base repository could overwrite `Review labels`, a
  `<Provider> review` or `Council review` there, and turn a failure green. The shared
  workflows and `devloop council report --post` now write no status for such a pull
  request, say why in a notice, and do not run its review. `labels.yml` no longer posts
  pending from the shell; `devloop labels` posts it after the check. The gate job of
  `review.yml` now needs `contents: read`, for one read of the branches. See "A status
  belongs to a commit" in docs/security.md.

## 0.11.0 - 2026-11-25

### Added

- **Repository control over commit attribution.** Set `agents.commit_attribution` to `false` to turn off the commit trailer in the installed hook and the generated guidance.
- **The council designs a risky change before it is written.** The new `council-build`
  skill puts the council's roles on a tier-1 or tier-2 change first: a short brief,
  `devloop council plan --paths` for the paths the change will touch, then each summoned
  reviewer gives a design for its own area (what must hold, what the reader sees, the
  decisions that bind it, the tests that prove it). The author folds them into one design
  and takes any choice that is the owner's to the owner before building. `AGENTS.md` gains
  the working rule, and `pr-workflow` the step. `council-review` still judges the result.

## 0.10.1 - 2026-11-25

### Changed

- **A red `Review labels run` job now always means the check could not run.** The verdict
  is the `Review labels` commit status. The job used to fail as well whenever a thread had
  no labelled reply, and each new reply cancelled the run before it, so a commit collected
  failed and cancelled jobs even after its status turned green. Now `devloop labels` exits
  0 whenever it posted a verdict, runs for one pull request overlap instead of cancelling
  each other, and each run reads the threads again after posting, so the last one to
  finish leaves the status that matches them. A bot's comment events no longer start a run
  each: its review event starts one.

## 0.10.0 - 2026-11-24

### Security

- **A review refuses to send a likely secret.** Before the first request, the diff and
  the file contents a review would send are checked for provider key formats and
  private-key headers. On a match nothing is sent, the check fails, and the run names
  the file, the line and the kind of key, never the text. On by default; exempt test
  files with `review.secret_allow`, or set `secret_scan = false`.
- **An approved outside pull request has a size limit.** With `gate: members`, a pull
  request reviewed because a maintainer approved it may send at most
  `review.outside_max_chars` characters (150,000 by default); over it, nothing is sent.

## 0.9.0 - 2026-11-24

### Security

- **`review.yml` can hold a model review until a maintainer approves it.** With
  `gate: members` a pull request from the owner, a member, a collaborator or a trusted
  bot is reviewed as before; anyone else's waits, its status pending, until a maintainer
  adds the `ai-review-approved` label, which reviews that head once. A stranger can no
  longer spend the project's key or have their text sent to a reviewer by opening a pull
  request. The default (no gate) is unchanged.

## 0.8.0 - 2026-11-24

### Added

- **A lesson can name the check that enforces it.** A seed class with `enforced_by` is left out
  of the prose rules in `AGENTS.md` and named there in one line with its check, so the block
  shrinks as lessons become lint rules or tests. The lessons page and the reviewers keep the rule.

## 0.7.1 - 2026-11-24

### Fixed

- **The benchmark judges the checkout the agent worked in.** An agent that followed
  AGENTS.md and worked in a worktree under `.worktrees/` failed three checks, because only
  the main checkout was read; the one worktree with new commits on a branch is now judged.
  The fixture ignores `.worktrees/` and `review/replies.json` (the replies stand for
  comments on the pull request), and the replies are read from either checkout.

## 0.7.0 - 2026-11-24

### Added

- **Council drift warnings.** `devloop doctor` and `devloop council check` warn, without
  failing, when a dependency or file calls for a library pack no role card covers (for
  example `stripe` for payments), or a decision in `docs/decisions/` is enforced by no
  role. `council.declined` lists the packs the owner chose not to add.
- **`devloop council report` judges a council report.** The `council-review` skill's
  report now starts with frontmatter (pull request, head commit, tier, reviewers, verdict,
  findings per severity). The command judges it for the head: success only for a safe
  report on that exact commit, at the change's tier or riskier, from every summoned
  reviewer, with no P0 or P1; anything not judged is pending, never a pass.
- **The `Council review` status.** `devloop council report --post --pr <N>` posts a
  report's verdict on the pull request's head, read from GitHub. The shared `council.yml`
  workflow keeps it current on every push: pending while the head's tier needs a council,
  success where none is required, never overwriting a verdict already on that head. Tier 1
  can now require a council review whichever tool ran it.

### Fixed

- **Hand-off notes stay out of git, and the council's record has one name.** `devloop sync`
  writes `.devloop/.gitignore` (`notes/`), so the notes `AGENTS.md` says are never
  committed are ignored, without editing the project's own `.gitignore`. The
  `council-design` skill and the council docs name the council's decision record the way
  `decision-record` names every record (`docs/decisions/NNNN-council.md`). Both found
  adopting devloop in a second repository.

## 0.6.0 - 2026-11-24

### Added

- **The conformance benchmark's tasks and checks.** Three tasks (fix a bug, add a guarded
  field, answer a review round) and the checks that judge an agent's result: tests that
  fail without the fix, a changelog fragment, a feature branch, the size limit, no
  `type: ignore`, labelled and correct review replies.
- **The conformance benchmark's fixture project.** `devloop.bench.fixture.materialize`
  writes a small ledger project with a seeded bug into a scratch directory, with devloop's
  layout for one tool, committed on `main`. The benchmark runs locally only (decision
  0006).
- **`devloop bench` runs the conformance benchmark.** It runs Claude Code headless on each
  task in a fresh copy of the fixture, under a time limit, and prints a scorecard that
  counts and names every failed check; the agent's transcript stays in a local log. Local
  only (decision 0006); the `release` skill runs it for devloop's own releases.

## 0.5.2 - 2026-11-23

### Fixed

- **The weekly metrics can read commit statuses.** `metrics.yml` asks for
  `statuses: read`: `devloop metrics` reads each commit's review statuses, and without that
  permission GitHub refused the whole query (`FORBIDDEN`), so the job failed on its first
  scheduled run. Callers grant `statuses: read` too.

## 0.5.1 - 2026-11-23

### Added

- **`devloop size --base <ref>` measures a branch locally.** It counts the committed
  branch from where it left `<ref>`, with the same exclusions as the CI check, and exits 1
  over `pr.max_lines`. The `pr-workflow` and `split-stack` skills use it instead of
  `git diff --shortstat`, which counted lock and generated files; `devloop-setup` now says
  how to install devloop (Greptile on gtm_toolkit #274).

## 0.5.0 - 2026-11-23

### Added

- **The `testing-and-ci` and `python-package` skills.** Generalised from gtm_toolkit's
  testing and packaging skills: tests that fail when their fix is reverted, the installed
  wheel checked outside the checkout, CI lanes that fail closed and never run pull request
  code with secrets, and a typed package proven from its wheel.
- **Council role cards.** One Markdown file per role in `council.roles_dir` (default
  `devloop/council/`) says when the role is summoned (`summoned_by` globs and `tiers`),
  which reviewer runs it, and its mandate, checks, severity anchors and proof methods.
  `devloop council plan` prints the roles and reviewers a change summons; `devloop council
  check` and `devloop doctor` report a bad card, a glob that matches no file, a decision
  file that does not exist, and a council with more reviewers for a tier than
  `council.max_reviewers` allows.
- **A role library and the council skills.** devloop ships 17 role cards: six every
  council starts with (architect, test and quality, security, operability, claims and
  docs, editor) and eleven domain packs (ML and statistics, data engineering, CRM and
  RevOps, GTM strategy, payments, regulated data, frontend UX, mobile, infrastructure, LLM
  applications, public APIs), which fit the default reviewer budget together.
  `devloop council library` lists them and `devloop council add <role>` copies one into
  the project to specialise. The `council-review` skill reviews a change with the roles
  its paths summon, every P0 and P1 proven by a command; `council-design` drafts a
  project's council from its signals and the owner's answers and proves it on known
  defects.
- **The security model, council guide, cost model and upgrade guide.** The docs site now
  says what a trusted review may and may not run, what each model vendor receives (devloop
  does not redact secrets), why `.github/workflows/` needs code owners, how to write and
  prove a council, what each push costs and which settings lower it, and how to upgrade.
  Three framework decisions are recorded: every check fails closed, every finding gets a
  labelled reply, and no finding or figure is hidden.
- **A documentation site.** `mkdocs build --strict` builds `docs/` with no warnings, and
  CI runs it on every pull request. New pages: concepts (the loop enforced in CI, risk
  tiers, labels and lessons, metrics and what "aligned" means), adoption (install, shared
  workflows, secrets, branch protection, agents' identity, the council), a configuration
  reference for every `devloop.toml` key, and the skills devloop ships. Tests keep the
  configuration page and the skills page exactly in line with the code.
- **Eight workflow skills.** `pr-workflow`, `review-locally`, `address-review`,
  `split-stack`, `stateful-change`, `decision-record`, `lessons-intake` and `release` ship
  with devloop and render for every tool. A new project includes every shipped skill
  (`skills.include` defaults to all of them). Each skill names no agent-specific tool,
  every `devloop` command and flag it names exists, and each says when not to use it;
  tests enforce all three.

## 0.4.0 - 2026-11-23

### Added

- **Metrics per authoring tool.** `devloop agent --install` adds a `commit-msg` hook that
  appends an `Agent: <tool>/<model>` trailer when `DEVLOOP_AGENT` is set (it never blocks a
  commit), and `devloop metrics` reports each tool's pull requests, time to merge, threads,
  review rounds, rejected share and size. The shared `metrics.yml` runs it weekly; dev-loop
  runs it on itself.
- **`devloop feedback`.** Collects what maintainers did with review findings into the
  `review.feedback` store: a resolved finding thread with a member's labelled reply
  (`labels.prefixes`, such as `accepted:` or `rejected:`) becomes a record, and a finding
  rejected three times is suppressed (never a P1). Nothing is written when any read fails,
  and an unreadable store is never overwritten. Ported from gtm_toolkit.
- **`devloop labels` and `labels.yml`.** The "Review labels" status: every review finding
  on a pull request needs a member's labelled reply, resolved or not, and the status stays
  pending until every review in `labels.wait_for` and `labels.wait_for_checks` has
  finished. A failed read posts a failure, never a pass. dev-loop checks its own pull
  requests with it. Ported from gtm_toolkit.
- **`devloop lessons`.** Ranks the bug classes review found (seeded in `lessons.seed`,
  counted from accepted findings in `review.feedback` and council notes) and writes the
  lessons page (`lessons.doc`), the top 10 rules into `lessons.agents` between the
  `lessons:start` and `lessons:end` markers, and the patterns every reviewer checks first
  (`review.lessons`). An input that exists but cannot be read writes nothing. Ported from
  gtm_toolkit.
- **`devloop metrics`.** Measures the review loop over the pull requests merged in a window:
  time to merge, size against `pr.max_lines`, finding threads by reviewer and severity,
  labels, precision, unique accepted findings, review app reviews and model tokens. Nothing
  is dropped silently: truncated pull requests and unmeasured tokens are named. Ported
  from gtm_toolkit.

### Fixed

- **A concern after a closed hole is still listed.** "This closes the gap where tokens
  could leak despite tests failing" was read as a description; only the hole up to its
  damage verb is masked now, so a concern word after it still lists the sentence
  (Greptile on gtm_toolkit #272).

## 0.3.1 - 2026-11-23

### Added

- **Replay a gtm_toolkit pull request.** `scripts/replay.py` and the hand-run
  `replay.yml` run one pull request through gtm_toolkit's reviewers and devloop's and
  compare them: prompts must be identical, findings are matched by severity, file and
  nearby line. `[review.reviewers.NAME] summary` sets a reviewer's summary instruction,
  and three or more dimension tags read as a range ("D1-D9"), so Reflection's prompt is
  gtm_toolkit's byte for byte.

### Fixed

- **A summary sentence that only describes the change is not listed as a concern.**
  "This closes the paths where a pull request's `.gitattributes` could hide changed
  content" and "The change extends loop metrics to capture failed model attempts" no
  longer appear under "Not posted as findings". Only whole sentences of the live shapes,
  with closed word lists, are read as descriptions; anything else that names a concern is
  still listed.

## 0.3.0 - 2026-11-22

### Added

- **`devloop review --provider NAME`.** Reviews a pull request with a model and posts
  each blocking finding as an inline thread, ported from gtm_toolkit's review core: the
  same prompt, reply rules, thread markers and status names, so existing threads keep
  counting. Nothing is hidden: the summary names every finding without a thread, every
  concern that is not a finding, and every file that was not reviewed (which fails the
  status). After a completed review only the pull request's own changes are reviewed
  again, and a diff too long for one reply is reviewed in parts.
- **Reviewers.** Gemini, Reflection and any OpenAI-compatible API, with the standard
  library only, and Anthropic (`claude-opus-5-5` by default) through the official SDK as
  the optional extra `dev-loop[anthropic]`. A project sets each reviewer's model,
  endpoint, key variable and dimensions in `[review.reviewers.NAME]`, and its lens in
  `review.lenses_dir`.
- **Routing and blocking.** `[tiers]` and `review.providers` decide which reviewers a pull
  request gets; findings below `review.blocking_severities` (P3 by default) are listed in
  the summary only. `review.files` and `review.high_effort` set what is reviewed and at
  which effort. Each summary reports the tokens the review used.
- **`devloop review --local`.** Reviews the current branch and prints the findings.
- **`review.yml`.** A shared workflow for `pull_request_target` callers: devloop and its
  settings come from the base branch's checkout, and the pull request is only read through
  Git. dev-loop reviews its own pull requests with it.

### Security

- **A pull request cannot hide its code from a model reviewer.** Review diffs ignore the
  pull request's `.gitattributes` (`-diff` turned code into "Binary files differ"), and a
  changed file whose diff and contents both missed the prompt is listed as unreviewed.

## 0.2.0 - 2026-11-22

### Added

- **`devloop changelog`.** Checks changelog fragments in `changes/` and builds them
  into `CHANGELOG.md`, with sections and the paths that need an entry set in
  `[changelog]`.
- **`devloop changes`.** Tells CI whether a pull request changes only documentation
  (`[docs]` in `devloop.toml`), and which tests that read documents must still run.
- **`devloop main-health`.** After a push to main, opens one "main is red" issue per
  failing workflow, comments while it stays red and closes it when the workflow is green.
- **`devloop pr-open`.** Refuses a push to a branch whose pull request already merged or
  closed, so late commits never land on a finished branch. Runs by hand or as git's
  pre-push hook (`--git-pre-push`).
- **`devloop pr-open --install`.** Installs the guard as git's pre-push hook, in
  `core.hooksPath` when set, behind pre-commit's hook when pre-commit owns pre-push, and
  never over another tool's hook.
- **Shared workflows.** `pr-hygiene.yml` runs doctor, size, changelog and changes
  for any project, and `main-health.yml` keeps its "main is red" issue. dev-loop's own
  CI now calls both.
- **`devloop size`.** In CI, counts a pull request's changed lines and fails one
  over `pr.max_lines` unless it has the `pr.large_label` label. Skill copies, `pr.exclude`
  paths and `pr.exclude_blocks` are not counted.

## 0.1.0 - 2026-11-22

### Added

- `devloop init`, `sync` and `doctor`: one `AGENTS.md` and one set of skills,
  rendered for Claude Code, Codex, Gemini CLI, Antigravity CLI, Cursor and Copilot.
