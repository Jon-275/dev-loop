# 0016: What `devloop init --callers` refuses: a tag for the reviews caller, and no default branch

Status: accepted, 2026-12-02.

## Decision

On 2 December 2026 the owner answered two questions about `devloop init --callers`:

1. Asked whether the key-holding `reviews` caller should keep refusing a tag and require
   a full commit: "Commit only".
2. Asked whether `--default-branch` should stay without a default: "Keep required".

## Why

The owner gave no reason with the answers. The reasons the design and
`docs/adoption.md` give for the behaviour the answers keep are:

- The `reviews` caller passes the reviewers' API keys to the workflows it calls. A tag
  can be moved to another commit; a commit cannot, so the code that receives the keys is
  the code the pin named when it was written.
- The `validation` and `drift` callers run on pushes to the default branch and name it.
  A wrong name is a check that never runs, so init asks for the name and never guesses it.

## How to apply

The decision is the section above. What follows is how the code keeps it, and can
change without a new decision.

- `render` in `src/devloop/init.py` refuses the `reviews` caller unless its ref is a
  40-character commit, whether the ref came from `--ref` or from the install.
- A caller whose template names the default branch (`validation`, `drift`) is refused
  without `--default-branch`. There is no default value.
- `docs/adoption.md` ("Let `devloop init` write the callers") states both.

## Scope

`devloop init --callers`: the `reviews`, `validation` and `drift` callers. It does not
cover the other callers, which accept a release tag with a note that a tag can be moved,
nor caller files a project writes by hand.

## Date and source

2 December 2026: the owner's answers to two questions about pull requests #175, #176 and
#177 (`devloop init --callers`).
