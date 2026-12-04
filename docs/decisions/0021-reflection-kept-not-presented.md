# 0021: The Reflection reviewer keeps working but is no longer presented

Status: accepted, 2026-12-03.

## Decision

On 3 December 2026 the owner was asked what to do about dev-loop's defaults and
documents still presenting the built-in `reflection` reviewer as a current choice, when
dev-loop's own reviews had already dropped it (decision 0009). The owner answered:
"Keep provider, stop presenting it (Recommended)".

## Why

The owner gave no reason with the answer. The reasons the question gave: dev-loop's own
reviews no longer use the reviewer, so documents that offer it as an example point new
projects at a reviewer the project itself does not run; a project that already names it
in `devloop.toml` should keep working.

## How to apply

The decision is the section above. What follows is how the code keeps it, and can
change without a new decision.

- `reflection` stays in `BUILT_IN_REVIEWERS` (`src/devloop/config/review.py`), so a
  `devloop.toml` that names it, in `review.providers` or elsewhere, loads and runs as
  before. No default lists it: a project that sets nothing runs no reviewer by that name.
- `devloop doctor` warns when `[review.reviewers.reflection]` sets a key of its own and
  no `base_url`: that key goes to Reflection's built-in endpoint, which is right for a
  renamed Reflection key and a trap for a reviewer of one's own under that name.
- The documents and examples no longer offer it: the list of built-in reviewers in
  `docs/review.md`, the examples in `docs/configuration.md` and `docs/adoption.md`, the
  `init` docstring, and the `reviewer` input's description in `review.yml`.
- The hand-run replay (`replay.yml`, `scripts/replay.py`) still compares with that
  reviewer's own script, because that is what it replays; its inputs do not name it.

## Scope

How devloop presents its built-in reviewers. It does not remove the provider, change
any project's configuration, or cover the replay's comparison.

## Date and source

3 December 2026: the owner's answer to a question in the `ci-tiers` work.
