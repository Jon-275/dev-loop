# 0010: A Council review verdict is for one pull request, head and merge base

Status: accepted, 2026-12-01.

## Decision

A `Council review` verdict stands only for the change the council judged: one pull
request, one head commit and one merge base. A status on the head that does not say it
is a council's verdict for exactly that is judged again, and goes back to pending where
the tier needs a council. This includes verdicts posted by devloop 0.13 or earlier, or
by hand, which say nothing of what they judged: asked on 1 December 2026 "May CI set a
verdict with no binding (older devloop, or posted by hand) back to pending?", the owner
answered "Yes, go ahead". On dev-loop itself, `main` has required the `Council review`
status since 30 November 2026, the owner's change to branch protection.

## Why

The status sits on a commit, and the tier comes from the files between that commit
and its merge base. Kept by commit alone, a pass outlived a retarget, stood for another
pull request on the same commit, and could be any text at all. Keeping an unmarked
verdict would leave that open: posting without the marking would be the way round it.
Not judged is never a pass (decision 0003).

## How to apply

The decision is the section above. What follows is how the code keeps it: the
author's choices, checked by the council, which can change without a new decision.

- Every pending, pass and verdict devloop posts ends with what was judged
  (`[#<number> base <merge base> tier <tier>]`); one pair of functions writes and
  reads it. CI keeps a standing status only when it matches this run's.
- A report may name the merge base the council read (`base`) and is then held to it.
  Decision 0034 makes it required: a report with no `base` is never posted
  ([0034](0034-report-requires-base.md)).
- A caller of `council.yml` that names the `edited` event is run when the base
  changes, so the change is judged at once; `devloop doctor` warns about one that does
  not.
- Not covered, and said in `docs/council.md`: anyone with write access can post a
  status that says what it likes; two pull requests on one commit share the status.
  In dev-loop the status is bound to GitHub Actions and verdicts are posted from CI
  ([decision 0035](0035-council-verdict-from-ci.md)).

## Scope

Every project that uses devloop's council status. The cost falls on a project that
requires the status: after upgrading, a verdict posted before goes back to pending the
next time the job runs on that head, and the report is posted again.
