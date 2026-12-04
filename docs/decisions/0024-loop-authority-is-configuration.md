# 0024: The loop's push and merge authority is the project's configuration

Status: accepted, 2026-12-04. It changes answers 2 and 4 of [decision 0017](0017-the-loop.md)
and answer 4 of [decision 0023](0023-session-isolation.md) from fixed rules into defaults
a project can change.

## Decision

On 4 December 2026 the owner gave five answers about what `devloop run` may push and
merge.

1. Asked "Should devloop run stop opening PRs for tier-1 tasks?", the owner answered:
   "No, open PR, hold merge".
2. The owner then said: "the tier 1 push rule should be configurable".
3. The owner then said: "it also needs an option to proceed with the merge". Asked "For
   tier-1 changes, which merge option do you want added to the [run] tier1 setting?",
   the owner answered: "Loop merges with no yes". The option read: "The loop merges
   tier-1 changes on its own when checks pass, like tier 2 and 3. Changes decision
   0017's answer "Tier 2 and 3"; merge_tiers would accept 1."
4. Told that every merge still waits for the typed yes under decisions 0017 and 0023,
   the owner answered: "change those decisions too - this framework needs to be
   flexible and based on the user configuration".
5. Asked "Under tier1 = "pr", should the loop push a change to protected paths like
   .github/workflows while it pushes with your workflow-scoped token? A pushed workflow
   can run with the repo's secrets before anyone reviews it.", the owner answered:
   "Never, until scoped token (Recommended)". The option read: ""pr" pushes tier-1
   changes but holds back any change to .github/** (or other protected paths) for you to
   push, until decision 0023's token without workflow scope exists."

## Why

The owner's reason, in the fourth answer: "this framework needs to be flexible and based
on the user configuration". In the author's reading, the earlier decisions fixed, for
every project, rules each project should choose for itself.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading:

- Three `[run]` keys hold the authority:
  - `tier1`: `"hold"` never pushes a tier-1 head; `"pr"` pushes it and opens its PR but
    never merges it; `"merge"` treats it like tiers 2 and 3.
  - `merge_tiers`: the tiers the loop may merge at all.
  - `confirm_tiers`: the tiers whose merge needs the owner's typed yes.
- The defaults keep the behaviour decisions 0017 and 0023 describe: `tier1 = "pr"`,
  `merge_tiers = [2, 3]` and `confirm_tiers = [1, 2, 3]`. Nothing changes for a project
  until it sets these keys.
- Whatever `tier1` says, the loop never pushes a head that changes a protected path
  (`.github/**` included) while it pushes with a token that can change workflows (answer
  5). Today that is every push, so such a head waits for the owner. This keeps the
  protected-path half of invariant I13 in [Session isolation: invariants](../isolation.md);
  its tier-1 half now follows the `tier1` setting (answer 1).
- A configuration that contradicts itself is refused, for example a tier in
  `merge_tiers` that `tier1` does not let merge.
- When any tier merges without a yes and sessions are not isolated
  (`run.isolation = "none"`), every start prints one line naming those tiers. It says
  plainly that agent-written changes in them can merge with no human check. It does not
  refuse.
- Where decisions 0017 and 0023 state these rules as fixed, read them as the defaults
  here.

## Scope

It covers what `devloop run` pushes and merges, and whether a merge waits for a typed
yes. It does not change what the council and the hosted reviews judge, or the required
checks. The merge gate and the required checks still gate every merge; the council's
status is required for the tiers `council.require_status` names.

## Date and source

4 December 2026, in the owner's working session, in the five answers above.
