# 0032: dev-loop's own checks are judged by the default branch

Status: accepted, 2026-12-06.

## Decision

On 6 December 2026 the owner was asked:

> In dev-loop's own repo, a PR's changes and changelog checks run from the PR's own code, so a PR could edit them to pass. Moving them to a base-installed devloop narrows this, but a PR can still edit ci.yml itself. Fully closing it means running those checks on pull_request_target and changing main's required checks (the 'hygiene / devloop doctor' check would split). Do that too?

The owner answered:

> Close it fully (Recommended)

On the same day the owner was asked:

> Should 'PR size' become a required check (added in the same branch-protection change as the two new changes/changelog checks)?

The owner answered:

> Make it required (Recommended)

So in dev-loop's own repository the changes, changelog and size checks run on
`pull_request_target`, from the default branch's workflow and a devloop installed from
the default branch. They read the pull request only as git objects; they never check
out, install, import or run it. `Changes from base`, `Changelog from base` and
`PR size` become required checks of `main`.

What this closes: the pull request's own code no longer runs or judges these three
checks. What it does not close: a pull request that adds its own `pull_request`
workflow with a job of the same name gets a check run from the same GitHub Actions
app, which GitHub cannot tell apart, so it can fake a pass. The checks are only as
trusted as the workflows a pull request can add
([statuses any workflow can post](../security.md#statuses-any-workflow-can-post)).

## Why

The owner gave no reason with either answer. The reasons put to the owner: on
`pull_request` a pull request runs its own copy of the workflow and of devloop, so it
could edit the check that judges it; on `pull_request_target` both come from the
default branch. `PR size` fails closed on every doubt
([decision 0030](0030-size-fails-closed-on-git.md)), so as a required check it never
passes a pull request nobody measured.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- `repository-pr-checks.yml` (`Changes from base`, `Changelog from base`) and
  `repository-pr-size.yml` (`PR size`) fetch `refs/pull/N/merge` into
  `refs/devloop/pr` and run devloop from the default branch with `--merge`.
- `--merge REV` reads `REV^1..REV` and every file through `git diff`, `ls-tree` and
  `cat-file`, never the working tree. A merge whose second parent is not the payload's
  `pull_request.head.sha`, or a payload that is missing or cannot be read, is not
  judged: all three exit 3, and `changes` also answers `code=true`.
  `changes --merge` with a `[checks]` table is not judged too: the test selection
  reads the working tree (dev-loop has no `[checks]`).
- `Changes from base` judges only that its answer could be given: the base's rules and
  the merge were read. No job reads its `code` output.
- The threat model, each part with its test, is in the
  [security model](../security.md#in-dev-loop-the-pull-requests-code-does-not-run-these-checks).

The required checks change by hand after the merge, in this order, so the changelog
gate is never required zero times and no pull request waits for a check that cannot
run:

1. Allow both workflow files in the repository's Actions policy for
   `pull_request_target` (today it names only the three trusted callers); GitHub does
   not start them otherwise. `devloop doctor --repo` reports it as
   `pull_request_target_allowed`.
2. Merge the change. `ci.yml` still runs changes and changelog inside
   `hygiene / devloop doctor`, so the gate is never missing.
3. Confirm that `Changes from base`, `Changelog from base` and `PR size` reported
   success on an open pull request's head
   (`gh api repos/Jon-275/dev-loop/commits/<head>/check-runs`).
4. With the owner's yes, add the three contexts to `main`'s required status checks,
   keeping the five there (`check`, `hygiene / devloop doctor`, `Gemini review`,
   `Council review`, `Review labels`), each bound to GitHub Actions (`app_id` 15368).
5. Merge the follow-up that leaves only `devloop doctor --check` in `ci.yml`'s
   `hygiene` job. Open pull requests not pushed since step 2 lack the new checks until
   a push, or a close and reopen.
   Done: `ci.yml`'s `hygiene` job now runs only `devloop doctor --check` and has no
   outputs.

Rollback, in this order so a changelog gate is required at every point: first revert
the step 5 follow-up, which puts the changes and changelog steps back in `hygiene`;
then remove the three contexts; then revert the change.

## Scope

It covers dev-loop's own repository only. Adopters keep calling `pr-size.yml`,
`pr-validation.yml` and `pr-hygiene.yml` on `pull_request`, unchanged; there the
workflow is the pull request's copy, as the [security model](../security.md) says.

## Date and source

6 December 2026, the owner's answers in the remediation session.
