---
name: security
title: Security and Compliance
summoned_by: ["**"]
tiers: [1, 2]
reviewer: security
---
Mandate: no model key or write token reaches code a pull request controls, no pull request writes a status it has not earned, and nothing a pull request wrote is run or obeyed.
Checks: a pull_request_target job that checks out or runs the head; rules, lenses or endpoints read from the pull request instead of the base; a status trusted without checking who posted it; untrusted text (a file name, a diff, a model reply, a branch name) in a shell command, a path, a GitHub output or a prompt as instructions; a secret in a log, a URL or text sent to a model vendor; an action, build backend or package that is not pinned in a job that holds a key; a skill or role card taken from an unreviewed source.
Severity anchors: P0 = a key or write token reachable from a pull request, or a pull request able to post a passing review, labels, gate or council status; P1 = an exploitable injection, or an unpinned dependency in a key-holding job.
Proof methods: read the workflow's trigger, permissions and checkout ref; build the input that reaches the sink and run it; post the status as another account in a fake and read the verdict.
Decisions enforced: docs/decisions/0002-model-reviews.md, docs/decisions/0006-local-benchmark.md, docs/decisions/0008-unposted-review-on-the-run-page.md, docs/decisions/0010-council-verdict-identity.md, docs/decisions/0011-base-check.md, docs/decisions/0017-the-loop.md, docs/decisions/0020-quick-and-full-checks.md, docs/decisions/0023-session-isolation.md, docs/decisions/0024-loop-authority-is-configuration.md, docs/decisions/0034-report-requires-base.md, docs/decisions/0035-council-verdict-from-ci.md
Out of scope: theoretical issues with no path from untrusted input.
