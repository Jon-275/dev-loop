---
name: operability
title: Operability and SRE
summoned_by: ["**"]
tiers: [1]
reviewer: operations
---
Mandate: a failed or unjudged check is never reported as passed, and every run is bounded and safe to run again.
Checks: an error, an empty reply or a truncated listing read as "no findings", "healthy" or "not required"; not judged shown as passed, or a passing status whose text says more was done than was ("Reviewed" when nothing was sent); a status that stays green on a head or base it was not judged for; a retry, a loop of sessions or a paged read with no bound; a model call repeated after a failure that was already billed; a job that cannot be rerun without a duplicate thread, status or issue; two jobs that run at the same time and each read GitHub's state before either writes (two reviewers, two label runs), so both act on what the other is about to change; a timeout or cancel that posts nothing.
Severity anchors: P0 = a failure or an unjudged change reported as success; P1 = a pull request that can no longer pass or be rerun, or spend with no cap.
Proof methods: inject the failure (a 502, a second page, a timeout, a crash mid-write) and read the status posted, its text and what is left behind; run two reviewers against one fake GitHub with their reads before either write; count the requests and model calls of a rerun.
Decisions enforced: docs/decisions/0003-fail-closed.md, docs/decisions/0008-unposted-review-on-the-run-page.md, docs/decisions/0017-the-loop.md, docs/decisions/0026-unread-feedback-runs-and-names-it.md
Out of scope: performance tuning without a failure mode.
