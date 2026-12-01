# 0009: dev-loop's own pull requests have one outside model reviewer

Status: accepted, 2026-12-01.

## Decision

dev-loop's own pull requests are reviewed by one outside model reviewer, Gemini. The
Reflection review no longer runs on them and is no longer a required check on `main`.

## Why

The owner decided it on 1 December 2026, when the Reflection account had run out of
credit: every review failed with `HTTP 402 prepaid_balance_exhausted`, the required
`Reflection review` and `Review labels` checks could not pass, and no pull request
could merge. A required check that depends on a prepaid balance stops all work when
the balance ends. The same would be true of Gemini's key: the way out is again the
owner's, by changing what `main` requires.

## How to apply

- `review-trusted.yml` calls `review.yml` once, for Gemini; no other job there is
  given a key. `labels.wait_for` in `devloop.toml` names `Gemini review` only.
- `main` requires `Gemini review` and `Review labels`, not `Reflection review`: the
  owner's change to branch protection, made with the merge of this record.
- The merge gate needs `Gemini review` and `Review labels`. The other gates are
  unchanged: the hosted Greptile review, CI, and the council for tier-1 changes
  (decision 0007).
- The `REFLECTION_API_KEY` secret stays for `replay.yml` only, which replays Gemini
  unless asked for more.
- Bringing a second model reviewer back to dev-loop's own pull requests is a new
  decision of the owner's.

## Scope

dev-loop's own repository only. The `reflection` provider stays in devloop for projects
that use it, and no other project's settings change.
