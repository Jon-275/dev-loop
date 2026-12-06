# 0011: A head's checks stand only for a base they ran against

Status: accepted, 2026-12-01.

## Decision

When a pull request's base changes and its head does not, its checks are not run again.
They still count when the new base contains the base they ran against and no file the
pull request changes was changed between the two. Otherwise the head needs a push. A
status, `Base check`, says which.

The owner accepted, on 1 December 2026, the design put to them with four costs named
("Build the Base check design as described?", answered "Yes, build it"):

1. the rule above, in place of running everything again on each change of base;
2. a push, and so one model review, after a retarget to a base that does not contain
   the old one, which includes every stack step after a squash merge;
3. a new required status on `main`, after a trial in which it only reports;
4. pull requests open when it is first required are pending until pushed.

Requiring the status is a later change to branch protection, and is the owner's.

On 2 December 2026 the owner was shown the one case the rule cannot see and three ways
to treat it (close it in code, accept it with a ruleset, or keep the status as
information only), and answered "Accept with ruleset". The case: a base branch
force-pushed, or deleted and made again, before a run has read its tip for an event,
to a commit that still contains the recorded base commit. It is accepted, not closed in
code. A project that requires the status forbids force-pushes and deletions, with a
ruleset, on every branch a pull request may have as its base.

On 5 December 2026 the owner was asked "Accept that Base check stays failing until a new push when the digest can't be made?" and answered "Accept it". When a run that could not check cannot compute the digest of what it read, it posts the failure that only a new head clears, in place of a bare failure that forgets the base or posting nothing.

## Why

Checks cannot be run again against a new base without a new head: a run started by the
edit tests the old merge (seen on dev-loop on three pull requests), a re-run uses the
first run's commit, and a job skipped on some events reports success. Until the status
is required, a pull request can still be moved to a base where a check is lighter, pass
there, and be moved back with the pass standing.

## How to apply

The decision is the section above. What follows is how the code keeps it: the author's
choices, checked by the council, which can change without a new decision.

- The record and the rules: `devloop.base_record`, `devloop.base_check`. A base a check
  ran against is kept as a mark on the commit until it is settled, so a failed read or
  a late job does not forget it.
- The workflow: `base.yml`, one job, runs for one pull request queued so that none
  overlaps and up to 100 wait their turn.
- Not covered, and said in `docs/base-check.md`: a base that grows with no event; a base
  branch force-pushed before its tip was read for an event; a run that never started;
  two pull requests on one head; anyone who can write statuses.
- A check ran against one of two commits: the base commit GitHub records (the checks
  that read files) or the base branch's tip (the tests). Both are settled into the
  record, and the status is judged against the branch's tip as it is now. A trial on
  2 December 2026 showed the two can differ.
- The fallback of a run that could not check: `base.yml` checks the digest it makes,
  and with none posts "cannot stand for one another" (said in `docs/base-check.md`).
- Before the status is required, the merge gate must read it for its own pull request
  and fail when the base job did not succeed.
- Before the status is required, the ruleset above is in place (`docs/base-check.md`,
  "Before you require it"). Whoever may bypass that ruleset, and repository
  administrators (who can rename a branch and change the ruleset), are trusted not to
  use the case. Closing the case in code is not owed.

## Scope

Every project that calls `base.yml`. A project that does not is unaffected.
