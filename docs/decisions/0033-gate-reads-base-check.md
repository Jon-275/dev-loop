# 0033: The merge gate reads Base check before main requires it

Status: accepted, 2026-12-07.

## Decision

On 7 December 2026 the owner was asked:

> Should the merge gate read `Base check` (fail when the base job didn't succeed), and should `main` then require it?

The owner answered:

> Gate reads it, then require (Recommended)

The option said: build the gate change first; add `Base check` to main's required checks
only after it merges and has run clean.

## Why

The owner gave no reason with the answer. The reason put to the owner, from
[decision 0011](0011-base-check.md): a bare `Base check` status cannot be required on
its own, since a run that never started (cancelled in its queue, or past GitHub's 1,000
statuses of one name on a commit) leaves what stood. What gates on it must also fail
when the base job did not succeed.

## How to apply

The decision is the section above. What follows is the author's reading, checked by the
council, which can change without a new decision:

- A `[gate]` key, `base_check`, turns it on; it is off by default, so a project without
  a `base.yml` caller, or one that upgrades, is unchanged. dev-loop's own `devloop.toml`
  turns it on. Whether a later release should turn it on by default is the owner's.
- On, both lanes need, besides what they needed before:
  - the base job's newest run for this pull request to have passed, with none of its
    caller's runs for this pull request still going. `gate.checks` must name the job once
    (`<caller job> / Base check run`), bound with `workflow` and `title`: unbound, a
    newer run still waiting is not seen. dev-loop binds it to `base-trusted.yml`
    ([decision 0032](0032-dev-loop-checks-from-the-default-branch.md)), whose `run-name`
    is `Base status #<number>` and whose last job wakes the gate. A skipped run never
    passes;
  - the newest `Base check` status the workflow account posted that is this pull
    request's (by the number in its record or mark) to be a success whose record names
    the default branch's tip, read last in each pass. A status with no base to give
    carries a `none` mark with the number, so another pull request's on the same head
    neither passes nor fails this one (decision 0032). One with no number at all, as an
    older devloop posted, is left aside: the base job's binding still fails its run;
  - fewer than 1,000 `Base check` statuses on the head, from any account.
- Missing, pending, another pull request's, recorded at another base, a failure with
  no record, a mark, or a tip that cannot be read: never a pass ([decision 0003](0003-fail-closed.md)).
- On, `Base check` may not also be in `gate.statuses` or `gate.light_blocks`, where it
  would be read as a bare status, nor name a check in `gate.checks`, whose result the
  status's would overwrite.
- Requiring `Base check` on `main` is a later change to branch protection, made by hand
  with the owner once this has run clean, as the option said.
- Accepted residual: anyone with push access can post a `Base check` status as the
  workflow account, as for every status (decision 0032's trust boundary). The job binding
  proves the job passed, not that its post is the newest.

## Scope

Every project that sets `gate.base_check`. A project that does not is unaffected.
