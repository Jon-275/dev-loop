# 0022: The replay names no project of its own

Status: accepted, 2026-12-03.

## Decision

On 3 December 2026 the owner was asked what to do about the hand-run replay naming the
private project it was built to replay, in this public repository, and answered: "Make
replay generic (Recommended)".

The option, as the question put it: the replay takes the source repository as an input;
the private project's name is removed from the code and the documents (`replay.yml`,
`scripts/replay.py`, `tests/test_replay.py`, a comment in `tests/workflow_install.py`,
and the replay section of `docs/review.md`); the changelog's history and decision
0002's text stay as written.

## Why

The owner gave no reason with the answer. The reason the question gave: this
repository is public, and a private project's name, its file paths and its pull request
numbers do not belong in its code or its documents.

## How to apply

The decision is the section above. What follows is how the code keeps it, and can
change without a new decision.

- `replay.yml` has a required `repository` input (owner/name) with no default, checked
  before any use, and reads the repository with the `REPLAY_READ_TOKEN` secret.
- `scripts/replay.py` takes `--source DIR` and calls the other side "the source".
- Comments, docstrings and test data elsewhere name no private project: they say what
  was seen ("a live review").

## Scope

The replay and the repository's code and documents. Not `CHANGELOG.md`'s history, and
not decision 0002's text.

## Date and source

3 December 2026: the owner's answer to a question in the `ci-tiers` work.
