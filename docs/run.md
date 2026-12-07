# The loop: `devloop run`

`devloop run` works through the [task file](tasks.md) on your own machine. For each task
it starts a coding agent, judges the work itself, opens a pull request with your `gh`
login, answers the reviewers, and merges once you type `yes`. Use it when you have a
list of tasks and are at the terminal to approve each merge. The decisions behind it are
[0017](decisions/0017-the-loop.md) and
[0024](decisions/0024-loop-authority-is-configuration.md).

It never runs in GitHub Actions ([0006](decisions/0006-local-benchmark.md),
[0015](decisions/0015-acceptance-commands-local-and-fail-closed.md)). Sessions are not
isolated from you (see [Limits](#limits)), so stay at the terminal while it runs. With
the default `run.confirm_tiers`, nothing merges until you type `yes`; the line it prints
at the start names which tiers wait for your `yes`.

## What you need

- A clean checkout whose `origin` is the GitHub repository, and `gh` logged in as you.
- `.devloop/tasks.json` on the base branch (`run.base`, `main` by default).
- `.devloop/notes/` in `.gitignore` ([hand-off notes](notes.md)).
- For each tier-1 or tier-2 task, a design at `.devloop/designs/<id>.md` on the base
  branch with a line `Reviewers: role, role`. It must name every role
  `devloop council plan` summons for the task's files, and only roles that have a card.
  Without it the task waits and starts no session.
- Acceptance commands and `run.gates` that install what they need (`uv run ...`): they
  run in a fresh checkout of the head, not in the session's worktree.
- The agent's own login (Claude Code by default: `run.tool`).

Every `[run]` key is described in [Configuration](configuration.md).

## Start, watch and stop

```bash
devloop run                                  # work until a stop rule fires
devloop run --release <task>                 # end a task's wait for you, then exit
devloop run --accept-unknown-tokens <task>   # accept sessions whose tokens are not known
```

- **Start.** It refuses to start (exit 2) in GitHub Actions, with no `devloop.toml`, with
  uncommitted changes, when another `devloop run` holds the clone's lock, or when a git
  command fails before the loop starts. It then prints that sessions are not isolated,
  and which tiers wait for your `yes`, which merge with no `yes`, and which you merge
  yourself, read from `run.merge_tiers` and `run.confirm_tiers` at the trusted commit.
- **Watch.** Warnings go to standard error. Session logs are under [Files](#files);
  [`devloop status`](status.md) and the [hand-off notes](notes.md) show where a task
  stands.
- **Answer.** When a pull request is ready, the loop asks on the terminal and lists the
  first 20 paths the change touches. Only `yes`, typed after the question, merges.
  Anything typed earlier is thrown away.
- **Stop.** Ctrl-C, SIGTERM or a hangup at any step stops the run *not judged*: it
  writes `not judged: interrupted by <signal>` to the ledger and to the note, and exits
  3. During a session or while the loop judges, it first kills the running process
  group. During one of the loop's git or `gh` calls, it kills that call first; a signal
  while the call is being started takes effect as soon as it has started. A signal
  while a ledger event is written takes effect once it is written. One
  while the stop is written is dropped, so a second Ctrl-C does not end the run then:
  the note's git commands can take up to 60 s each, and only Ctrl-\ or SIGKILL ends it
  sooner. If a Ctrl-C at the terminal also stops the note's git, the note is not
  written and the run says so. A hangup ignored under `nohup` stays ignored. The next
  run carries on from the ledger, the task records and GitHub.
- **End.** It prints `devloop run stopped (<kind>): <reason>` and a line
  `waiting for you: <task>: <why>` for each task that waits. It writes the stop to the
  ledger and to the task's notes, with what to do next.

## What one turn does

1. **Reads the base.** It fetches `run.base` from `origin`. That commit is the *trusted*
   commit: the task file, `devloop.toml` and the role cards are read there, never from a
   worktree.
2. **Checks merged work.** It runs each merged task's acceptance command in a fresh
   checkout of the trusted commit, so a regression shows before anything new starts.
3. **Picks a task.** A task with an open pull request goes first, to its review. Else it
   picks the next task whose dependencies are merged
   ([which task is next](tasks.md#which-task-is-next)). It
   passes over tasks that wait for you or are `blocked`, and those that depend on them.
4. **Runs a session.** It starts one agent session in the task's worktree, on the branch
   `run/<id>`. The prompt names the task, its files and its acceptance command, and asks
   the agent to commit, not push, and to leave a note.
5. **Judges the head.** In a fresh checkout of the head it runs the acceptance command
   and every `run.gates` command, with `PYTHONSAFEPATH=1` and
   `PYTHONDONTWRITEBYTECODE=1`. A pass means each exited 0. A head that changes a path
   outside the task's `files` is not judged: the task waits for you.
6. **Opens the pull request.** On a pass it pushes the head and opens the pull request
   (once), unless [Merge authority](#merge-authority) forbids the push.
7. **Waits for review.** It reads the gate's status every `run.poll_seconds`, for at
   most `run.review_wait_minutes`. While the gate is red it starts one review session per
   round (see [Review rounds](#review-rounds)).
8. **Merges.** When the gate is green, it merges only if all of these hold:
   - no open thread holds a `rejected:` reply;
   - the tier may merge (`run.merge_tiers`);
   - `Council review` passed, where `council.require_status` names the tier;
   - you typed `yes`, where `run.confirm_tiers` names the tier.

   The question gives the change's path count and lists its first 20 paths, so read the
   full diff before you type `yes`. If the base moved meanwhile, the loop merges the base
   into the branch and judges again first. It merges with a merge commit, at the judged
   head only.

## Review rounds

- The loop writes the pull request's open threads to a file the agent reads as data.
  The agent writes its replies to another file.
- The loop posts only replies labelled `accepted:` or `rejected:`, and only to the
  threads that session was given. Each is posted as its label and then its text in a
  code block, so it links and mentions nothing.
- A replies file with a reply to any other thread, or two replies to one thread, is
  refused whole, and the run stops.
- It resolves an accepted thread, unless a maintainer started it.
- No review session starts while an open thread holds a `rejected:` reply: the task waits
  for you.
- Replies are kept in the ledger until posted: at once when the session made no commit,
  else after its commit is pushed (by the next run, if this one stops first). Each is
  posted once.
- Replies are dropped, never posted, when:
  - a later session starts before the commit is pushed;
  - the clone's git settings changed during the session;
  - the session was interrupted or never started;
  - you `--release` a wait about them (the release says so).

  After any other wait they are kept, and posted once you release it.

## Merge authority

Three `[run]` keys set what the loop may do with a judged head
([decision 0024](decisions/0024-loop-authority-is-configuration.md)):

| Key | Default | Meaning |
|---|---|---|
| `tier1` | `"pr"` | `"pr"`: push a tier-1 head and open its pull request, never merge it. `"hold"`: never push it. `"merge"`: merge it as tiers 2 and 3. |
| `merge_tiers` | `[2, 3]` | The tiers the loop may merge. It names tier 1 only with `tier1 = "merge"`. |
| `confirm_tiers` | `[1, 2, 3]` | The tiers whose merge needs your typed `yes`. |

With the default `confirm_tiers`, a tier-2 or tier-3 change merges only with your typed
`yes`, and you merge a tier-1 change yourself. A tier left out of `confirm_tiers` merges with no human reading it.

Whatever these keys say, the loop never pushes a head that changes a protected path (the
first two bullets below). The task waits with "<head> changes a protected path; the loop
pushes it only with a token that cannot change workflows". A pushed head runs that
tree's workflows with your token.

A change is tier 1 when it:

- changes `.devloop/`, `devloop.toml`, `.github/`, `docs/decisions/` or `devloop/`;
- changes, anywhere and in any letter case: `AGENTS.md`, `CLAUDE.md`, `.gitattributes`,
  `.gitmodules`, `.pre-commit-config.yaml`, a `.claude/` folder, `conftest.py`,
  `pytest.ini`, `.pytest.ini`, `pytest.toml`, `.pytest.toml`, `pyproject.toml`,
  `setup.cfg`, `setup.py`, `tox.ini`, `noxfile.py`, `.coveragerc`, `Makefile`,
  `GNUmakefile`, `package.json`, `sitecustomize.py`, `usercustomize.py`, `*.pth`,
  `uv.lock`, `uv.toml`, `.python-version`, `requirements*.txt`, `constraints*.txt` or
  `*.mk`;
- belongs to a tier-1 task, or changes a file that is tier 1 under `[tiers]`;
- adds or changes a top-level Python module or package, in any importable form (`.py`,
  `.pyc`, `.so`, `.pyd`);
- adds or changes a file Python reads to import a module the acceptance command or a
  gate names (for `python -m pkg.verify`: `pkg/__init__.py`, `pkg/verify.py`,
  `pkg/verify/__init__.py`, `pkg/verify/__main__.py`);
- changes a submodule pointer;
- changes an existing file the acceptance command or a gate names, in any letter case: a
  path, a folder, `.`, a glob, a pytest node id, an option's value, or text inside
  `sh -c`. A test reached only by discovery is not named;
- is judged by an acceptance command or gate with a word devloop cannot follow as a
  path: a variable, a command's output, `~`, a brace expansion, an absolute path or a
  path above the top folder.

These rules close known ways for a change to edit what judges it, not all of them. At
tier 2 a change can still edit a module a test imports, a fixture, an unlisted tool
setting (`ruff.toml`, `.env`) or a symbolic link's target, or set its own exit status
(an `atexit` hook calling `os._exit(0)`). For a tier in `run.confirm_tiers`, your
`yes`, after reading the full diff, is the check for each of these.

## Waits

A task that waits for you is set aside with every task that depends on it; the others go
on. A wait is written to the ledger and lasts until `devloop run --release <id>`. A task
waits when:

- the change is tier 1 and the loop may not merge it, or it changes a protected path;
- `Council review` is not passing on a tier that requires it;
- a finding was rejected (by the agent or on GitHub);
- the head changes paths outside the task's `files`;
- the pull request was closed, or merged outside the loop;
- the branch conflicts with the base;
- a merged task fails its acceptance command again;
- you did not type `yes`;
- a worktree or merge was left unfinished (the wait names the git commands that clear it);
- a design is missing. This wait alone is not written to the ledger: each run looks
  again.

A task whose record is `blocked` ([task file](tasks.md)) is left as it is, with its pull
request, and the tasks that depend on it wait. The loop reads the record again after
each long wait, so a block you set during a run takes effect at the next step.

## Stops

| Kind | Exit | When |
|---|---|---|
| `done` | 0 | Every task is merged. |
| `budget` | 1 | A task used `run.sessions` sessions or `run.tokens` tokens, or its last `run.no_progress` sessions made no commit that changed the tree; or this run started `run.run_sessions` sessions. |
| `owner` | 3 | Nothing more can be done: every task left is merged, waits, is blocked or depends on one that does. Also: a pull request is ready but there is no terminal to ask on; a session's tokens are not known; the clone's git settings or hooks changed during a session. |
| `not_judged` | 3 | The loop could not judge, so it decided nothing (see below). |
| | 2 | It could not start (see [Start, watch and stop](#start-watch-and-stop)). |
| | 130, 143, 129 | Ctrl-C (130), SIGTERM (143) or a hangup (129) came before the loop started, after it ended, or in the instant between its last step and writing its stop: no stop is written, and the next run reads the ledger as after a crash. |

**Not judged** never means healthy or failed. It stops the run when:

- a read of git, GitHub, the task records or the ledger failed;
- a git command did not answer in time (120 s for `fetch`, `push`, `worktree add` and
  `merge`; 60 s for the rest);
- the ledger holds a byte the loop did not write;
- the reviewers did not finish within `run.review_wait_minutes`;
- a session was interrupted, or the agent could not start;
- merged work could not be checked on the base;
- the pull request could not be opened, or merged at the judged head;
- you stopped the run (Ctrl-C, SIGTERM or a hangup);
- an error the loop did not expect (it is also raised).

Fix what the reason names and run `devloop run` again.

**Tokens.** The cap counts input, output and cache-write tokens, plus a tenth of
cache-read tokens. It is checked between sessions, so one session can go past it. The
ledger keeps the count, so starting again does not reset it: raise the number in `[run]`
to let a stopped task go on. A session whose tokens are not known stops its task; once
you have looked, `--accept-unknown-tokens <id>` accepts it.

**Sessions.** A session that runs over `run.session_minutes`, is silent for
`run.idle_minutes`, or is killed by a signal is not judged: its process group is killed.

## Files

All in the clone's git folder, never committed:

| Path | Holds |
|---|---|
| `devloop/run/ledger.jsonl`, `ledger.jsonl.seal` | each session, wait, reply and stop |
| `devloop/run/worktrees/<id>` | the task's worktree |
| `devloop/run/sessions/<id>/<n>` | each session's log, record, threads and replies |
| `devloop/run/logs` | the gates' output |
| `devloop/run/judging/<id>` | the fresh checkout a head is judged in, removed after |

## Limits

Sessions are not isolated. [Decision 0023](decisions/0023-session-isolation.md) settles
how they will be; see [what is built so far](isolation.md#built-so-far). Until then:

- A session runs as you, with your files, git settings and `gh` login, and can act as
  you on GitHub. A process it starts with `setsid` outlives it.
- The loop's own git runs with hooks and `core.fsmonitor` off, and stops the run when a
  session changes the git settings or hooks. Your own git, after the run, still reads
  files a session may have changed, such as hooks in a `core.hooksPath` folder.
- A session can rewrite or delete the ledger and its seal; every budget then starts
  again.
- The acceptance command and the gates run with your environment.
- The tokens are what the agent printed; the loop measures sessions and time itself.
- The base can move between the loop's last read and the merge; branch protection that
  requires up-to-date branches closes that.
