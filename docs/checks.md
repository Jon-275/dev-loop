# Quick and full checks

A push to a pull request does not need every test to tell its author something useful,
but a merge needs every test to have passed on exactly what merges. devloop splits the
two:

- **Quick checks**, on every push: static checks, and the tests the change can reach,
  read from the module import graph. Any doubt runs every test.
- **Full checks**, once on the exact head when the reviews are done: every test, and
  coverage and the time budget where the project's own command measures them. This is
  the merge evidence. (The full run and the merge gate's part in it are described when
  they ship.)

Test selection never decides a merge: a wrong selection costs time, never correctness.

## Turning selection on

Add `[checks]` to `devloop.toml` ([configuration](configuration.md#checks)):

```toml
[checks]
sources = ["src"]        # the folders that hold your packages
test_paths = ["tests"]   # where the tests import helpers from (pytest's pythonpath)
```

Without the table, `devloop changes` answers as before: documents only, or everything.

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
document that is also a control file (`AGENTS.md`, `CLAUDE.md`, a `SKILL.md`, anything
under `.github/`) or a `checks.full` path runs every test, on its own or beside code.
Without `[checks]`, `devloop changes` answers as it always has: such a document alone is
a documents-only change.

## Any doubt runs everything

The scope is `full`, with the reason, when:

- the event is not a pull request, the head is not a merge ref, or git fails;
- the rules are not the base's (a base with no `devloop.toml`);
- a module is added, removed or renamed;
- a control file changes: `devloop.toml`, anything under `.github/`, any `conftest.py`,
  `pyproject.toml`, `setup.py`, `setup.cfg`, a `*.ini` the tools read, a lock file,
  requirements or constraints, or a path in `checks.full`;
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
