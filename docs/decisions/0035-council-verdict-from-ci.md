# 0035: dev-loop's council verdicts are posted only from CI

Status: accepted, 2026-12-07.

## Decision

On 7 December 2026 the owner said:

> Council review on dev-loop should be bound to GitHub Actions with verdicts posted only from CI

Later that day the owner was asked whether CI, which keeps a council's verdict bound to
the change whoever posted it, should count only verdicts written by GitHub Actions, and
answered:

> Only where bound (Recommended)

That is: where the check is bound to GitHub Actions, CI counts only a verdict GitHub
Actions wrote. It is a follow-up change, not part of this one.

Asked whether the workflow should be dev-loop's own or a shared workflow other projects
call, the owner answered:

> dev-loop's own for now (Recommended)

So in dev-loop's own repository the council's verdict on a pull request is posted by a
workflow run with the Actions token, never with a maintainer's own token, and `main`'s
required `Council review` check is bound to GitHub Actions (`app_id` 15368). A status
posted with a personal token then does not satisfy the check.

The verdict is posted by `.github/workflows/council-verdict.yml`, which a maintainer, or
an agent acting as one, starts with `workflow_dispatch` on the default branch, after
posting the council's report as a comment on the pull request
([how](../council.md#posting-the-verdict-from-ci)).

## Why

The owner gave no reason. The reason put to the owner: while the check accepts any
source, the only verdicts that count are ones posted with someone's own token, outside
CI, and `docs/github-settings.md` already tells every project to bind each check to the
app that posts it. Bound to GitHub Actions, the check counts only statuses that a
workflow run in this repository wrote.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- The report travels as a comment on the pull request, referenced by its id. A dispatch
  input could carry it too, but the comment keeps the report on the pull request beside
  the verdict for anyone to read, and holds about 65,536 characters, where every input
  of a dispatch together shares one limit of about that size.
- The dispatcher gives the pull request, its head, the comment's id and the SHA-256 of
  the comment's text with carriage returns removed. The run reads the comment once and
  posts nothing unless: it runs on the default branch; the comment is on that pull
  request and was written by the user who dispatched the run (only people with write
  access can dispatch); the text has that hash, so an edit after the dispatch is
  refused; and the pull request's head is the one given.
- Then devloop, installed from the default branch's checkout, judges and posts the report
  as `devloop council report --post --report` does
  ([decision 0010](0010-council-verdict-identity.md)): a report for another head, merge
  base, tier or pull request is posted as pending, never as a pass. The run checks out
  no code of the pull request, holds no secret, and shares the Council status run's
  concurrency group. A refused or broken run posts nothing, so the status standing on
  the head stays.
- `--require-proof` is not used: dev-loop's council status does not use it either.
- The workflow is dev-loop's own ("dev-loop's own for now", above). Another project can
  copy it, with its own devloop release in place of `.`.

**What the binding proves.** That a workflow run in this repository wrote the status. It
does not prove that `council-verdict.yml` wrote it, that a council ran, or that the
report is true. A person with write access can still post the status from a workflow of
their own, on a branch or in a pull request from this repository, or by dispatching a
changed copy of `council-verdict.yml` from a branch. People with push access are trusted
([decision 0032](0032-dev-loop-checks-from-the-default-branch.md)); a dedicated GitHub
App waits for the move to the organisation at public launch.

**Decided, to follow.** Until the follow-up lands, CI keeps a verdict bound to the
change whoever posted it, so once the check is bound, a status posted with a personal
token after the run's verdict shows on the head but is not the one branch protection
reads. The follow-up ("Only where bound", above) makes CI count only a verdict GitHub
Actions wrote where the check is bound.

The check is bound by hand, in this order, so no verdict is lost:

1. This change merges. The check still accepts any source.
2. One verdict is posted through `council-verdict.yml`, and the status is confirmed to
   come from GitHub Actions
   (`gh api repos/Jon-275/dev-loop/commits/<head>/statuses`).
3. Each open pull request whose standing verdict was posted with a personal token gets
   it posted again through the workflow.
4. With the owner's yes, `Council review` in `main`'s required checks is bound to
   GitHub Actions (`app_id` 15368).

Rollback: set the check back to any source; maintainers can then post with
`devloop council report --post` again.

## Scope

dev-loop's own repository. Other projects keep posting verdicts with
`devloop council report --post` unless they bind the check to GitHub Actions, and then
they need a workflow like this one.

## Date and source

7 December 2026, the owner's instruction and answers, quoted above.
