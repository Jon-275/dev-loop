# Session status

A coding session starts with an empty context. `devloop status` prints what is known
about the branch on one screen, so the first step of a session is one command. The
`session-start` skill makes it step 1 in every tool.

```bash
devloop status                          # the screen
devloop status --json                   # one JSON record
devloop status --offline                # do not ask GitHub
GITHUB_TOKEN=$(gh auth token) devloop status
```

It reads only. It writes no file, runs no gate and no acceptance command, changes no
task record, and only reads GitHub (`GET` requests and one GraphQL query).

## What it shows

| Part | From | What it says |
|---|---|---|
| Branch | git | the branch checked out and its commit |
| Task | `.devloop/tasks.json` in the work tree, and the task records | the task to work on next, why ([which task is next](tasks.md#which-task-is-next)), its tier and its acceptance command; or that every task is merged; or which tasks wait for which |
| Tasks | the same | how many tasks passed, of how many, with every standing counted; the regressed and stale ones, and records whose task no longer exists, by id |
| Pull request | GitHub | the branch's pull request: the open one, else the newest; its number, state (open, closed or merged), and whether its head is the local `HEAD` |
| Review threads | GitHub | how many threads are unresolved, of how many; each unresolved one by file, line, first commenter and link |
| Checks | GitHub, on the pull request's head commit | check runs and commit statuses: failing, pending, passed and other (skipped, neutral), each failing and pending one by name |
| Hand-off note | `devloop notes` | the newest note of the branch, as `devloop notes show` prints it, and whether its commit is `HEAD` |

The acceptance command is printed as text from the task file: status did not run it.
To judge a task, run `devloop tasks verify --task <id>`. When `.devloop/tasks.json` has
uncommitted changes, the task part says so: it shows the work tree's text, which no
reviewed commit holds yet.

Gate results in the note are what the note's file says. The file is not protected
([a note is not evidence](notes.md#a-note-is-not-evidence)), so status prints the note
as data and judges nothing from it.

The text lists the first 5 failing checks, pending checks and unresolved threads, and
says how many more there are. `--json` lists all of them.

## Read, absent, not read

Every part has one state:

| State | Meaning |
|---|---|
| `read` | The source was read; the figures are what it said. |
| `absent` | The source was read and holds nothing: no task file, no pull request for the branch, no note. Its reason is printed. With no task file, any task records there are named in the reason, since none of them has a task. |
| `not_read` | The source could not be read. Its reason is printed, and it has no figures. |

A part that was not read is never shown as "none" or as zero: its line says
`not read: <reason>`, its JSON figures are `null`, and the last line names every such
part. "Not read" means unknown, never fine ([decision 0003](decisions/0003-fail-closed.md)).

The threads and checks are `absent` when the branch has no pull request, and not read
when the pull request was not. A listing is read to its end or not at all: one that
does not end within 10 pages of 100, or whose items do not add up to GitHub's own
count, is not read.

Causes of `not_read` include: no `GITHUB_TOKEN`, `--offline`, GitHub unreachable or
refusing (its HTTP status is named), an answer in another shape (such as a listed pull
request whose head is another branch), a detached `HEAD` (no branch to look up), a remote
that is not a repository on github.com, a task file that is not valid, task records
that cannot be read, and a notes file whose newest line is damaged.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every part was read, or is absent. |
| 3 | At least one part was not read. |
| 2 | The arguments are wrong. |

A failing check, an unresolved thread or a regressed task does not change the exit
code: status reports, it does not gate. Whether a pull request may merge is the
[merge gate](gate.md)'s verdict.

## GitHub

- The token is `GITHUB_TOKEN` only. It is sent only to `https://api.github.com/`
  through devloop's one GitHub client, which follows no redirect, and is never printed.
- The repository is `--repo OWNER/NAME`, else the one the `--remote` (default `origin`)
  points to. It must be on github.com; GitHub Enterprise Server is not supported
  ([decision 0012](decisions/0012-github-budget.md)).
- The pull request is found by its head, `OWNER:BRANCH`, with `OWNER` the repository's
  owner. A branch pushed to a fork is not found; the reason line names the head that
  was looked up.
- Every read shares one budget for GitHub's failures, status's own: 1 retry and
  45 seconds ([decision 0012](decisions/0012-github-budget.md)). Each socket operation
  of a status read times out after 14 seconds (other commands wait 30). The one retry is
  made after a 15-second wait when the first attempt failed within 16 seconds: a
  connection refused at once, or one that timed out, which ends a little after its 14
  seconds. With no network, the pull request is tried, tried once more, and then marked
  not read: after about 43 seconds when both attempts time out, sooner when they fail at
  once. Threads and checks are then not asked. An attempt that makes several socket
  operations can take longer than 14 seconds; past 16 it is not retried. A request that
  succeeds slowly, or a connection that trickles past its timeout, is not bounded
  (decision 0012, Scope). Status says on standard error when it starts reading GitHub.
  `--offline` asks nothing.

## Text from outside

The task file, GitHub (check names, logins, paths, links) and the note are text that
others write. Control characters, text-direction marks and line separators in it are
printed as escapes, so no value can put a line of its own on the screen, and a value
over 200 characters is cut, with the number of characters cut printed. This does not
change what the text says: a check named "ready to merge" is printed as it is. Thread
bodies and pull request titles are not printed. JSON is written in ASCII.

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

Every part is in `parts`, and every part has every one of its keys: `state`, `reason`
and its figures, `null` when it was not read or is absent.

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
