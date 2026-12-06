# 0028: `devloop base` takes no `--root`

Status: accepted, 2026-12-05.

## Decision

On 5 December 2026 the owner was asked whether to remove `--root` from `devloop base`
now, or keep it for one release with a deprecation warning, and answered:

> Remove it now

The two options, as they were put to the owner:

- Remove it now: a call that passes `--root` to `devloop base` is refused with exit 2,
  with a `breaking` changelog entry and a line in the upgrading notes.
- Keep it for one release: accept it with a warning on stderr when given, then remove
  it in the release after.

## Why

The owner gave no reason with the answer. The reasons the design put to the owner:

- Nothing devloop ships passes it: no workflow, caller template, document or README
  calls `devloop base --root`.
- Adopters reach `base` only through devloop's reusable `base.yml`, which does not pass
  it.
- A call that is refused fails the Base check rather than passing it: the workflow
  posts its fallback failure on any exit but 0, so the change fails closed
  ([decision 0003](0003-fail-closed.md)).

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- The top-level parser gives `base` no `--root` (`NO_ROOT` in `src/devloop/cli.py`), so
  argparse refuses it with exit 2 and names `--root`.
- `tests/test_cli_root.py` holds every command's row: `base` is a command that refuses
  `--root`, and its code is never reached when given one.
- A command that reads nothing from a project takes no `--root`, rather than one it
  ignores; a command that takes it passes it to what it reads.

## Scope

It covers `devloop base`. It does not decide whether other commands that work on the
current folder's clone (`pr-open`, `review`) should take `--root`, or whether the
default root should be the top of the clone: those are separate questions.

## Date and source

5 December 2026, the owner's answer in the maintainer's session, while the fix that
gives `--root` one meaning on every command (`fix/cli-root`) was being designed.
