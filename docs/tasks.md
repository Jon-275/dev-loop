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
