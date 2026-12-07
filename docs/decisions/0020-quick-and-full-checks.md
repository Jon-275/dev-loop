# 0020: Quick checks on every push, full checks once before merge

Status: accepted, 2026-12-03.

## Decision

On 3 December 2026 the owner was asked whether to build a design for quick checks on
every push and full checks once before merge, and answered: "Yes, build it now
(Recommended)". The design had five points:

1. `Quick checks` on every pull request push, with test selection.
2. `Full checks` once per head, dispatched by the merge gate, which verifies the run's
   provenance.
3. The required statuses are `Quick checks`, `Full checks` and `Merge gate`.
4. No GitHub merge queue for now.
5. The configuration table is `[checks]`.

Later the same day the owner answered four questions that arose while building it:

- Whether dev-loop's own CI should fold the changelog check into the required
  `hygiene / devloop doctor` job, so an invalid fragment blocks the merge: "Fold it in
  (Recommended)".
  Since [decision 0032](0032-dev-loop-checks-from-the-default-branch.md) the changelog
  check runs from the default branch as its own required check, `Changelog from base`,
  and that job runs only `devloop doctor --check`.
- Whether the shared council caller template for every project should skip drafts and
  edits that keep the base, as dev-loop's own caller does: "Yes, separate PR
  (Recommended)".
- What to do about the Reflection reviewer still presented in the documents: "Keep
  provider, stop presenting it (Recommended)" (decision 0021, recorded in a pull request
  of its own).
- What to do about the replay naming a private project: "Make replay generic
  (Recommended)" (decision 0022).

Then the owner answered two more:

- Whether to accept the window, with `strict` off, in which a pull request can merge on
  its earlier full run between a merge to the default branch and the refresh: "Accept as
  limit (Recommended)". The option read: "Record in 0020 that the window is accepted
  until the merge queue at the org move closes it."
- When to turn the full run on for dev-loop itself: "Follow-up PR after test
  (Recommended)". The option read: "Once the stack merges, one follow-up PR after a
  first manual dispatch on a real PR; the required-status swap still waits for your go."

On 5 December 2026 the owner was asked:

> Should projects without [checks] also run everything when a hidden settings file changes?

and answered:

> Yes, separate PR

Then the owner was asked:

> Without [checks], should every file the merge gate calls a control file (AGENTS.md, CLAUDE.md, pyproject.toml, mkdocs.yml, lock files) also run all checks, not only hidden settings files? With the default docs glob (*.md), a PR that only edits AGENTS.md or CLAUDE.md would then run every check.

and answered:

> All control files

## Why

The owner gave no reason with the answers. The reasons the design gives:

- Most pushes change a small part of the code, and a review round is held up by checks
  that cannot fail for that change. Running the reachable tests on each push gives the
  author an answer sooner.
- A merge needs every test to have passed on exactly what merges. One full run on the
  head and its test merge gives that, and a wrong selection then costs time, never
  correctness.
- A run started on the default branch takes its workflow and permissions from the
  default branch. The pull request decides the code under test, and that code can still
  write the default branch's cache through the runner's own credential.

## How to apply

The decision is the section above. What follows is the design's, and how the code
keeps it; it can change without a new decision.

- Selection is by the module import graph, with the rules read from the base commit.
  Any doubt runs everything. Every deselected test file is counted and named with its
  reason. Coverage and the time budget are judged on full runs only.
- `[checks]` turns selection on (`docs/configuration.md`); without it `devloop changes`
  answers documents only, or everything, as before, except for control files (the answer
  of 5 December 2026). Test files that start a process, import by name, read files beside
  them or import no module of the project always run, named with the reason.
- `full-checks.yml` binds a run to the pull request's current head and test merge, runs
  the tests with `contents: read` only, no secret and no OIDC token, and restores and
  saves no cache; it posts `Full checks` from a job with no checkout. A run whose head or
  test merge has moved posts nothing; a job cancelled or timed out otherwise fails.
- The merge gate dispatches the run with the Actions token, and trusts a run only by its
  provenance: the workflow file, the `workflow_dispatch` event, a commit on the default
  branch, and the head and test-merge tree in its run name. It never trusts a `Full
  checks` status, which any workflow in the repository can post. A push or a move of the
  default branch makes a result stale. A dispatch sent with the Actions token was seen to
  start a run on 3 December 2026: run 47232308906 sent it and run 47232329204 started,
  by `github-actions[bot]`, on a branch ref rather than the default branch.
- Requiring `Full checks` directly, beside `Merge gate`, proves nothing on its own: the
  gate's check of the run's provenance is what counts. The status becomes required only
  once the gate checks full runs.
- A `merge_group` path is kept in mind for when a merge queue is used.
- `devloop ci-time` shows whether a project's CI time is mostly waiting for runners or
  running tests, so a project can see whether selection pays before it turns it on.
- Required statuses are a repository setting: the owner changes them.
- The window after a move of the default branch is a known limit, not a fault to fix
  here: it stays until a merge queue replaces the gate's refresh. Docs name it as an
  accepted limit (`docs/checks.md`).
- dev-loop's own wiring (`gate.full_workflow`, `gate-full.yml` callers, a gate-run and a
  refresh caller, a `gate-wake.yml` job in `pr-full-checks.yml`) is a separate pull request
  after this work merges and after one manual dispatch on a real pull request. Making
  `Full checks` or the new gate required waits for the owner.

- The answer of 5 December 2026 is kept by one rule shared with the merge gate:
  `changes.is_document` returns false for every path the gate's built-in rules
  (`gate.rules.is_control`) call a control file, as test selection does. That covers a
  hidden file or folder in any folder, `.github/` in any case, and also the control files
  that are not hidden (`AGENTS.md`, `CLAUDE.md`, a `SKILL.md`, `CODEOWNERS`,
  `pyproject.toml`, `mkdocs.yml`, a lock file and the rest of the gate's list). The owner
  chose that wider set in the second answer of 5 December 2026 ("All control files").

## Scope

How dev-loop and the projects that use it run tests on pull requests: `devloop changes`,
`[checks]`, `full-checks.yml` and the merge gate's full-run requirement, and the eight
later answers above. It does not set any project's required statuses, and it does not
cover a GitHub merge queue.

## Date and source

3 December 2026: the owner's answers, relayed in the brief for the `ci-tiers` work and
in later messages during it. 5 December 2026: the two answers on control files without
`[checks]`, relayed in the brief for the `changes-hidden-control-files` work.
