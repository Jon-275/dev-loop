# Base check

`Base check` is a commit status that says whether the checks on a pull request's head
still count after its base changed.

## Why it exists

Most checks on a pull request depend on its base. The tests run on the merge of the
head into the base. The file list, the size count, the model review's diff and the
merge gate's choice of which reviews to wait for all come from the files between the
head and the merge base: the newest commit the head and the base share. When the base
changes and the head does not, none of these can be run again against the new base:

- A run started by the edit tests the old merge. We saw this on dev-loop three times: a
  job started when GitHub moved a pull request to another base checked out "Merge
  <head> into <old base>".
- A re-run uses the commit and ref of the first run.
- A job skipped by a condition reports success, so "run on an edit, skip unless the
  base changed" could turn a failed required check green.

So nothing re-runs. `Base check` records what the checks ran against and fails when the
new base does not cover it. A push, or "Update branch", makes a new head, and every
check then runs again.

## What it says

| Status | Text | What to do |
|---|---|---|
| success | this head's checks ran against a base the current base contains | nothing |
| failure | the base no longer contains the one this head was checked against: push | push, or update the branch; or move the base back |
| failure | the new base changed files this pull request changes: update the branch | update the branch |
| failure | too many files to compare the old base with the new: update the branch | update the branch |
| failure | checks ran against bases that cannot stand for one another: update the branch | update the branch, or push: only a new head clears it |
| failure | could not settle a base this head's checks ran against: re-run the job | re-run the job of the event that failed (also when the activity log of a deleted base branch could not be read or was behind; when the log never shows the deletion, only a push) (after a later event that runs a check, the status links to that event's run instead), or push. The next event settles it by itself when the failed event was not a push and, for an `at` mark, the pull request still has the same base commit and branch |
| failure | Base check could not check this head; see the run | re-run the job |
| pending | no record of the base this head's checks ran against: push to it | push; expected on a pull request that was open before the workflow existed, and after a push whose run failed or was cancelled (re-running that run also clears it) |

Most texts end with `[#<number> tip <commit>]`, the record: the newest base that every
check on this head ran against (forty zeros when no base can stand for all of them).
A check ran against one of two commits: the checks that read the pull request's files
used the base commit GitHub records for it, and the tests ran on a merge into the base
branch's tip, which can be a later commit. Both count.
`[#<number> ran <commit>]` is a mark: a base a check ran against that the record does
not take in yet; the next run compares it with the record. `[#<number> at <digest>]` is
a mark for an event whose run could not say which tip its tests merged into (the
branch could not be read, or the run failed, timed out or was cancelled): a later run
that knows that event's base commit and branch reads the tip and takes it in.
If the workflow cannot compute that digest (a tool on the runner failed), it posts
"cannot stand for one another" instead, which only a new head clears: a failure without
the mark would let a later run settle an older record to a pass.

## The rule

The status is a success only when both hold:

- the tip of the pull request's base branch contains the recorded base (it is the same
  commit, or a later one on the same line of history);
- no file the pull request changes was changed between the two merge bases.

The second half matters. A head that undoes a change lying between two bases gains a
file in its diff when the base moves forward. When the merge base is the same, as it is
when a stacked pull request's parent is merged with a merge commit, nothing in the pull
request's diff has changed and the status passes with no new run of anything. The
tests have then not run with whatever else the new base holds, as on any branch that
is not up to date.

A label, a reopen and "ready for review" also run checks. Each such event says which
two commits its checks ran against (the recorded base commit and the base branch's
tip), and the record moves forward to them when it can. If checks
on one head ran against bases that cannot stand for one another, only a new head clears
it.

### A base branch deleted while a job waits

A stacked pull request's base is its parent's branch. When the parent is merged, GitHub
deletes that branch and moves the child to the parent's base. A job of the child's that
was still waiting then finds its event's base branch gone. It reads GitHub's activity
log of that branch and uses the tip the branch had when it was deleted, but only when the
log shows one life of the branch that only moved forward: one creation, one deletion, no
force-push, every move following the one before it, the event's base commit one of its
tips, and the last tip containing every other. The tests ran on a merge into one of
those tips, so the last tip contains it. After a merge commit the new base contains that
tip and the child passes with no push; after a squash it does not, and the child needs
a push, as on any change of base.

