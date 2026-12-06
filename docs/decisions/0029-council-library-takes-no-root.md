# 0029: `devloop council library` takes no `--root`

Status: accepted, 2026-12-05.

## Decision

On 5 December 2026 the owner was asked:

> Remove --root from council library, which accepts it but never reads it?

and answered:

> Remove it

`devloop council library` no longer takes `--root`.

## Why

The owner gave no reason with the answer. Only the first reason below was put to the
owner, in the question itself; the others are the reasons behind the question.

- `council library` accepts `--root` and never reads it: it lists the roles devloop
  ships and reads nothing from a project, so a reader could take the flag to list a
  project's own council.
- It was the one command left that accepted `--root` and never read it, after `--root`
  was given one meaning on every command (`fix/cli-root`, PR #274).
- Nothing devloop ships passes it: no workflow, template, skill or document calls
  `devloop council library --root`.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- It follows the precedent of `devloop base` ([decision 0028](0028-base-takes-no-root.md)):
  a call that passes `--root` is refused with exit 2, with a `breaking` changelog entry
  and a line in the upgrading notes.
- `devloop council` adds `--root` to every action but `library`, so argparse refuses it
  there with exit 2 and names `--root`.
- `tests/test_cli_root.py` holds every command's row: `council library` refuses `--root`,
  and no row takes `--root` and leaves it unread, so a new command that does fails there.
- As in decision 0028, a command that reads nothing from a project takes no `--root`.

## Scope

It covers `devloop council library`. The other `council` actions still take `--root`
and read the project there.

## Date and source

5 December 2026, the owner's answer in the maintainer's session, after PR #274 left
`council library` as the one command that accepted `--root` without reading it.
