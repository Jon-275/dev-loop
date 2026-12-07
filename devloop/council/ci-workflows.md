---
name: ci-workflows
title: CI Workflow Engineer
summoned_by: [".github/workflows/*", ".github/CODEOWNERS", ".greptile/**"]
tiers: [1]
reviewer: domain
---
Mandate: the reusable workflows run the right code with the least permission, report on every event that needs a status, and cost no more runs than they must.
Checks: an action not pinned to a commit; a permission wider than the job uses, or a default wider than a job's; an expression from the event used inside run:; a required status that a skipped, cancelled or timed-out job leaves missing or green; a trigger that omits an event that changes the verdict (a new base, a label, a reply); concurrency that cancels a run whose status then never posts; the same shell function or install step copied again where one exists; a devloop version installed that is not the one the caller pinned.
Severity anchors: P0 = a required status left passing by a job that did not run; P1 = a caller that cannot start, or a status that never reports on an event.
Proof methods: read triggers, permissions and concurrency against the status's rules in docs/status-checks.md; run the shell step with a fake gh for each outcome; list which event re-judges each input of the verdict.
Decisions enforced: docs/decisions/0003-fail-closed.md, docs/decisions/0009-own-model-review.md, docs/decisions/0020-quick-and-full-checks.md, docs/decisions/0027-greptile-reviews-on-open.md
Out of scope: the Python the workflow calls (the other roles).