When the log does not show that (the name had an earlier life, a force-push, a gap, a
creation older than the log, more than 30 tips or 1,000 moves), the branch is a base nothing
contains: "cannot stand for one another", which only a new head clears. A failure, never
a pass.

When the log cannot be read, or does not show yet the deletion or a move before it
(GitHub may list them a little after the branch is gone), the run fails with "could not
settle". A re-run of that job, once the log shows them, clears it; no other event's run
does, since after the move to main no run has that base branch. A log that never shows
them (a branch renamed rather than deleted, if GitHub logs no deletion then) fails every
re-run the same way: then only a push clears it.

Once a run has read the branch as gone, its event is answered only from the log, by the
mark that run leaves (a digest of its own, which no pull request's base and branch
give). A branch of that name made again later is another branch: its tip never stands
for that event, and the log then shows two lives, which proves nothing.

The job reads the log with the token's `contents: read`, which the caller already
grants: GitHub lists the activity endpoint under the Contents permission, read.

This trusts GitHub's activity log to list every move of the branch. It matters mostly
while the status only reports: a project that requires it forbids deletions (see "Before
you require it"), which also stops GitHub's automatic deletion of merged head branches.

A title or body edit changes none of this: when nothing else changed, the run posts
nothing.

## Set it up

Call the shared workflow from a file of its own, on every event that runs a check and
on `edited`, which a change of base sends:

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

`devloop doctor` warns about a caller that leaves out one of the seven events.

It cannot be required yet. Report it only: the merge gate does not read it, and the
bare status must not be required on its own (see below). A pull request that was open
before the caller existed is pending until it is pushed to.

## Before you require it

One case is accepted and not closed in code (decision 0011): a base branch moved back
before its tip was read (see below). A project that requires the status rules it out
with a ruleset that forbids force-pushes and deletions on every branch a pull request
may have as its base. Any branch can be a base, so that is every branch:

```json
{
  "name": "no force-push or deletion",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~ALL"], "exclude": [] } },
  "rules": [{ "type": "non_fast_forward" }, { "type": "deletion" }]
}
```

What it costs: nobody the ruleset binds can rebase or amend a pushed branch, or delete
any branch. GitHub's automatic deletion of merged head branches stops too (its
documentation says repository rules can prevent it), so someone on the bypass list
deletes them.

Who is still trusted not to use the case: whoever is on the ruleset's bypass list, and
repository administrators, who can rename a branch a ruleset covers (a rename and a new
branch of the old name move a base back with no force-push) and can change the ruleset.

## What it does not cover

- **A base branch that grows with no event on the pull request.** Nothing runs, so the
  status is not judged again until the next event. Then the record moves forward to
  the branch's tip, which is a pass when the pull request's own diff is unchanged. This
  is what a project accepts today when it does not require branches to be up to date.
- **A base branch moved back before its tip was read.** A run reads the branch's tip
  when it runs: the event's own job, or a later run when that job failed or was
  cancelled. If the branch is force-pushed before then to a commit that still contains
  the recorded base commit but not the tip the tests merged into, the status cannot
  know. A pull request's author can do this when the base is a branch of their own, and
  chooses the moment. Deleting the branch and making it again further back may do the
  same (seen in the test model, not tried on GitHub). This case is accepted and ruled
  out by a ruleset: see "Before you require it".
- **The tests against what else the new base holds.** A pass says the pull request's
  own diff is the one the checks read, not that the tests ran on the new merge.
- **GitHub moving a pull request to another base itself**, after its base branch is
  deleted: it has sent `edited` each time we looked, but does not document it.
- **A run that never started.** Runs for one pull request wait in a queue
  (`queue: max`, which GitHub documents for github.com and Enterprise Cloud). Up to 100
  wait; GitHub cancels any beyond that, and a run cancelled while waiting posts
  nothing. GitHub also keeps at most 1,000 statuses of one name on a commit. So do not
  require the bare status on its own: what gates on it must also fail when the job did
  not succeed.
- **Two pull requests on one head.** Each keeps its own record, but the newest status
  on the commit is the last one's to post.
- **Anyone who can write statuses** can write one that says what it likes.
- **A cost.** After a change of base to one that does not contain the old one, which
  includes every stacked pull request whose parent was squash-merged, the branch needs
  a push, and so one model review.
