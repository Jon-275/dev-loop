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
| failure | checks on this head ran against bases that cannot stand for one another: push | push: only a new head clears it |
| failure | could not settle a base this head's checks ran against: re-run the job | re-run the job, or wait for the next event |
| failure | Base check could not check this head; see the run | re-run the job |
| pending | no record of the base this head's checks ran against: push to it | push; expected on a pull request that was open before the workflow existed |

Most texts end with `[#<number> tip <commit>]`, the record: the newest base that the
checks which read the pull request's files ran against (forty zeros when no base can
stand for all of them). For the tests, see what the status does not cover.
`[#<number> ran <commit>]` is a mark: a base a check ran against that the record does
not take in yet; the next run compares it with the record.

## The rule

The status is a success only when both hold:

- the pull request's base contains the recorded base (it is the same commit, or a later
  one on the same line of history);
- no file the pull request changes was changed between the two merge bases.

The second half matters. A head that undoes a change lying between two bases gains a
file in its diff when the base moves forward. When the merge base is the same, as it is
when a stacked pull request's parent is merged with a merge commit, nothing in the pull
request's diff has changed and the status passes with no new run of anything. The
tests have then not run with whatever else the new base holds, as on any branch that
is not up to date.

A label, a reopen and "ready for review" also run checks. Each such event says which
base its checks ran against, and the record moves forward to it when it can. If checks
on one head ran against bases that cannot stand for one another, only a new head clears
it.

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

## What it does not cover

- **A base branch that grows with no event on the pull request.** As seen on dev-loop,
  GitHub records a pull request's base commit when it is opened or given another base
  branch. That commit did not move when the base branch grew, nor on a push that did
  not contain the branch's newer tip; it moved to that tip on a push whose head had
  merged it in ("Update branch"). This is what a project accepts today when it does not
  require branches to be up to date.
- **The tests after a push made while the base branch had grown.** The tests run on a
  merge into the branch's newer tip, but the record is the base commit GitHub records,
  which is behind it. A later change of base to a commit that contains the record but
  not that tip passes. This is a known gap, to be closed before the status is required.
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
