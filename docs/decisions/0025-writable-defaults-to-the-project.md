# 0025: `writable` defaults to the whole project

Status: accepted, 2026-12-04.

## Decision

On 4 December 2026 the owner was asked what `agents.permissions.writable` should be when
`[agents.permissions]` gives none, and answered:

> Keep "." default

The alternative offered was to require `writable` to be listed explicitly.

## Why

The owner gave no reason with the answer. The two options, as they were put to the
owner:

- Keep `.` as the default: adopters' configurations keep working, and a path-named
  program the agent could write is refused with a message saying to narrow `writable`.
- Require `writable` explicitly: stricter, but every adopter with permissions set must
  edit `devloop.toml` on upgrade.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- `Permissions.writable` defaults to `(".",)`, and a `[agents.permissions]` section
  without `writable` is valid.
- Under that default every file in the project that is not protected is one the agent
  may write. So `devloop hook pre-tool` refuses a program run by a path whose file
  (links followed, case ignored) is inside `writable` and not protected, with a message
  that says to narrow `writable`.
- `.venv` is protected, so `.venv/bin/<tool>` keeps working under the default. It is
  protected from file tools only, not in the sandbox's `denyWrite`, since `uv sync` and
  `uv run` must write it there.
- [Agent permissions](../permissions.md) recommends listing `writable`.
- It does not cover the sandbox's `denyWrite`.
- Revisit it if sessions run in isolation ([decision 0023](0023-session-isolation.md)).

## Scope

It covers `[agents.permissions]` and `devloop hook pre-tool`.

## Date and source

4 December 2026, the owner's answer in the maintainer's session, while the fix that
refuses path-named programs under `writable` (`fix/hook-path-executables`) was being
designed.
