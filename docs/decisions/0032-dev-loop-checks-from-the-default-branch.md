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

Later that day the owner was asked:

> How should the remaining gap be closed?

The owner answered:

> Merge gate verifies (Recommended)

The option said:

> A follow-up PR: dev-loop's required Merge gate checks that each of the three checks came from the trusted workflow file on pull_request_target, and fails otherwise. Works now, in your user-owned repo.

Then the owner was asked:

> (1) 'Merge gate' is not a required check on main today, so the new verification would protect nothing unless it's required. (2) The gate itself can be faked the same way by anyone with push access: a PR can post a 'Merge gate' status from its own workflow. Fully closing that needs a dedicated GitHub App that alone posts the gate, plus branch protection tied to that App. Only you and agents acting as you have push access today. What should I do?

The owner answered:

> Require gate, trust pushers (Recommended)

The option said:

> Build the verification, make 'Merge gate' required, and record in decision 0032 that people with push access are trusted; a dedicated App waits for the org move at public launch.

So in dev-loop's own repository the changes, changelog and size checks run on
`pull_request_target`, from the default branch's workflow and a devloop installed from
the default branch. They read the pull request only as git objects; they never check
out, install, import or run it. `Changes from base`, `Changelog from base` and
`PR size` become required checks of `main`.

What this closes: the pull request's own code no longer runs or judges these three
checks. A pull request that adds its own workflow with a job of the same name gets a
check run from the same GitHub Actions app, which branch protection cannot tell apart.
The three checks are only as trusted as the workflows a pull request can add, so the
merge gate checks where they came from, and `Merge gate` becomes a required check of
`main` too.

**Trust boundary.** People with push access are trusted. A same-repository writer can
post `Merge gate` (and `Review labels`) with the Actions token, and nothing here stops
that ([statuses any workflow can post](../security.md#statuses-any-workflow-can-post)).
A dedicated GitHub App that alone posts the gate, with branch protection bound to it,
waits for the move to the organisation at public launch.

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
- The merge gate's origin rule: `devloop.toml` binds the three checks to their files
  (`gate.checks` with `workflow` and `title`). A check run of one of these names counts
  only when it is the Actions app's (15368) on the head, and its check suite is exactly
  one workflow run of that file, started by `pull_request_target`, on the head, whose
  `run-name` is `<title> #<number>` for this pull request, and whose every called
  workflow (at least one) is `refs/heads/<default>`. Such a run whose `run-name` names
  another pull request (anyone can open one on the same head, into any branch) is left
  aside: it neither passes nor fails this one. Any other check run of the name, from
  any app, fails the gate in both lanes; only the newest trusted run's success passes. Both workflows end with a `gate` job that calls `gate-bound.yml` (`gate.yml` word for word with `actions: read`, so the gate can
  list the workflow runs; all four of dev-loop's gate callers use it, and adopters keep
  `gate.yml` with no actions scope): it wakes the gate
  once the checks end, and its call is the ref the rule reads.
- The threat model, each part with its test, is in the
  [security model](../security.md#in-dev-loop-the-pull-requests-code-does-not-run-these-checks).

The required checks change by hand, in this order, so the changelog gate is never
required zero times and no pull request waits for a check that cannot run.

Done on 6 December 2026:

1. The repository's Actions policy allows both workflow files for
   `pull_request_target`; GitHub does not start them otherwise. `devloop doctor --repo`
   reports it as `pull_request_target_allowed`.
2. The change merged (#289). `ci.yml` still runs changes and changelog inside
   `hygiene / devloop doctor`, so the gate is never missing.
3. With the owner's yes, `Changes from base`, `Changelog from base` and `PR size` became
   required status checks of `main`, each bound to GitHub Actions (`app_id` 15368),
   beside the five already there (`check`, `hygiene / devloop doctor`,
   `Gemini review`, `Council review`, `Review labels`).
4. The follow-up merged (#291): `ci.yml`'s `hygiene` job now runs only
   `devloop doctor --check` and has no outputs. Open pull requests not pushed since #289
   merged lack the new checks until a push, or a close and reopen.

Still to do:

5. Merge the merge gate's origin rule. Then confirm, on an open pull request's head,
   that the three checks reported success
   (`gh api repos/Jon-275/dev-loop/commits/<head>/check-runs`) and that the trailing
   `gate` job of their workflows wrote a `Merge gate` success
   (`gh api repos/Jon-275/dev-loop/commits/<head>/statuses`).
6. With the owner's yes, add `Merge gate` to `main`'s required status checks by hand,
   bound to GitHub Actions (`app_id` 15368), keeping the eight there. Until then the
   origin rule protects nothing: branch protection does not read the gate.
   Open pull requests whose heads were checked by the older `pull_request` copies of
   the three checks fail the gate until they are pushed again.

Rollback, in this order so a changelog gate is required at every point: first remove
`Merge gate` from the required checks and revert the origin rule; then revert the
step 4 follow-up, which puts the changes and changelog steps back in `hygiene`; then
remove the three contexts; then revert the change.

## Scope

It covers dev-loop's own repository only. The origin rule closes fake check runs from a
fork's author once `Merge gate` is required; it does not cover people with push access,
who are trusted. Adopters keep calling `pr-size.yml`,
`pr-validation.yml` and `pr-hygiene.yml` on `pull_request`, unchanged; there the
workflow is the pull request's copy, as the [security model](../security.md) says.

## Date and source

6 December 2026, the owner's answers in the remediation session.
