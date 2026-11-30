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

The decision is the paragraph above. The rest of this section is how the code keeps
it; these are the author's choices, checked by the council, and can change without a
new decision as long as the text stays on the run page and nowhere more public.

- Only the step summary holds it: not standard output (where a line could be read as
  a workflow command), not a step output, not an artifact, not a commit status.
- Only what devloop built to post is kept, never the model's raw reply. Model text in
  it has had the treatment a posted comment gets (hidden HTML comments and mentions
  removed, length limits); devloop's own hidden markers are in it, as in a posted
  review.
- A pull request has a box for each comment; the run page is one page. So the summary
  and each comment are shown as text in a code fence, and each file name as a code
  span: neither a file name nor model text is rendered as Markdown there.
- It is never shown as a review of record. The check fails, the status says "Not
  posted" or "Not confirmed", and the summary's heading says the same.
- What does not fit is counted and named (0005): a summary that is cut says how many
  bytes are left out, and inline comments left out are counted and named by place;
  those there is no room to name are counted.

One difference from a posted review is not settled here: a maintainer can hide or
delete a comment on a pull request, but text on a run page goes only when the run is
deleted.

## Scope

Model reviews run by `review.yml`. A local run (`devloop review --local`) prints its
review and posts nothing, so there is nothing to keep.
