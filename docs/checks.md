# Quick and full checks

A push to a pull request does not need every test to tell its author something useful,
but a merge needs every test to have passed on exactly what merges. devloop splits the
two:

- **Quick checks**, on every push: static checks, and the tests the change can reach,
  read from the module import graph. Any doubt runs every test.
- **Full checks**, once on the exact head when the reviews are done: every test, and
  coverage and the time budget where the project's own command measures them. This is
  the merge evidence ([the full run](#the-full-run)).

Test selection never decides a merge, as long as the merge gate needs the full run
(`[gate] full_workflow` set, with `gate-full.yml` called): then a wrong selection costs
time, never correctness. Without it, a required job that ran a selection is the merge
evidence; `devloop doctor` warns about `[checks]` set without `gate.full_workflow`.

## Turning selection on

Set up the full run first ([below](#the-merge-gate-and-the-full-run)), then add
`[checks]` to `devloop.toml` ([configuration](configuration.md#checks)):

```toml
[checks]
sources = ["src"]        # the folders that hold your packages
test_paths = ["tests"]   # where the tests import helpers from (pytest's pythonpath)
```

Without the table, `devloop changes` answers documents only, or everything. A file the
merge gate's built-in rules call a control file is never a document, with or without the
table. The globs a project adds with `gate.control`, and the files devloop adds from its
settings (other than the skills folders), are still documents without the table when
`docs.files` matches them: keep them out of `docs.files`, or turn on `[checks]` and name
them in `checks.full`.

Before you rely on it, run `devloop ci-time` ([cost model](cost.md#waiting-or-running)).
If most of your CI job time is spent waiting for a runner, selection saves little:
fewer, larger jobs save more.

## What `devloop changes` says

`devloop changes --event "$GITHUB_EVENT_NAME" --config-from HEAD^1` on the pull
request's merge ref writes these outputs:

| Output | Meaning |
|---|---|
| `scope` | `docs`, `selected` or `full` |
| `reason` | why, in one line |
| `selected_count`, `total_count` | test files selected, of all test files |
| `code` | `false` only for `docs` (as before) |
| `doc_tests` | for `docs`: the tests that read documents (as before) |

`--selection FILE` writes the selected test files, one per line. The job summary lists
every selected file (with why, for those that always run) and every deselected file.
A partial run says "Coverage and the time budget: not judged (partial run: N of M test
files)", and gives no figure.

Run it in the job that runs the tests, and run everything unless the scope is exactly
`selected`:

```yaml
- id: scope
  run: devloop changes --event "$GITHUB_EVENT_NAME" --config-from HEAD^1 --selection "$RUNNER_TEMP/selected.txt"
- if: ${{ steps.scope.outputs.scope == 'selected' }}
  run: python -m pytest --no-cov $(cat "$RUNNER_TEMP/selected.txt")
- if: ${{ steps.scope.outputs.scope != 'selected' }}
  run: python -m pytest
```

Locally, `devloop changes --local --base origin/main` (refused in CI) prints the same scope for your
working tree (new files included) and the pytest line to run. It uses your working
tree's `devloop.toml`, so it is a preview; CI uses the base's.

## How a test is selected

A test file runs when it changed, or when its imports reach a changed module, directly
or through other modules (a module's parent packages count: importing `a.b` runs
`a/__init__.py`). Every `import` counts, inside a function or under `TYPE_CHECKING` too.

A test file **always runs**, named with the reason, when it, or anything it imports from
the test folders, starts a process (`subprocess`, `runpy`, `os.system`, `sys.executable`
and the like), imports by name (`import_module`, `__import__`, loading a file as a
module), reads files beside it (`__file__`), or uses `pytester`; or when its imports
reach a source module that starts Python or imports by name. The import graph cannot see
what such a test reaches, so it is never pruned. `checks.always` adds test files of your
own.

When a document changes beside code, the tests that read documents run too. A
document that is also a control file (`AGENTS.md`, `CLAUDE.md`, a `SKILL.md`, any
hidden file or folder such as `.github/`) or a `checks.full` path runs every test, on its
own or beside code.
Without `[checks]`, such a file alone is not a documents-only change either: `devloop
changes` answers "everything", by the same rule (decision 0020, 5 December 2026).

## Any doubt runs everything

The scope is `full`, with the reason, when:

- the event is not a pull request, the head is not a merge ref, or git fails;
- the rules are not the base's (a base with no `devloop.toml`);
- a module is added, removed or renamed;
- a control file changes: any hidden file or folder in any folder (a name that starts
  with a dot, such as `.github/`, `.coveragerc`, `.flake8` or `.vscode/settings.json`),
  `devloop.toml`, any `conftest.py`, `pyproject.toml`, `setup.py`, `setup.cfg`, a `*.ini`
  the tools read, any settings file pytest reads (`pytest.ini`, `.pytest.ini`,
  `pytest.toml`, `.pytest.toml`, `tox.ini`), a lock file, requirements or constraints, or
  a path in `checks.full`. Every file the merge gate's built-in rules call a control file
  is in this list, whatever `docs.files` says: selection asks the gate's rule. Two kinds
  of control file to the gate are not: the globs a project adds with `gate.control`, and
  the files devloop adds from the project's settings (the skills folders and the folders
  skills are rendered to, the lenses and council folders, the lessons seed and page and
  the file the lessons' rules go in, and the review's feedback and patterns files). Name
  those in `checks.full` to run everything when they change;
- a path is not a document, a test file or a module the graph knows (data files,
  templates, scripts);
- a file cannot be read or parsed, or a module is in two places;
- a changed module is imported by no test: it may be reached another way;
- a file pytest would collect matches no `checks.tests` glob, or pytest is set to
  collect doctests;
- nothing would be selected, or everything would.

One layout doubts on every change, a known over-selection: two folders in
`checks.test_paths` with no `__init__.py` (say `tests` and `integration`), each with a
`conftest.py` at its top. pytest loads both, but to the graph both are the module
`conftest`, a module in two places, so every test runs. Give each folder an
`__init__.py`, or put both under one test root (`tests/unit`, `tests/integration`), and
selection works.

## What the markers do not catch

The signs that a test reaches code past its imports are read from the code as written.
These are not seen, so a test that reaches code only this way can be deselected; give
such a test to `checks.always`:

- a path built from parts (`Path("src") / "p" / "b.py"`) rather than written whole;
- a package walked at run time (`pkgutil.walk_packages`, `importlib.resources` reading a
  module's text);
- `os` under another name, by a string or a mapping (`getattr(o, "system")`,
  `vars(os)["system"]`);
- a module name built at run time (`"p." + name`) and imported or patched by it;
- a `pytest.ini` (or other settings file) below the root that turns on doctests;
- tests collected by a hook of a plugin, rather than a `conftest.py` here.

These are one kind of limit, named here as a limit rather than chased case by case:
Python and pytest can load code in ways a static import graph cannot fully see. Some
ways are read (a star import whose `__all__` is a literal list, the `__init__.py` files
pytest loads for a test in a package, `exec()`, `eval()` and `compile()` called by name);
some run everything (pytest's `python_files`, doctests set at the root, a `conftest.py`
that defines `pytest_collect_file` or `pytest_collect_directory`, a star import whose
`__all__` is not a literal list or of a package beside a test, a `pytest_plugins` bound
any way but a literal assignment); the rest are not seen. With a test root at `.`
(`test_paths = ["."]`), any file may be a test helper, so every file gets a test's
checks. That is why the full run before
merge exists: a selection can miss a test, and the full run never does (decision 0020).

In dev-loop itself every change selects every test: `tests/conftest.py` starts `git`
through `subprocess`, and every test reaches it, so every test always runs. That is the
rule working, not a fault: the selector cannot tell that the process is `git` and not
the project's own code.

## The full run

[`full-checks.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/full-checks.yml)
runs every check once on a pull request's head merged with the default branch (GitHub's
test merge). Call it from a workflow on the default branch that runs only on
`workflow_dispatch` (the snippet is at the top of the file; dev-loop's own is
`pr-full-checks.yml`). The merge gate starts it once the reviews are done
([below](#the-merge-gate-and-the-full-run)); a maintainer can too. Starting it on the default branch means the default
branch's copy of the workflow decides what runs and with which permissions; the pull
request decides the code under test.

Its run name is `Full checks: PR <n> at <head> tree <tree>`, so a run says what it
tested. Three jobs:

| Job | Token | Checkout | Does |
|---|---|---|---|
| `bind` | `contents: read`, `pull-requests: read` | none | checks the inputs are a number and commit ids, and that the pull request is open, from a branch here, into the default branch, still at `head`, with `merge` its current test merge and `tree` that merge's tree |
| `test` | `contents: read` | the test merge | runs your commands, with no secret and no OIDC token; it restores and saves no cache |
| `report` | `statuses: write`, `pull-requests: read`, `actions: read` | none | posts `Full checks` on the head |

`Full checks` is success only when `bind` and `test` both passed. A run whose head or
test merge has moved posts nothing, and so does one when a newer run for the same head
and test merge exists, whatever its own jobs did: the newer run reports. A job cancelled or timed out otherwise is a
failure. The status is for people. Any workflow
in the repository can post a status of that name, so the merge gate will judge the run
itself, never the status alone.

The concurrency group is per pull request and head: a second dispatch for the same head
replaces the first, and a dispatch for another head cannot cancel this one.

**Caches.** The run is on the default branch, so it shares the default branch's cache
scope. The `test` job restores and saves none, and its cache credential is blanked in its
environment, but code with the runner's own rights can still reach the cache service and
write an entry there. So no job that a cache could mislead should restore one from the
default branch's scope: dev-loop's own CI restores and saves none.

## The merge gate and the full run

Set `[gate] full_workflow` to the caller's file name and call
[`gate-full.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate-full.yml)
in place of `gate.yml` (its gate job is `gate.yml`'s, word for word, with `actions: read`
added to read runs). In the strict lane, once every other review has passed, the gate:

1. waits while GitHub has no test merge for the head (`mergeable` not yet known, or a
   test merge of an older head), and fails a pull request that conflicts with the
   default branch, or whose head is a fork's (a maintainer re-opens it from a branch
   here);
2. reads the newest runs of the full-checks workflow and trusts one only when it ran
   that file, was started by `workflow_dispatch` from the default branch, at a commit the
   default branch contains, and its name says this pull request, this head and the tree
   of the current test merge. It never reads a `Full checks` status. A comparison with
   the default branch, a test merge's date or a run's creation time that GitHub does not
   give in its usual form is "could not check", never "not on the default branch" and
   never a run counted or left out;
3. passes on a trusted run that passed; waits on one still running; fails on one that
   failed, timed out or was cancelled (a person re-runs its failed jobs, so a flaky test
   stays visible); and otherwise asks for a run, which a job holding only
   `actions: write` and `pull-requests: read` starts on the default branch. A start
   whose head or test merge has moved since the gate asked starts nothing, so it cannot
   cancel the current run; the gate run for the new head, or the refresh after the
   default branch moved, starts that one. Starts for one pull request go one at
   a time, and each first looks for an unfinished run of the same name, so two gate runs
   that both asked start one run. A start that fails posts a failure on the head (re-run
   the gate), never leaves it waiting. It posts that failure only while the gate's newest
   status on the head is its own run's, and the refresh starts the gate again on such a
   failure. A run whose `bind` job failed (the pull request had
   moved on) is not counted; after two such runs the gate fails and says so.

A push gives a new head, and a move of the default branch a new test-merge tree, so an
earlier run stops counting. The full run starts the gate again when it has reported:
[`gate-wake.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate-wake.yml),
the last job of the full-checks caller (the snippet in `full-checks.yml`), is the one job
there that holds `actions: write`, so a caller without the gate grants none. And
[`gate-refresh.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate-refresh.yml),
on each push to the default branch, starts the gate again for every open pull request
whose gate is a strict-lane success or waits only on full checks; run it on a schedule
too, where it starts the gate again only for those that wait, so a gate left waiting for
GitHub's test merge is judged again. Each refresh reads the open pull requests and each
one's combined status (the newest status of each name, every page). The cost, as the
design reads it: one full run per ready pull request each time the default branch's tree
changes under it, and none for a stacked merge that keeps the tree. A push refresh that
fails fails its run: re-run it, since the schedule does not look at a success again.

**An accepted limit.** Between a merge and the refresh there is a short window in which
a pull request can merge on its earlier result: with `strict` off in branch protection
nothing stops it. The owner accepted it until the merge queue at the org move closes it
(decision 0020); `strict` on would close it too.

**A limit not yet decided.** GitHub recomputes a pull request's test merge in its own
time, and it can lag the default branch by hours. The gate checks that the test merge
merges this head, but not that its other parent is the default branch's tip now, so a
full run can test the head against an older default branch. The owner has not decided
this yet; the merge queue at the org move would close it.

**Which copy of the workflow.** The gate compares the caller's file (`full_workflow`) at
the run's commit with the default branch's copy. A caller that calls a shared
`full-checks.yml` by a full commit, as adopters do, pins that file too. dev-loop's own
caller calls `./.github/workflows/full-checks.yml`, which is read at the run's commit, so
there an older `full-checks.yml` under an unchanged caller would still count; a run from
an older commit needs a dispatch on another ref than the default branch, which GitHub
has not been seen to allow by that name.

**Judged by its jobs.** The gate judges a run by its `bind` and `test` jobs, not by the
run's own ending: the job that wakes the gate runs last, inside the same run, so the gate
it starts can see the run still in progress, and a failing wake must not fail a run whose
tests passed. GitHub names a called workflow's job `<caller job> / <job>`: the caller's
job name is the project's own, and the last part must be exactly `Bind the run to the
pull request` or `Every check`, so `full / Not Every check` is neither.

The gate's caller for these starts runs on `workflow_dispatch` with a `pr` input:

```yaml
name: "Merge gate (started)"
on:
  workflow_dispatch:
    inputs: { pr: { required: true, type: string } }
permissions: {}
jobs:
  gate:
    uses: Jon-275/dev-loop/.github/workflows/gate-full.yml@<sha>
    permissions: { actions: write, checks: read, contents: read, pull-requests: read, statuses: write }
    with: { devloop: "git+https://github.com/Jon-275/dev-loop@<sha>", pr: "${{ inputs.pr }}" }
```

**Proven on GitHub.** A `workflow_dispatch` sent with the Actions token starts a run:
on 3 December 2026 a probe job (run 47232308906) sent one, and it started run
47232329204, event `workflow_dispatch`, started by `github-actions[bot]`. The probe ran
on a branch ref, not the default branch; the gate dispatches on the default branch by
the same call.

**Required statuses.** Requiring `Full checks` directly, beside `Merge gate`, proves
nothing on its own: any workflow in the repository can post a status of that name. The
gate's check of the run is what counts, so make it required only once the gate checks
full runs (decision 0020).
