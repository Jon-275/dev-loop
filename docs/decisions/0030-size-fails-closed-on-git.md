# 0030: The size check fails when it cannot read git

Status: accepted, 2026-12-06.

## Decision

On 6 December 2026 the owner was asked:

> Should the size check fail when it can't read git?

with this background: the CI size check passes, marked advisory, on any doubt, a git
timeout included; lesson 7 says not judged is never healthy; should a size check that
could not read git fail (exit 3) instead? The owner answered:

> Yes, fail closed

In CI, `devloop size` that could not measure the pull request because git could not be
read exits 3, not judged, and the `PR size` job fails.

## Why

The owner gave no reason with the answer. The reasons put to the owner, in the question:

- A size check that passes when git fails reports "within the limit" for a change
  nobody measured. "Not judged" and "healthy" must never look the same
  ([decision 0003](0003-fail-closed.md)).
- It rules out passing, advisory or otherwise, on a git error, a git timeout or git
  output that cannot be read.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- "Git could not be read" is a git that exits with an error, does not answer within its
  bound, is not there to run, or writes output that is not UTF-8 text (such as a file
  name that is not). A checkout that stops at HEAD (`fetch-depth: 1`) counts too: git
  shows HEAD with no parents, so a merge cannot be told from a commit that is not one.
- The last line says "not judged", names git's command and why (a timeout, or the exit
  code and git's first line of error), and that the size label does not help.
- `devloop size --base` (local) keeps exit 2, "could not run", which `devloop verify`
  reports as not judged; it names git and why. It asks "is it fetched?" only when git
  answers that the base is not a commit here.
- A file that `git show` cannot read is still taken as absent: it only leaves fewer
  lines out of the count, so it can fail a pull request, never pass one.

## Scope

It covers a size git could not read. These are not git failing, and stay as they were:

- an event other than `pull_request`, which has no pull request to measure;
- a head that is not a merge ref (other than a checkout that stops at HEAD);
- labels that cannot be read for a pull request over the limit;
- the `pr.large_label` label approving a pull request over the limit;
- a base `devloop.toml` that cannot be read (`--config-from`), already exit 2.

In dev-loop's own repository a pull request runs its own `size.py`, so there this is
not a guarantee ([security model](../security.md)).

## Date and source

6 December 2026, the owner's answer in the remediation session.
