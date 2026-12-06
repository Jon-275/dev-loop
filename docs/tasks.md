# Task file

A plan is a short list of tasks, each small enough for one pull request. The task file,
`.devloop/tasks.json`, holds that list: what each task is, which files it may touch, the
command that shows it is done, and which tasks must merge first. It is written before the
code, committed, and changed only in a reviewed commit. devloop reads it and never writes
it.

```json
{
  "version": 1,
  "tasks": [
    {
      "id": "parse-header",
      "title": "Parse the header",
      "tier": 2,
      "files": ["src/app/header.py", "tests/test_header.py"],
      "acceptance": ".venv/bin/python -m pytest tests/test_header.py -q"
    },
    {
      "id": "render-page",
      "title": "Render the page",
      "tier": 3,
      "files": ["src/app/page.py", "tests/test_page.py"],
      "acceptance": ".venv/bin/python -m pytest tests/test_page.py -q",
      "depends_on": ["parse-header"],
      "timeout": 900
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `id` | The task's one name: lower-case letters, digits and hyphens, at most 64, unique. |
| `title` | One line saying what the task is. |
| `tier` | 1, 2 or 3: the task's [risk tier](configuration.md). |
| `files` | The path patterns the task may touch, at least one. `devloop run` enforces them: a head that changes a path none of them matches is not judged, and the task waits for you ([the loop](run.md#merge-authority)). `devloop tasks verify` does not check them. |
| `acceptance` | One shell command that exits 0 when the task is done, with no NUL character. Write it before the code. |
| `depends_on` | Optional. The ids of the tasks that must be merged before this one starts. |
| `timeout` | Optional. Seconds the acceptance command may run: 1 to 3600, 600 when left out. |

`version` is the schema's version. This devloop reads version 1, and refuses a file
written for a later one rather than guess at it.

## Check it

```bash
devloop tasks check
```

It names every problem at once, and exits 1 when there is one (2 when there is no file,
or it cannot be read):

- a key it does not know (so `depend_on` is never read as "no dependencies"), a key
  written twice, a missing key, or a value of the wrong kind;
- two tasks with the same id;
- a `depends_on` id that no task has;
- a dependency cycle, with its path: `dependency cycle: a -> c -> b -> a`.
- an acceptance command holding a NUL character, which no shell can be given.

The check runs no command, so it is safe in CI.

## What devloop records about a task

A task's state is not in the task file. devloop keeps a record for each task in
`<git common dir>/devloop/task-records.json`: outside the work tree, so recording never
dirties it, never committed, and shared by every worktree of the clone. A fresh clone has
no records, and every task there reads as `todo` until it is verified. The records file is
not tamper-proof: anyone who can write the clone can write it. Keeping records out of
the task file is the owner's decision
([0014](decisions/0014-task-records-outside-the-task-file.md)). The records file has its
own `version`, apart from the task file's. A record has one of five states:

| State | Meaning |
|---|---|
| `todo` | Not started. A task with no record is `todo`. |
| `in_progress` | Being worked on, or passed once and failing now. |
| `passed` | Its acceptance command exited 0 on a recorded commit. |
| `merged` | Its pull request merged. |
| `blocked` | Set aside; it is never chosen and never run. With a pull request open, the pull request is left as it is (not judged, reviewed, pushed, answered or merged), the tasks that depend on it wait, and `devloop run` names it when it stops because nothing more can be done. |

A pass is recorded with the commit it ran on and a hash of the task's text. If the task
is edited afterwards, the pass is for another text: the task reads as `stale`, which is
"not judged", never "passed". The same holds when the commit is not in the history of
the worktree reading it (another worktree recorded the pass on its own branch): what
passed there says nothing here. Every git command devloop runs for this ignores
`git replace` and grafts (`.git/info/grafts`), which could otherwise swap the text or the
history it reads.

## Verify it

```bash
devloop tasks verify                          # every task
devloop tasks verify --task parse-header      # one task (repeat --task for more)
devloop tasks verify --tasks-from origin/main # the commands as main has them
```

It runs each task's acceptance command and records what it saw. Tasks that passed or
merged run first, so a regression shows before anything new.

- **Which text runs.** The task file is read from a commit, never from the work tree:
  `HEAD`, or the revision `--tasks-from` names. With `--tasks-from origin/main` a branch is
  not judged by a command it changed: a task whose text at `HEAD` differs is not judged.
- **A clean commit.** The work tree must be clean, with no change hidden from
  `git status`, and `HEAD` and the tree must be the same after the command as before.
  Every tracked file is read and hashed as git would store it, and compared with `HEAD`
  byte for byte and mode for mode, without the index, `.gitattributes` or any filter:
  so a stale index or a clean filter cannot make a change look committed. The cost is
  reading every tracked file in full, before and after each command: on a large tree,
  about as long as reading it twice per task.
  It follows that a file git converts when it checks it out (line endings set by
  `.gitattributes` or `core.autocrlf`, a Git LFS file, any smudge filter) reads as
  changed, and nothing is judged: verify refuses what it cannot read as committed rather
  than trust a conversion. A repository whose committed `.gitattributes` converts files
  on checkout is therefore never judged; the owner decided to keep it so
  ([decision 0015](decisions/0015-acceptance-commands-local-and-fail-closed.md)). Such a
  file is reported with its cause: "bytes differ from HEAD: converted on checkout by
  .gitattributes (eol, LFS, filter), or a stale index". A tracked path reached through a
  symbolic link to a folder reads as changed too.
  Submodules are not verified: if `HEAD` holds one, nothing is judged ("submodules are
  not verified"), since a submodule's own index or filter could hide a change in it.
  Files ignored by the committed `.gitignore` files (`.venv`, `.env`) are not looked at.
  An untracked file that only a local rule hides (`.git/info/exclude`,
  `core.excludesFile`, or a `.gitignore` that is not committed) counts as a change. A
  tool that writes its cache with a `.gitignore` of its own holding `*` (pytest, mypy,
  ruff and uv do) leaves such a file: commit a line for that cache to the project's
  `.gitignore` (`.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`), as the message says.
  File modes are compared even when `core.fileMode` is false: on a file system without
  them, every executable file reads as changed, and nothing is judged. If git's work tree
  is not the project root (`core.worktree` set to another folder, or a bare clone),
  nothing is judged. `git replace` and grafts are ignored.
- **How it runs.** Under `/bin/sh`, in the project root, with no input, in its own process
  group, which is killed at the task's `timeout`. Its output goes to
  `<git common dir>/devloop/task-logs/<id>.log` in the main worktree, and
  `<id>.<worktree>.log` in a linked worktree (`<worktree>` is its name), so verifies in two
  worktrees keep their own logs; two at once in one worktree share them. A log keeps the first 8 MiB of output and a line saying it
  stops there; the rest is read and thrown away, and the exit code is still judged. If the log cannot be written,
  the output is still read and thrown away, so the command never stalls on it.
- **What the exit code means.** 0 is a pass. 1 to 125 is a fail. Anything else (126 or 127:
  the command could not run; 128 and over: it was killed) is not judged.

| Verdict | Meaning | Recorded |
|---|---|---|
| `passed` | Exit 0 on the clean commit. | `passed`, with the commit and the text's hash. |
| `regressed` | The task had passed with this text, or is merged and had passed with any text, and now fails. | Back to `in_progress` (a merged task stays `merged`), with the failing commit. |
| `failed` | A task that never passed with this text fails: unfinished work. | Nothing. |
| `not judged` | It could not be judged; the cause is printed. | Nothing. |
| `not run` | The task is `blocked`. | Nothing. |

Not judged is never a pass and never a fail. Besides the causes above: a git command
failed, the command timed out or was interrupted, the pass being contradicted is on
another branch's history, the task's record changed while the command ran (the command
itself may have written it), or another task's record did. The command is the project's code, and it can write the records file
as well as you can. So verify reads every record before and after each run: if a record
of another task changed, the run is not judged, the ids are named, the rest are not run,
and the changed records are kept as they are (verify cannot tell a forged record from a
real one). If the records cannot be read after a run, that task is not judged and the
rest are not run; the report is still printed, every task in it once.

The last line counts every selected task once. The exit code is 2 when verify could not
start (no task file at the revision, an invalid one, records unreadable before the first
run, an unknown `--task`), else 1 when a task failed or regressed, else 3 when something was not judged or
not run, else 0: every selected task passed.

### What a pass does and does not mean

A pass means the command exited 0 at that commit, on this machine, with tracked and
unignored files as committed. It does not prove the task is done: the command runs the
project's own code, and ignored files and the machine affect the result. The records are
as trustworthy as the clone.

An acceptance command is arbitrary shell. It runs with your environment (without `GIT_*`
variables) and your files: **this is not a sandbox**. Run it on your own machine, on a
plan you have read. A process that starts its own session escapes the kill at the
timeout.

`devloop tasks verify` refuses to run in GitHub Actions (exit 2): acceptance commands run
on your own machine only, as the owner decided
([decision 0015](decisions/0015-acceptance-commands-local-and-fail-closed.md)).

To set a task aside, set its record's `state` to `blocked` in the records file by hand;
there is no command for it yet. To take it back, set the state it had before, by hand too
(`devloop run --release` does not lift a block). `devloop run` reads the record again
after each long wait (a session, the acceptance command, the wait for reviewers, your
typed yes) and before each push, reply and merge, so a block made while it runs stops the
task there.

## Which task is next

The rule a session or a loop follows, in this order:

1. a task that passed and now fails (a regression), before anything new;
2. a `stale` task, to verify again;
3. a task already in progress;
4. the first `todo` task in the file.

Whatever the kind, a task is offered only when every task it depends on is `merged`: a
regression or a stale pass of a task whose dependency has not landed waits too, since it
would be judged on a base without that dependency. When nothing can be worked on, the
answer says which tasks are waiting and for what, so "stuck" never looks like "done".
The rule is the chooser's only: `devloop tasks verify` runs any task asked of it,
whatever its dependencies.
