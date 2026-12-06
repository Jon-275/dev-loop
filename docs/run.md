# The loop: `devloop run`

`devloop run` works through the [task file](tasks.md) on your own machine. For each task
it starts a coding agent, judges the work itself, opens a pull request with your `gh`
login, waits for the reviewers, and, with the default settings, asks you on the terminal
before every merge. It goes on until every task is merged or a stop rule fires, and
writes a note that says why. The decisions behind it are
[0017](decisions/0017-the-loop.md) and
[0024](decisions/0024-loop-authority-is-configuration.md).

It runs only on your machine, never in GitHub Actions (decisions
[0006](decisions/0006-local-benchmark.md) and
[0015](decisions/0015-acceptance-commands-local-and-fail-closed.md)), and is meant to run
while you are there: sessions are not yet isolated from you, so with the default settings
nothing merges until you type `yes` (decision 0017). `run.confirm_tiers` can take a tier
off that question: see [Merge authority](#merge-authority).

## What you need

- A clean checkout of a clone whose `origin` is the GitHub repository, with no setting
  that rewrites `origin`'s address, and `gh` logged in as you.
- `.devloop/tasks.json` on the base branch (`run.base`, `main` by default).
- `.devloop/notes/` in `.gitignore` ([hand-off notes](notes.md)).
- For each tier-1 or tier-2 task, a design at `.devloop/designs/<id>.md` on the base
  branch, with a line `Reviewers: role, role` that names every role
  `devloop council plan` summons for the task's files. Without it the task is set aside
  and starts no session.
- Acceptance commands and `run.gates` that bring what they need, as in CI (`uv run ...`):
  they run in a fresh checkout of the head, where nothing a session left beside its work
  is found.
- The agent's own login (Claude Code, `run.tool`).

## What one turn does

1. Fetches the base branch from `origin`. Its commit is the *trusted* commit: the task
   file, `devloop.toml` and the role cards are read there, never from a work tree.
2. Runs the acceptance commands of the merged tasks in a fresh checkout of the trusted
   commit, so a regression is found before anything new, an open pull request included.
3. A task with an open pull request goes first, to its review (step 6), unless it waits
   for you, is `blocked` in its record, or a task it depends on is not merged, fails on
   the base, waits for you or is `blocked`.
4. Chooses the next task whose dependencies are merged (`devloop tasks`), passing over
   the tasks that wait for you or are `blocked` and those that depend on them.
5. Starts one agent session in the task's own worktree, on the branch `run/<id>`, with a
   short prompt that points at `devloop status`. When it ends, the loop itself runs the
   acceptance command and every `run.gates` command in a fresh checkout of the head, with
   `PYTHONSAFEPATH=1`, so `python -m pytest` never imports a module the change put at the
   top of the tree in place of pytest's own, and with `PYTHONDONTWRITEBYTECODE=1`, so
   running Python leaves no `__pycache__` in the tree it judges.
6. With a pass, it pushes that commit (unless the head may not be pushed: see Merge
   authority), opens the pull request (once), and waits for the gate's status on that
   head, looking every `run.poll_seconds` for at most `run.review_wait_minutes`. A gate
   still pending then stops the run not judged, unless you block the task meanwhile: the
   record is read after each pending look, so it is left aside at the next look, said
   so, and judged again once unblocked. A red
   gate gets one review session per round: the open review threads are written to a
   file the agent reads as data, the agent writes its replies to another file, and the
   loop posts only replies labelled `accepted:` or `rejected:` to the threads that
   session was given, each as its label and then its text in a code block, so it links
   and mentions nothing. A replies file with a
   reply to any other thread, or two replies to one thread, is refused whole: nothing
   from it is posted, and the run stops. It resolves an accepted thread unless a
   maintainer started it. No review session starts while an open thread holds a
   `rejected:` reply.

   The replies a session left are kept in the run ledger, with the threads it was given
   and each thread's last comment then, until they are posted: at once when the session
   made no commit, else once its commit is pushed, by the next run if this one stops
   first. Each is posted once: one already there after that comment is not posted again,
   and if a newer comment follows it, its thread is left open as it is. A reply that
   repeats an earlier round's is posted; the file
   is marked posted only after every post. They are dropped, never posted, when a later
   session starts before an unpushed commit is pushed, when the clone's git settings
   changed during the session, when the session was `interrupted` or never started,
   and when you `--release` a wait that is about them (the release says which session's
   replies it drops); after any other wait they are kept, the stop says so, and they are
   posted once you release it, while the pull request is open and the task is not
   blocked.
7. When the gate is green, no open review thread holds a `rejected:` reply (read on
   GitHub, so a reply posted just before a crash still counts), the tier allows it and,
   where `council.require_status` names the tier, `Council review` has passed (the
   gate's status only from the workflow account; the council's from it, or a council's
   verdict posted with `devloop council report --post` for this pull request, merge base
   and tier, which the workflow keeps), it asks you on the terminal when
   `run.confirm_tiers` names the change's tier (every tier by default). The question
   says how many paths the change makes and lists the first 20, with any control
   character in a name written out as text. Anything typed before the question is thrown away; only `yes`,
   typed after it, merges. It then reads the base
   again: if the base moved while it waited, it merges the base into the branch and
   judges again first, so it never merges onto a base its judging did not see. It merges
   with a merge commit, only at the head it judged.

## Merge authority

Three `[run]` keys set what the loop may do with a judged head (decision 0024; each is
described in [Configuration](configuration.md)): `tier1` (`"pr"`, the default: a
tier-1 head is pushed and its pull request opened, and the loop never merges it;
`"hold"`: never pushed; `"merge"`: merged as tiers 2 and 3 are), `merge_tiers` (the
tiers the loop may merge at all, `[2, 3]` by default) and `confirm_tiers` (the tiers
whose merge needs your typed `yes`, every tier by default). With the defaults, tiers 2
and 3 merge on your typed `yes`, and a tier-1 change gets a pull request whose merge
waits for you. When any tier merges with no `yes`, every run says so when it starts.

Whatever those keys say, the loop never pushes a head that changes a protected path
(the loop's control files, `.github/` among them, the test runner's and build's
settings, and the names listed below): the task waits for you, with "<head> changes a
protected path; the loop pushes it only with a token that cannot change workflows".
A pushed head runs that tree's workflows with your token.

A change is tier 1 when:

- the task is tier 1, or a file it changes is tier 1 under `[tiers]`;
- it changes one of the loop's control files: `.devloop/`, `devloop.toml`, `.github/`,
  `docs/decisions/`, `devloop/`;
- it changes, anywhere and in any letter case, `AGENTS.md`, `CLAUDE.md`,
  `.gitattributes`, `.gitmodules`, `.pre-commit-config.yaml`, a `.claude/` folder, the
  test runner's or build's settings (`conftest.py`, `pytest.ini`, `.pytest.ini`,
  `pytest.toml`, `.pytest.toml`, `pyproject.toml`, `setup.cfg`, `setup.py`, `tox.ini`,
  `noxfile.py`, `.coveragerc`, `Makefile`, `GNUmakefile`, `package.json`), what Python
  runs as it starts (`sitecustomize.py`, `usercustomize.py`, any `*.pth`), or what
  decides the packages a command gets (`uv.lock`, `uv.toml`, `.python-version`,
  `requirements*.txt`, `constraints*.txt`), or a `*.mk` file a Makefile includes;
- it adds or changes any top-level Python module or package, as source, compiled
  with no source or an extension (`tool.py`, `_pytest/__init__.py`, `tool.pyc`,
  `tool.cpython-312-darwin.so`, `tool.pyd`): under `python -m` the top of the tree is
  searched first;
- it adds or changes a file Python reads to import a module the acceptance command or
  a gate names: for `python -m pkg.verify`, `pkg/__init__.py`, `pkg/verify.py`,
  `pkg/verify/__init__.py` and `pkg/verify/__main__.py`, in any importable form
  (`pytest/__main__.py` would run for `python -m pytest`);
- it changes a submodule pointer;
- it changes a file that was there before the task and that the acceptance command or a
  gate names, in any letter case (a path, a folder, `.` for the whole tree, a shell
  glob and the folders it matches, a pytest node id, an option's value, or the text of
  `sh -c`). A new file is the task's own work only when a word names it in its own
  case. A test the command reaches only by discovery is not named;
- the acceptance command or a gate has a word devloop cannot follow as a path: a
  variable, a command's output, `~`, a brace expansion, an absolute path or one above
  the top folder.

A change to a path outside the task's `files` is never judged: the task waits for you.

A pass means the acceptance command and the gates exited 0, nothing more. Code the change
adds can set that exit status itself (for example an `atexit` hook that calls
`os._exit(0)` after a test failed), and no tier rule can see that. Your typed `yes` rests
on reading the change: the question says how many paths it touches but lists only the
first 20, so read the full diff before you type `yes`. A tier you leave out
of `run.confirm_tiers` has no such check: until sessions are isolated (decision 0023),
its changes reach your base branch with no human reading them.

These rules close known ways for a change to edit what judges it; they do not close the
class. Session isolation, and judging with the base's tests rather than the branch's,
would. Until then a change can still, at tier 2:

- change a file the command reaches without naming it: a module a test imports, a
  helper, a fixture or data file, a script the named script runs, a plugin pytest loads
  by entry point;
- change a tool's settings file that is not on the list above (for example `ruff.toml`,
  `mypy.ini`, `.flake8`, `.env`);
