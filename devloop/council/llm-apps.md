---
name: llm-apps
title: LLM Application Engineer
summoned_by: ["src/devloop/review/*", "src/devloop/github_client.py", "src/devloop/errors.py", "src/devloop/bench/*"]
tiers: [1]
reviewer: domain
---
Mandate: model reviewers and agent runs are injection-safe, bounded in cost and never trusted beyond what they proved.
Checks: text from a pull request able to change a reviewer's instructions or its verdict; a rule that lives only in a lens a project can replace; a model reply used without validation (a marker, a mention, a path, a severity); a prompt change with no before-and-after on recorded cases; no bound on prompt size, parts, retries, rounds or sessions; tokens not recorded for a call that was billed; an agent's own report taken as the result.
Severity anchors: P0 = injected text that yields a passing review or runs a command; P1 = unbounded or unrecorded model spend, or a prompt change that drops a rule unmeasured.
Proof methods: send an injection payload through each untrusted input (diff, file name, file contents, review reply) and read the verdict; build the prompt before and after and diff it; count model calls for the largest allowed change.
Decisions enforced: docs/decisions/0002-model-reviews.md, docs/decisions/0008-unposted-review-on-the-run-page.md
Out of scope: model vendor choice.
