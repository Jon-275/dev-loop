# 0008: A review that could not be posted is kept on the run page

Status: accepted, 2026-11-29.

## Decision

When `devloop review` has written a review and GitHub does not take it, the text that
would have been posted (the summary and the inline comments, as devloop built them) is
written to the run's step summary. This holds for public repositories too, where the
run page is public.

## Why

The model has been paid for by then. Without the text, a person learns only that the
check failed, and the re-run is billed again for a review nobody read. The text is as
public as it would have been on the pull request: it is the same text, about the same
pull request, and anyone who can read the run page can read the pull request.

## How to apply

- Only the step summary holds it: not standard output (where a line could be read as
  a workflow command), not a step output, not an artifact, not a commit status.
- Only what devloop built to post is kept, never the model's raw reply: the kept text
  has had the same treatment as a posted comment (no hidden HTML comments, no
  mentions, length limits).
- It is never shown as a review of record. The check fails, the status says "not
  posted" or "not confirmed", and the summary's heading says the same.
- Comments that do not fit in the step summary are counted there, not dropped in
  silence (0005).

## Scope

Model reviews run by `review.yml`. A local run (`devloop review --local`) prints its
review and posts nothing, so there is nothing to keep.
