# Task file

The task file, `.devloop/tasks.json`, holds a plan as a short list of tasks, each small
enough for one pull request: what the task is, which files it may touch, the command that
shows it is done, and which tasks must merge first. Write it before the code, commit it,
and change it only in a reviewed commit. devloop reads it and never writes it.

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
| `files` | The path patterns the task may touch, at least one. `devloop run` enforces them ([the loop](run.md#merge-authority)); `devloop tasks verify` does not. |
| `acceptance` | One shell command that exits 0 when the task is done, with no NUL character. Write it before the code. |
| `depends_on` | Optional. The ids of the tasks that must be merged before this one starts. |
| `timeout` | Optional. Seconds the acceptance command may run: 1 to 3600, 600 when left out. |

`version` is the schema's version. devloop reads version 1 and refuses a later one.

## Check it

```bash
devloop tasks check
```

It runs no command, so it is safe in CI. It names every problem at once and exits 1 when
there is one, 2 when there is no file or it cannot be read. Problems:

- an unknown key (so `depend_on` is never read as "no dependencies"), a key written
  twice, a missing key, or a value of the wrong kind;
- two tasks with the same id;
- a `depends_on` id that no task has;
- a dependency cycle, with its path: `dependency cycle: a -> c -> b -> a`;
- an acceptance command holding a NUL character.

## Task records

A task's state is not in the task file
([decision 0014](decisions/0014-task-records-outside-the-task-file.md)). devloop keeps a
record per task in `<git common dir>/devloop/task-records.json`. It is outside the work
tree, never committed, and shared by every worktree of the clone. A fresh clone has no
records, so every task there is `todo` until verified. The file is not tamper-proof:
anyone who can write the clone can write it.

| State | Meaning |
|---|---|
| `todo` | Not started. A task with no record is `todo`. |
| `in_progress` | Being worked on, or passed once and failing now. |
| `passed` | Its acceptance command exited 0 on a recorded commit. |
| `merged` | Its pull request merged. |
| `blocked` | Set aside: never chosen and never run. Its open pull request is left as it is, and the tasks that depend on it wait. |

A pass is recorded with its commit and a hash of the task's text. It counts only for that
text, and only in a worktree whose history holds that commit. Otherwise the task reads as
`stale`: not judged, never passed.

To block a task, set its record's `state` to `blocked` by hand; there is no command for
it. To unblock it, set the state it had before, by hand too. `devloop run --release` does
not lift a block. `devloop run` reads the record again after each long wait and before
each push, reply and merge, so a block takes effect at its next step.

## Verify it

```bash
devloop tasks verify                          # every task
devloop tasks verify --task parse-header      # one task (repeat --task for more)
devloop tasks verify --tasks-from origin/main # the commands as main has them
```

It runs each task's acceptance command and records the result. Tasks that passed or
merged run first, so a regression shows before anything new. It refuses to run in GitHub
Actions (exit 2): acceptance commands run on your own machine only
([decision 0015](decisions/0015-acceptance-commands-local-and-fail-closed.md)).

**Which text runs.** The task file is read from `HEAD`, or from the revision
`--tasks-from` names, never from the work tree. With `--tasks-from origin/main`, a task
whose text at `HEAD` differs is not judged, so a branch is not judged by a command it
changed.

**A clean commit.** The work tree must match `HEAD` before and after the command. devloop
hashes every tracked file as git would store it and compares it with `HEAD`, byte for
byte and mode for mode, without the index or any filter. On a large tree this costs about
two full reads per task. Nothing is judged when:

- a file git converts on checkout (line endings from `.gitattributes` or `core.autocrlf`,
  Git LFS, a smudge filter) reads as changed: "bytes differ from HEAD: converted on
  checkout by .gitattributes (eol, LFS, filter), or a stale index". A repository whose
  committed `.gitattributes` converts files is never judged (decision 0015);
- a tracked path goes through a symbolic link to a folder;
- `HEAD` holds a submodule ("submodules are not verified");
- an untracked file is hidden only by a local rule (`.git/info/exclude`,
  `core.excludesFile`, an uncommitted `.gitignore`). A tool cache with its own
  `.gitignore` of `*` (pytest, mypy, ruff, uv) is such a file: commit a line for it to
  the project's `.gitignore` (`.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`);
- a tracked file's mode differs from `HEAD`, even when `core.fileMode` is false;
- git's work tree is not the project root (`core.worktree` elsewhere, or a bare clone).

Files ignored by the committed `.gitignore` files (`.venv`, `.env`) are not looked at.
`git replace` and grafts are ignored.

**How it runs.** Under `/bin/sh`, in the project root, with no input, with your
environment minus `GIT_*` variables, in its own process group, killed at the task's
`timeout`. Output goes to `<git common dir>/devloop/task-logs/<id>.log`
(`<id>.<worktree>.log` in a linked worktree). A log keeps the first 8 MiB; the rest is
read and thrown away, and the exit code is still judged.

**Exit codes of the command.** 0 is a pass, 1 to 125 a fail. Anything else (126 or 127:
could not run; 128 and over: killed) is not judged.

| Verdict | Meaning | Recorded |
|---|---|---|
| `passed` | Exit 0 on the clean commit. | `passed`, with the commit and the text's hash. |
| `regressed` | It had passed with this text (or is merged and had passed), and now fails. | Back to `in_progress` (a merged task stays `merged`), with the failing commit. |
| `failed` | It never passed with this text: unfinished work. | Nothing. |
| `not judged` | It could not be judged; the cause is printed. | Nothing. |
| `not run` | The task is `blocked`. | Nothing. |

Not judged is never a pass and never a fail. Besides the clean-commit causes above, a task
is not judged when a git command failed, the command timed out or was interrupted, the
pass it would contradict is on another branch's history, or a record changed while the
command ran. The command can write the records file as well as you can, so verify reads
every record before and after each run. If another task's record changed, the run is not
judged, the ids are named, and the changed records are kept as they are. The tasks after
it are then skipped: each is `not judged`, with a cause that starts `not run:`.

| Exit | Meaning |
|---|---|
| 0 | Every selected task passed. |
| 1 | A task failed or regressed. |
| 2 | It could not start: no task file at the revision, an invalid one, records unreadable, an unknown `--task`, or GitHub Actions. |
| 3 | Something was not judged or not run. |

### What a pass means

A pass means the command exited 0 at that commit, on this machine, with tracked and
unignored files as committed. It does not prove the task is done: the command runs the
project's own code, and ignored files and the machine affect it.

An acceptance command is arbitrary shell, run with your files: **this is not a
sandbox**. Run it only on a plan you have read. A process that starts its own session
escapes the kill at the timeout.

## Which task is next

`devloop status`, and `devloop run` when it picks new work, choose the next task in this
order. (`devloop run` first takes a task with an open pull request to its review: see
[what one turn does](run.md#what-one-turn-does).)

1. a task that passed and now fails (a regression);
2. a `stale` task, to verify again;
3. a task in progress;
4. the first `todo` task in the file.

Within each kind, file order decides. A task is chosen only when every task it depends on
is `merged`, and never when it is `blocked`. When nothing can be worked on, the answer
says which tasks wait and for what, so "stuck" never looks like "done". `devloop tasks
verify` runs any task asked of it, whatever its dependencies.
