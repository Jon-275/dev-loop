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
| `files` | The path patterns the task may touch, at least one. Recorded, not yet enforced. |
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
| `blocked` | Set aside; it is never chosen and never run. |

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
  Ignored files (`.venv`, `.env`) are not looked at.
- **How it runs.** Under `/bin/sh`, in the project root, with no input, in its own process
  group, which is killed at the task's `timeout`. Its output goes to
  `<git common dir>/devloop/task-logs/<id>.log`.
- **What the exit code means.** 0 is a pass. 1 to 125 is a fail. Anything else (126 or 127:
  the command could not run; 128 and over: it was killed) is not judged.

| Verdict | Meaning | Recorded |
|---|---|---|
| `passed` | Exit 0 on the clean commit. | `passed`, with the commit and the text's hash. |
| `regressed` | The task had passed with this text, and now fails. | Back to `in_progress` (a merged task stays `merged`), with the failing commit. |
| `failed` | A task that never passed with this text fails: unfinished work. | Nothing. |
| `not judged` | It could not be judged; the cause is printed. | Nothing. |
| `not run` | The task is `blocked`. | Nothing. |

Not judged is never a pass and never a fail. Besides the causes above: a git command
failed, the command timed out or was interrupted, the pass being contradicted is on
another branch's history, or the task's record changed while the command ran.

The last line counts every selected task once. The exit code is 2 when verify could not
start (no task file at the revision, an invalid one, unreadable records, an unknown
`--task`), else 1 when a task failed or regressed, else 3 when something was not judged or
not run, else 0: every selected task passed.

### What a pass does and does not mean

A pass means the command exited 0 at that commit, on this machine, with tracked and
unignored files as committed. It does not prove the task is done: the command runs the
project's own code, and ignored files and the machine affect the result.

An acceptance command is arbitrary shell. It runs with your environment (without `GIT_*`
variables) and your files: **this is not a sandbox**. Run it on your own machine, on a
plan you have read. `devloop tasks verify` refuses to run in GitHub Actions. A process
that starts its own session escapes the kill at the timeout.

To set a task aside, set its record's `state` to `blocked` in the records file by hand;
there is no command for it yet.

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
