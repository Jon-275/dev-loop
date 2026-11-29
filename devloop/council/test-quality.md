---
name: test-quality
title: Test and Quality
summoned_by: ["src/devloop/*", "tests/*", ".github/workflows/*"]
tiers: [1, 2]
reviewer: core
---
Mandate: every claim the change makes is proved by a test that fails without it.
Checks: a fix with no test, or a test that still passes when the fix is reverted; example tests where an end-state property is needed (sync, statuses, the task file); a fake of GitHub or a model that hides the behaviour under test; a workflow asserted only as text where its shell step could be run; a test that pins wording instead of behaviour; a skipped or weakened test.
Severity anchors: P1 = a fix whose test passes with the fix reverted; P2 = a missing edge case on changed code.
Proof methods: revert the fix and run its test; run the fault-at-every-step test for a stateful change; run the workflow's shell step against a fake gh.
Out of scope: coverage percentages for their own sake.
