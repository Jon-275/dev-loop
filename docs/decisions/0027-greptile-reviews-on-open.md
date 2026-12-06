# 0027: Greptile reviews a pull request when it opens, and once more on request

Status: accepted, 2026-12-05.

## Decision

On 5 December 2026 the owner was asked how the hosted Greptile review should run on
dev-loop's pull requests, and answered:

> Open + final round

The options were put to the owner as follows:

- Open and final round: Greptile reviews each pull request when it opens. The
  maintainer asks for one more review before merge, on a pull request whose review
  rounds changed code.
- Open only: Greptile reviews each pull request when it opens, and later only when
  someone asks.
- Every push: Greptile reviews each push, as before this decision.

## Why

Greptile charges $1 for each base review it completes, and more at the higher effort
levels, which dev-loop does not set. The figures given with the question came from
dev-loop's pull requests between 21 November and 5 December 2026:

| Greptile review on a pull request | Reviews | Findings accepted |
|---|---|---|
| The first, when it opens | 183 | 141 |
| The second | 104 | 30 |
| The third | 44 | 11 |
| The fourth and later | 48 | 17 |

The first review found 141 of the 199 accepted findings for 183 of the 379 reviews.
Later reviews still found 58, so they were not dropped. One review of the final round
reads every fix together. Gemini still reviews every push, and the council every round
of a tier-1 change. The estimate given with the question was about $290 for each two
weeks of this work, against $379.

## How to apply

The decision is the sections above. What follows is how the repository keeps it, the
author's reading, which can change without a new decision:

- `.greptile/config.json` sets `"autoReview": ["open"]`. Greptile reads it from the pull
  request's own branch, and a file in the repository overrides its dashboard settings.
  Greptile says a change applies to new pull requests, so one opened before this keeps
  the old behaviour.
- Before merge, on a pull request whose review rounds changed code, the maintainer (or
  the agent working for them) comments `@greptileai` once, after the last fix is pushed.
  Its findings are answered like any other thread, so a finding there starts one more
  round.
- No required check waits for Greptile. `labels.wait_for` names Gemini only
  ([decision 0009](0009-own-model-review.md)), so a push that Greptile no longer reviews
  does not hold a merge. Greptile's threads still need an `accepted:` or `rejected:`
  reply for `Review labels`.
- `AGENTS.md` and `CONTRIBUTING.md` say this. `.greptile/**` is a tier-1 path, so a change
  to the file gets the council, and `tests/test_community_files.py` pins the setting.

## Scope

It covers dev-loop's own repository only. It does not change what `devloop init` writes
into other projects or the review rules in devloop's templates. Revisit it if a final
round review misses findings that review on every push would have found, or if
Greptile's price changes.

## Date and source

5 December 2026, the owner's answer in the maintainer's session, after the question
whether dev-loop's checks are worth their cost.
