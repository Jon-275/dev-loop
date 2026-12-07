# Session status

`devloop status` prints on one screen what is known about the branch: the next task, the
pull request, its review threads and checks, and the last hand-off note. Run it first in
every coding session; the `session-start` skill makes it step 1 in every tool.

```bash
devloop status                          # the screen
devloop status --json                   # one JSON record
devloop status --offline                # do not ask GitHub
GITHUB_TOKEN=$(gh auth token) devloop status
```

It only reads. It writes no file, runs no gate or acceptance command, changes no task
record, and only reads GitHub (`GET` requests and one GraphQL query).

## What it shows

| Part | From | What it says |
|---|---|---|
| Branch | git | the branch and its commit |
| Task | `.devloop/tasks.json` in the work tree, and the task records | the next task, why it was chosen ([which task is next](tasks.md#which-task-is-next)), its tier and acceptance command; or that every task is merged; or which tasks wait for which |
| Tasks | the same | how many tasks passed, of how many, by standing; the regressed and stale ones, and records with no task, by id |
| Pull request | GitHub | the branch's open pull request, else its newest: number, state (open, closed or merged), and whether its head is the local `HEAD` |
| Review threads | GitHub | unresolved threads, of how many; each by file, line, first commenter and link |
| Checks | GitHub, at the pull request's head | check runs and commit statuses: failing, pending, passed and other (skipped, neutral), each failing and pending one by name |
| Hand-off note | `devloop notes` | the branch's newest note, as `devloop notes show` prints it, and whether its commit is `HEAD` |

- The acceptance command is printed as text; status does not run it. To judge a task,
  run `devloop tasks verify --task <id>`.
- When `.devloop/tasks.json` has uncommitted changes, the task part says so.
- The note is printed as data and judges nothing
  ([a note is not evidence](notes.md#a-note-is-not-evidence)).
- The text lists the first 5 failing checks, pending checks and unresolved threads, and
  says how many more there are. `--json` lists all of them.

## Read, absent, not read

Every part has one state:

| State | Meaning |
|---|---|
| `read` | The source was read; the figures are what it said. |
| `absent` | The source was read and holds nothing: no task file, no pull request, no note. The reason is printed. With no task file, any task records are named. |
| `not_read` | The source could not be read. The reason is printed, and it has no figures. |

A part not read is never shown as "none" or zero: its line says `not read: <reason>`,
its JSON figures are `null`, and the last line names every such part. Not read means
unknown, never fine ([decision 0003](decisions/0003-fail-closed.md)).

Threads and checks are `absent` when the branch has no pull request, and not read when
the pull request was not read. A listing is read to its end or not at all: one longer
than 10 pages of 100, or whose items do not add up to GitHub's own count, is not read.

A part is not read when, for example:

- there is no `GITHUB_TOKEN`, or you passed `--offline`;
- GitHub is unreachable or refuses (its HTTP status is named), or answers in another
  shape;
- `HEAD` is detached, or the remote is not a repository on github.com;
- the task file is not valid, or the task records cannot be read;
- the notes file's newest line is damaged.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every part was read, or is absent. |
| 2 | The arguments are wrong. |
| 3 | At least one part was not read. |

A failing check, an unresolved thread or a regressed task does not change the exit
code: status reports, it does not gate. The [merge gate](gate.md) decides whether a pull
request may merge.

## GitHub

- The token is `GITHUB_TOKEN` only. It goes only to `https://api.github.com/`, through
  devloop's one GitHub client, which follows no redirect. It is never printed.
- The repository is `--repo OWNER/NAME`, else the one `--remote` (default `origin`)
  points to. It must be on github.com; GitHub Enterprise Server is not supported
  ([decision 0012](decisions/0012-github-budget.md)).
- The pull request is found by its head, `OWNER:BRANCH`, with the repository's owner. A
  branch pushed to a fork is not found; the reason names the head looked up.
- Status has its own budget for GitHub's failures: 1 retry and 45 seconds. Each socket
  operation times out after 14 seconds. The retry comes after a 15-second wait, and only
  when the first attempt failed within 16 seconds. With no network the pull request is
  marked not read after about 43 seconds when both attempts time out, or about 15
  seconds when both fail at once. Threads and checks are then not asked. A
  response that trickles in slowly is not bounded (decision 0012, Scope).
- Status says on standard error when it starts reading GitHub.

## Text from outside

The task file, GitHub (check names, logins, paths, links) and the note hold text others
write. Status prints control characters, text-direction marks and line separators in it
as escapes, so no value can add a line of its own, and cuts a value over 200 characters,
saying how many it cut. It does not change what the text says: a check named "ready to
merge" is printed as it is. Thread bodies and pull request titles are not printed. JSON
is written in ASCII.

## JSON

```json
{
  "schema": 1,
  "root": "/path/to/project",
  "exit": 3,
  "not_read": ["pull_request", "threads", "checks"],
  "parts": {
    "branch": {"state": "read", "reason": null, "name": "feat/x", "detached": false, "head": "..."},
    "pull_request": {"state": "not_read", "reason": "no GITHUB_TOKEN; ...", "number": null, "...": null}
  }
}
```

Every part is in `parts` with every key: `state`, `reason` and its figures, `null` when
the part was not read or is absent.

| Part | Figures |
|---|---|
| `branch` | `name`, `detached`, `head` |
| `task` | `kind` (`choice`, `done` or `stuck`), `id`, `title`, `chosen_because`, `tier`, `acceptance`, `files`, `waiting`, `uncommitted` |
| `tasks` | `total`, `by_standing`, `regressed`, `stale`, `orphans` |
| `pull_request` | `number`, `pr_state`, `draft`, `head`, `url`, `found`, `local_head` |
| `threads` | `total`, `unresolved`, `open` |
| `checks` | `head`, `total`, `passed`, `failing`, `pending`, `other` |
| `note` | `warning`, `total`, `commit`, `current`, `time`, `gates`, `reported`, `lines` |

`schema` changes when a key is renamed or removed; a new key may be added within it.
