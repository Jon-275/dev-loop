# 0015: Acceptance commands run locally only, and a converted checkout is not judged

Status: accepted, 2026-12-02.

## Decision

1. `devloop tasks verify` keeps refusing a repository whose committed `.gitattributes`
   converts files on checkout (line endings, Git LFS, smudge filters): such a
   repository is not judged. The owner was asked whether to keep refusing it, which
   means it is never judged. The answer was "Keep fail-closed".
2. Acceptance commands run on the user's own machine only, never inside GitHub Actions:
   verify refuses there with exit 2. The owner was asked whether acceptance commands
   should ever run inside GitHub Actions. The answer was "Local only".

## Why

The owner's answers gave no reasons. The behaviour they keep is the one built: verify
compares every tracked file byte for byte with `HEAD`, without the index or any filter,
so that neither a stale index nor a clean filter can make a change look committed
(decision 0003, fail closed); and an acceptance command is arbitrary shell that runs
with the caller's environment and files, which is not a sandbox.

## How to apply

- A file that only the byte-for-byte compare sees as changed is reported with its cause
  (converted on checkout, or a stale index), and the run is not judged. Do not trust
  `.gitattributes` to read a file as committed. The owner's answer was about a committed
  `.gitattributes`; not trusting local settings such as `core.autocrlf` or a filter set
  in local config follows from decision 0003 (fail closed), not from that answer.
- `devloop tasks verify` exits 2 when `GITHUB_ACTIONS` is `true`. A change that runs
  acceptance commands in CI goes back to the owner.
- `docs/tasks.md` states both as decided.

## Scope

`devloop tasks verify` and anything that runs acceptance commands. The question noted
that a later change may accept git's built-in line-ending conversion only; that is not
decided, and needs the owner.

## Date and source

2 December 2026, the owner's answers "Keep fail-closed" and "Local only" to the two
questions above, put to them by the main session during the `tasks-file` stream's
review.
