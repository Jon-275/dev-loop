# Base check

`Base check` is a commit status that says whether the checks on a pull request's head
still count after its base changed. Add it when pull requests change base, as stacked
pull requests do when their parent merges.

## Why it exists

The tests run on the merge of the head into the base. The file list, the size count, the
model review's diff and the merge gate's lane come from the files between the head and
the merge base. When the base changes and the head does not, none of these runs again
against the new base: a run started by the edit tests the old merge, and a re-run uses
the first run's commit ([rule 11](status-checks.md#11-facts-about-events-and-calls)).

So `Base check` records what the checks ran against and fails when the new base does not
cover it. A push, or "Update branch", makes a new head, and every check runs again.

## What it says

| State | Text | What to do |
|---|---|---|
| success | `this head's checks ran against a base the current base contains` | nothing |
| failure | `the base no longer contains the one this head was checked against: push` | push, or update the branch, or move the base back |
| failure | `the new base changed files this pull request changes: update the branch` | update the branch |
| failure | `too many files to compare the old base with the new: update the branch` | update the branch |
| failure | `checks ran against bases that cannot stand for one another: update the branch` | update the branch or push: only a new head clears it |
| failure | `could not settle a base this head's checks ran against: re-run the job` | re-run the job of the event that failed, or push (see below) |
| failure | `Base check could not check this head; see the run` | re-run the job ([could not check](status-checks.md#3-could-not-check-is-a-failure)) |
| pending | `no record of the base this head's checks ran against: push to it` | push; expected on a pull request opened before the workflow existed, or after a push whose run failed or was cancelled (re-running that run also clears it) |

Every text ends with a record or a mark in brackets:

- `[#<number> tip <commit>]` is the record: the newest base every check on this head ran
  against. Forty zeros means no base can stand for all of them.
- `[#<number> ran <commit>]` is a mark: a base a check ran against that the record does
  not take in yet. The next run compares it with the record.
- `[#<number> at <digest>]` is a mark for an event whose run could not say which tip its
  tests merged into. A later run that knows that event's base commit and branch reads the
  tip and takes it in.
- `[#<number> none <forty zeros>]` names only the pull request, on the two texts that
  have no base to give (could not check, no record). The merge gate reads a status for
  its own pull request only, so another pull request's on the same head neither passes
  nor fails this one.

"Could not settle" clears by itself on the next event when the failed event was not a
push and, for an `at` mark, the pull request still has the same base commit and branch.
After a later event that runs a check, the status links to that event's run instead.

`devloop base` exits 0 when it posted or kept a status, or none was due, and 2 when it
cannot start or could not check. On any exit but 0 the workflow posts the failure itself:
the event's mark when a check ran on that event, so a later run can still settle it, and
otherwise `Base check could not check this head; see the run`, with its `none` mark.

## The rule

The status is a success only when both hold:

- the tip of the pull request's base branch contains the recorded base;
- no file the pull request changes was changed between the two merge bases.

A check ran against one of two commits: the checks that read the pull request's files
used the base commit GitHub records, and the tests ran on a merge into the base branch's
tip, which can be later. Both count.

When the merge base stays the same, as when a stacked pull request's parent is merged
with a merge commit, the diff is unchanged and the status passes with no new run. The
tests have then not run with whatever else the new base holds.

A label, a reopen and "ready for review" also run checks. Each such event moves the record
forward when it can. A title or body edit changes nothing: the run posts nothing.

### A base branch deleted while a job waits

When a stacked pull request's parent merges, GitHub deletes the parent's branch and moves
the child to the parent's base. A job of the child's that was still waiting then finds its
base branch gone. It reads GitHub's activity log of that branch and uses the tip the
branch had when it was deleted, but only when the log shows one life of the branch that
only moved forward (one creation, one deletion, no force-push, no gaps, at most 30 tips
and 1,000 moves). After a merge commit the child then passes with no push; after a squash
it needs a push.

| The log | Result |
|---|---|
| Shows one forward life | the deleted tip counts |
| Shows anything else | "cannot stand for one another": push |
| Cannot be read, or does not show the deletion yet | "could not settle": re-run that job once GitHub lists it; if it never does, push |

The job reads the log with the `contents: read` the caller already grants.

## Set it up

Call the shared workflow from a file of its own, on every event that runs a check and on
`edited`, which a change of base sends:

```yaml
on:
  pull_request_target:
    types: [opened, synchronize, reopened, ready_for_review, edited, labeled, unlabeled]
jobs:
  base:
    uses: Jon-275/dev-loop/.github/workflows/base.yml@<tag>
    permissions: { contents: read, pull-requests: read, statuses: write }
    with: { devloop: "git+https://github.com/Jon-275/dev-loop@<tag>" }
```

The workflow and the `devloop` input must be the same release. `devloop doctor` warns
about a caller that leaves out one of the seven events. Runs for one pull request queue
(`queue: max`, up to 100) and none is cancelled.

Do not require the bare status on its own: a run that never started leaves what stood,
so what gates on it must also fail when the job did not succeed. The merge gate does both
with `gate.base_check = true` ([Base check in the gate](gate.md#base-check)): it reads
the status for its own pull request at the default branch's tip, and needs the base
job's newest run to have passed. Call the gate as the caller's last job, as dev-loop's
own caller does, so the gate runs again when the status is posted.

## Before you require it

One case is accepted and not closed in code
([decision 0011](decisions/0011-base-check.md)): a base branch moved back
before its tip was read. A project that requires the status rules it out with a ruleset
that forbids force-pushes and deletions on every branch, since any branch can be a base:

```json
{
  "name": "no force-push or deletion",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~ALL"], "exclude": [] } },
  "rules": [{ "type": "non_fast_forward" }, { "type": "deletion" }]
}
```

The cost: nobody the ruleset binds can rebase or amend a pushed branch, or delete a
branch, and GitHub's automatic deletion of merged branches stops, so someone on the bypass
list deletes them. People on the bypass list and repository administrators are still
trusted not to use the case.

## What it does not cover

- **A base branch that grows with no event on the pull request.** Nothing runs until the
  next event.
- **A base branch moved back before its tip was read**, by a force-push or by deleting and
  making the branch again. An author can do this when the base is their own branch. The
  ruleset above rules it out.
- **The tests against what else the new base holds.** A pass says the pull request's own
  diff is the one the checks read, not that the tests ran on the new merge.
- **GitHub moving a pull request to another base itself.** It has sent `edited` each time
  we looked, but does not document it.
- **A run that never started.** Up to 100 runs wait; GitHub cancels any beyond that, and
  keeps at most 1,000 statuses of one name on a commit.
- **Two pull requests on one head.** Each keeps its own record, but the newest status on
  the commit is the last one's to post.
- **Anyone who can write statuses** can write one that says what it likes.
- **A cost.** After a change to a base that does not contain the old one, including every
  stacked pull request whose parent was squash-merged, the branch needs a push, and so
  one more model review.
