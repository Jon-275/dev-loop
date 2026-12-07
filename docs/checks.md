# Quick and full checks

Quick checks give an author a fast answer on every push; full checks prove that every test
passed on exactly what merges. Use both when running the whole suite on every push costs
real time.

- **Quick checks**, on every push: static checks, and the tests the change can reach,
  read from the module import graph. Any doubt runs every test.
- **Full checks**, once on the exact head when the reviews are done: every test, and
  coverage and the time budget where your command measures them. This is the merge
  evidence ([the full run](#the-full-run)).

Test selection never decides a merge while the merge gate needs the full run
(`gate.full_workflow` set, with `gate-full.yml` called): a wrong selection then costs
time, never correctness ([decision 0020](decisions/0020-quick-and-full-checks.md)).
Without it, a required job that ran a selection is the merge evidence, and
`devloop doctor` warns about `[checks]` set without `gate.full_workflow`.

## Turning selection on

Set up the full run first ([below](#the-merge-gate-and-the-full-run)), then add
`[checks]` to `devloop.toml` ([configuration](configuration.md#checks)):

```toml
[checks]
sources = ["src"]        # the folders that hold your packages
test_paths = ["tests"]   # where the tests import helpers from (pytest's pythonpath)
```

Without the table, `devloop changes` answers documents only, or everything.

Before you rely on it, run `devloop ci-time` ([cost model](cost.md#waiting-or-running)).
If most of your CI job time is spent waiting for a runner, fewer, larger jobs save more
than selection.

## What `devloop changes` says

`devloop changes --event "$GITHUB_EVENT_NAME" --config-from HEAD^1`, on the pull
request's merge ref, writes these outputs:

| Output | Meaning |
|---|---|
| `scope` | `docs`, `selected` or `full` |
| `reason` | why, in one line |
| `selected_count`, `total_count` | test files selected, of all test files |
| `code` | `false` only for `docs` |
| `doc_tests` | for `docs`: the tests that read documents |

`--selection FILE` writes the selected test files, one per line. The job summary lists
every selected and deselected file. A partial run says "Coverage and the time budget: not
judged (partial run: N of M test files)" and gives no figure.

Run everything unless the scope is exactly `selected`:

```yaml
- id: scope
  run: devloop changes --event "$GITHUB_EVENT_NAME" --config-from HEAD^1 --selection "$RUNNER_TEMP/selected.txt"
- if: ${{ steps.scope.outputs.scope == 'selected' }}
  run: python -m pytest --no-cov $(cat "$RUNNER_TEMP/selected.txt")
- if: ${{ steps.scope.outputs.scope != 'selected' }}
  run: python -m pytest
```

| Exit | Meaning |
|---|---|
| 0 | the outputs are written |
| 2 | the rules could not be read (the outputs say `full`), or `--local` ran in CI |
| 3 | not judged, with `--merge REV`: the merge could not be read, or a `[checks]` table is set (selection reads the working tree). The outputs say `full`, and the check fails |

Locally, `devloop changes --local --base origin/main` prints the scope of your working
tree and the pytest line to run. It uses your working tree's `devloop.toml`, so it is a
preview.

## How a test is selected

A test file runs when it changed, or when its imports reach a changed module, directly or
through other modules. Every `import` counts, inside a function or under
`TYPE_CHECKING` too, and so do a module's parent packages.

A test file **always runs**, with the reason named, when it or a helper it imports starts
a process (`subprocess`, `runpy`, `os.system`, `sys.executable`), imports by name, reads
files beside it (`__file__`) or uses `pytester`; or when its imports reach a source module
that starts Python or imports by name. `checks.always` adds test files of your own.

When a document changes beside code, the tests that read documents run too.

## Any doubt runs everything

The scope is `full`, with the reason, when:

- the event is not a pull request, the head is not a merge ref, or git fails;
- the rules are not the base's;
- a module is added, removed or renamed;
- a control file changes: every file the [merge gate's built-in rules](gate.md#control-files)
  call one, any `*.ini` the tools read, a lock file, requirements or constraints, or a
  path in `checks.full`. The globs of `gate.control` and the files devloop adds from its
  settings are not in this list: name them in `checks.full`;
- a path is not a document, a test file or a module the graph knows;
- a file cannot be read or parsed, or a module is in two places;
- a changed module is imported by no test;
- a file pytest would collect matches no `checks.tests` glob, or pytest collects
  doctests;
- nothing would be selected, or everything would.

Two test folders in `checks.test_paths` with no `__init__.py`, each with a `conftest.py`,
are both the module `conftest`, so every change runs every test. Give each folder an
`__init__.py`, or put both under one test root.

## What the markers do not catch

A static import graph cannot see every way Python loads code. Give a test that reaches
code only in one of these ways to `checks.always`:

- a path built from parts (`Path("src") / "p" / "b.py"`);
- a package walked at run time (`pkgutil.walk_packages`, `importlib.resources`);
- `os` reached by a string or a mapping (`getattr(o, "system")`);
- a module name built at run time and imported or patched by it;
- a settings file below the root that turns on doctests;
- tests collected by a plugin's hook rather than a `conftest.py` here.

That is why the full run exists: a selection can miss a test, and the full run never does.
In dev-loop itself every change selects every test, because `tests/conftest.py` starts
`git` through `subprocess`.

## The full run

[`full-checks.yml`][full] runs every check once on the pull request's head merged with the
default branch (GitHub's test merge). Call it from a workflow on the default branch that
runs only on `workflow_dispatch`; the caller is at the top of the file. The default
branch's copy decides what runs and with which permissions; the pull request decides the
code under test. Its run name is `Full checks: PR <n> at <head> tree <tree>`.

| Job | Token | Does |
|---|---|---|
| `bind` | `contents: read`, `pull-requests: read` | checks that the pull request is open, from a branch here, into the default branch, still at `head`, with `merge` its current test merge and `tree` that merge's tree |
| `test` | `contents: read` | runs your commands on the test merge, with no secret, no OIDC token and no cache |
| `report` | `statuses: write`, `pull-requests: read`, `actions: read` | posts `Full checks` on the head |

| State | Text | What to do |
|---|---|---|
| success | `Passed on <head> merged with the default branch` | nothing |
| failure | `Failed on <head>: <job> <result>` | re-run the failed jobs, or push a fix |

A run whose head or test merge has moved posts nothing, and so does one with a newer run
for the same head and test merge. The status is for people: any workflow can post a
status of that name, so the gate judges the run itself.

No job that a cache could mislead should restore one from the default branch's scope:
the code under test can write there with the runner's own rights.

## The merge gate and the full run

Set `gate.full_workflow` to the caller's file name and call [`gate-full.yml`][gate-full]
in place of `gate.yml`. Its gate job is `gate.yml`'s with `actions: read` added. In the
strict lane, once every other review has passed, the gate:

1. waits for GitHub's test merge, and fails a pull request that conflicts with the default
   branch or comes from a fork;
2. trusts a full run only when it ran that file, was started by `workflow_dispatch` from
   the default branch at a commit the default branch contains, and its name names this
   pull request, head and test-merge tree;
3. passes on such a run that passed, waits on one still running, and fails on one that
   failed, timed out or was cancelled: a person re-runs its failed jobs, so a flaky test
   stays visible. With none, it starts one. When two runs started for this head and tree
   and none counts (their `bind` failed because the pull request moved on), it fails:
   `full checks did not finish cleanly in 2 runs`.

The gate's status then names `Full checks` among the reviews it waits for or that failed
([the verdict](gate.md#the-verdict)). If the start fails, the head gets `The full run
could not be started; re-run the merge gate`.

A push gives a new head, and a move of the default branch a new test-merge tree, so an
earlier run stops counting. Two workflows start the gate again:

- [`gate-wake.yml`][wake], the last job of the full-checks caller, once the run reports;
- [`gate-refresh.yml`][refresh], on each push to the default branch, for every open pull
  request whose gate is a strict-lane success or waits only on full checks. Run it on a
  schedule too, for gates left waiting on GitHub's test merge. A push refresh that fails
  fails its run: re-run it.

The gate's caller for these runs on `workflow_dispatch`:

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

Do not require `Full checks` beside `Merge gate`: anyone who can run a workflow can post
that status, and the gate's check of the run is what counts.

Two limits stand ([decision 0020](decisions/0020-quick-and-full-checks.md)):

- **Accepted:** between a merge and the refresh, a pull request can merge on its earlier
  result unless branch protection's `strict` setting is on.
- **Not yet decided:** GitHub can recompute a test merge hours after the default branch
  moves, so a full run can test the head against an older default branch.

[full]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/full-checks.yml
[gate-full]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate-full.yml
[wake]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate-wake.yml
[refresh]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate-refresh.yml
