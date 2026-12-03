# 0020: Quick checks on every push, full checks once before merge

Status: accepted, 2026-12-03.

## Decision

On 3 December 2026 the owner was asked whether to build the design for quick checks on
every push and full checks once before merge, and answered: "Yes, build it now
(Recommended)".

The design the owner approved, as the brief that put the question lists it:

- Every pull request push runs `Quick checks`: static checks, plus tests selected by the
  module import graph. Any doubt runs everything. The rules are read from the base
  commit. Deselected tests are counted with reasons. Coverage and the time budget are
  judged on full runs only.
- `Full checks` runs once on the exact head when reviews are complete. The merge gate
  starts it through `workflow_dispatch` on the default branch, using the Actions token.
  Test jobs are read-only, with no secrets and no cache. The gate verifies the run's
  provenance (workflow, event, a commit on the default branch, and the head and
  test-merge tree in the run name) and does not trust the status alone. A push or a
  move of the default branch makes the result stale; a gate refresh on a push to the
  default branch dispatches again.
- The required statuses are `Quick checks`, `Full checks` and `Merge gate`. `Full
  checks` is required directly and also verified by the gate.
- No GitHub merge queue for now, with a `merge_group` path kept in mind for later.
- The configuration table is `[checks]`, not "tiers": that name is the council's risk
  tiers.

## Why

The owner gave no reason with the answer. The reasons the design gives:

- Most pushes change a small part of the code, and a review round is held up by checks
  that cannot fail for that change. Running the reachable tests on each push gives the
  author an answer sooner.
- A merge needs every test to have passed on exactly what merges. One full run on the
  head and its test merge gives that, and a wrong selection then costs time, never
  correctness.
- A run started on the default branch takes its workflow, permissions and caching from
  the default branch, so a pull request decides only the code under test.

## How to apply

The decision is the section above. What follows is how the code keeps it, and can
change without a new decision.

- `[checks]` turns selection on (`docs/configuration.md`); without it `devloop changes`
  answers as before. `devloop changes` writes the scope, its reason and the counts, and
  names every selected and deselected test file (`docs/checks.md`).
- Test files that start a process, import by name or read files beside them always run,
  named with the reason: the import graph cannot see what they reach.
- `full-checks.yml` binds a run to the pull request's current head and test merge, runs
  the tests with `contents: read` only, and posts `Full checks` from a job with no
  checkout. A cancelled or stale run posts nothing.
- `devloop ci-time` shows whether a project's CI time is mostly waiting for runners or
  running tests, so a project can see whether selection pays before it turns it on.
- Required statuses are a repository setting: the owner changes them, once the gate
  dispatches and verifies full runs.

## Scope

How dev-loop and the projects that use it run tests on pull requests: `devloop changes`,
`[checks]`, `full-checks.yml` and the merge gate's full-run requirement. It does not set
any project's required statuses, and it does not cover a GitHub merge queue.

## Date and source

3 December 2026: the owner's answer to the question that put this design, relayed in
the brief for the `ci-tiers` work.