- change what a named file links to, when that file is a symbolic link;
- reach a file through a name the shell or the tool finds at run time (`PATH`, an alias,
  a tool's own discovery) rather than one the command spells.

Your typed `yes`, after reading the full diff, is the check for each of these; a tier
left out of `run.confirm_tiers` has no such check.

## Stop rules and waits

A task that waits for you is set aside with every task that depends on it, and the
others go on. A wait about its pull request is written to the run ledger and lasts until
you run `devloop run --release <id>`: a tier-1 change, a `Council review` that is not
passing, a finding rejected on GitHub, a change outside the task's files, a pull request
closed or merged outside the loop, a conflict with the base, a merged task that fails its
acceptance command again, a merge you did not confirm, a worktree or a merge left
unfinished (the wait names the git commands that clear it). A missing design is looked at
again by each run.

A task whose record is `blocked` ([task file](tasks.md)) is left as it is: it is never
run, its pull request is not judged, reviewed, pushed, answered or merged, and the tasks
that depend on it wait. Only the stop "nothing more can be done" names it.

The run stops, writing the stop to the ledger and then to a note with its reason and
every task that waits for you, when:

| Stop | Exit code |
|---|---|
| Every task is merged. | 0 |
| A task used its sessions (`run.sessions`) or its tokens (`run.tokens`), or its last `run.no_progress` sessions made no progress; this run started `run.run_sessions` sessions. | 1 |
| Nothing more can be done (each task left is merged, waits for you, is blocked or depends on one that does; the note lists each wait and its pull request, and names each blocked task; a task whose worktree or merge a stopped git or a session left unfinished waits for you, with the commands that clear it), a pull request is ready but there is no terminal to ask on, a session's tokens are not known, or the clone's git settings or hooks changed during a session. | 3 |
| Not judged: a read of git, GitHub, the records or the ledger failed, a git command did not answer within its bound (120 s for `fetch`, `push`, `worktree add` and `merge`, which can download through a filter such as git-lfs; 60 s for every other), the ledger was changed outside the loop, the reviewers did not finish in time, an agent session was interrupted, merged work that could not be judged on the base, or an error the loop did not expect (also raised). Also a stop (SIGTERM, a hangup, Ctrl-C) while the loop judges a head or checks merged work: the running command's process group is killed, no session starts, and the stop is written as usual; a hangup ignored under `nohup` does not stop it. | 3 |
| It could not start: in GitHub Actions, no `devloop.toml`, a checkout with changes, another `devloop run` in the clone, or a git command that failed or did not answer before the loop started (the fetch of the base, say). | 2 |

The token cap counts input, output and cache-write tokens and a tenth of cache-read
tokens, as the tool reported them. It is checked between sessions: no new session starts
once a task has reached it, and one session can go past it. A session counts against the
budget from just before it starts, so a harness that is killed still counts it. The
budget is counted from the ledger, so starting the loop again does not reset it; raise
the number in `[run]` to let a stopped task go on. A session whose tokens are not known
stops its task: the cap cannot be judged. When you have looked,
`devloop run --accept-unknown-tokens <id>` accepts those sessions.

A session that times out, stops producing output for `run.idle_minutes` (the watchdog),
or is killed by a signal is not judged: its process group is killed and nothing of it is
read as a pass.

## Files

Kept in the clone's git folder, never committed: `devloop/run/ledger.jsonl` and its
`ledger.jsonl.seal` (each session, wait and stop), `devloop/run/worktrees/<id>` (each
task's worktree), `devloop/run/sessions/<id>/<n>` (each session's log, record, threads
and replies), `devloop/run/logs` (the gates' output) and `devloop/run/judging/<id>` (the
fresh checkout a head is judged in, removed after).

## What it does not do

Sessions are not isolated from you.
[Decision 0023](decisions/0023-session-isolation.md) settles how they will be, and the
box contract it builds on is in place, but nothing uses boxes yet, and the one backend
built, `Plain`, runs the work as you ([session isolation](isolation.md#built-so-far)).
Until isolation is built:

- A session runs as you, with your files, your git settings and your `gh` login. It can
  act as you on GitHub, and a process it starts in its own session (`setsid`) outlives
  it unseen. The loop judges in a fresh checkout, never in the session's worktree, and
  by default merges only with your typed `yes`; neither is isolation.
- The loop's own git commands run with hooks, `core.fsmonitor` and the attributes file
  off, with no system or global settings file, and with your system and global settings
  as they were when the run started (the files they include read once, then), kept in
  the loop's memory and passed in the environment, below the clone's own settings as
  git ranks them, so no file a session could write is read in their place. It reads
  commits with no replacement objects. A change during a session to the settings files
  your own git reads (including `config.worktree` and included files), the default
  hooks folder, `info/attributes`, `info/grafts`, `objects/info/alternates`,
  `~/.config/git/attributes` or the replacement refs stops the run, and its stop is
  then not noted (noting would run git with the changed settings); one made between
  runs is not seen.
- Your own git, after the run, still reads what a session may have changed and the loop
  does not watch: hooks in a `core.hooksPath` folder or an attributes file named by
  `core.attributesFile` (only the setting itself is watched, not the files). The
  clone's own settings (`.git/config`) are watched during a run, as above; the loop's
  git reads them live, so a change to them made between runs is not seen. This is one
  class: a session that runs as you can change what your git reads. Each round of
  review has found another file in it; the loop does not chase them. Session isolation
  ([decision 0023](decisions/0023-session-isolation.md)) closes the class.
- The ledger stops the run when it holds a byte the loop did not write, during a run or
  between runs (its seal). A session runs as you, so it can still rewrite both the
  ledger and its seal, or delete both: the next run reads that as a new ledger, and
  every budget starts again. Isolation's invariant I2 (a box cannot write the loop's
  files) is what closes this.
- The acceptance command and the gates run with your environment, as `devloop tasks
  verify` does.
- The tokens are what the tool printed; the agent can write its own log. The session
  cap and the time limits are what the loop measures itself.
- No event tells it that the reviewers are done: it polls, a bounded number of times.
  Between its last read of the base and the merge, the base can still move; requiring
  branches to be up to date in branch protection closes that.
