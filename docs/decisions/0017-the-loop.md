# 0017: `devloop run` is in scope, opens pull requests with the owner's token, merges tiers 2 and 3, and runs attended

Status: accepted, 2026-12-03. Answer 1 is changed for pushes by [decision 0023](0023-session-isolation.md).

## Decision

On 3 December 2026 the owner answered three questions from section 8 of the autonomy
plan. Each answer is quoted; the text in brackets after it is the option's text as it
was relayed to the builder.

1. Whether the loop (`devloop run`, phase D) is in scope, and with which identity it
   opens pull requests: "In scope, your token" [build it now; it opens pull requests
   with the owner's own `gh` token].
2. Whether the loop may merge without the owner: "Tier 2 and 3 (Recommended)"
   [tier-1 tasks stop and wait for the owner].
3. A default budget per task: "3 sessions, 2M tokens" [per task; stop after 2 sessions
   with no progress; configurable in `devloop.toml`].

Later the same day, after the council's review of the first build, the owner answered
four more:

4. Isolation: "Attended now, isolate next (Recommended)" [fix the P1s in code now;
   `devloop run` refuses to run unattended (it stops at every merge and asks) until
   session isolation is built as its own next stream].
5. Token cap: "Weight cache reads x0.1" [one number, input + output + cache writes +
   0.1 × cache reads, capped at 2M].
6. Tier-1 wait: "Stop only that task (Recommended)" [skip it and its dependents; other
   tasks go on; the waiting PR is listed in the run's stop note].
7. Silence: "20 minutes (Recommended)" [the session limit stays at 60 minutes].

Earlier answers this builds on: a watchdog per session is built before `devloop run`
runs unattended ("Yes, before run", 2 December 2026); acceptance commands run locally
only (decision 0015); task records stay outside the task file (decision 0014); agent
sessions run locally (decision 0006).

## Why

The owner's answers gave no reasons. The plan's question named the trade-off: phases A
to C are worth doing either way, and phase D makes dev-loop a harness as well as a gate.
A GitHub App identity for agent pull requests (question 3 of section 8) was not chosen:
the answer to question 1 names the owner's own token.

## How to apply

What follows is the builder's reading of the answers, and can change without a new
decision.

- `[run]` in `devloop.toml` (`src/devloop/config/run.py`) holds the owner's numbers as
  defaults: `sessions = 3`, `tokens = 2000000`, `no_progress = 2`, `idle_minutes = 20`,
  `session_minutes = 60`. Tokens are counted as answer 5 says. The cap is checked
  between sessions: no new session starts once a task has reached it, and one session
  can go past it.
- Every merge asks the owner on the terminal and needs a typed answer; nothing else
  counts as consent. A run with no terminal never merges: it stops with a note.
- A task that waits for the owner is skipped with the tasks that depend on it; the
  others go on, and the run's stop note lists what waits.
- `run.merge_tiers` defaults to `[2, 3]` and may be narrowed; it cannot name tier 1.
  Which changes count as tier 1 beyond the task's own tier and `[tiers]` (the loop's
  control files, the test runner's settings, the files the acceptance command and the
  gates name, a change outside the task's `files`) is the builder's and the council's
  rule, not the owner's. The page for the `devloop run` command, `docs/run.md`, lists
  it; that page arrives with the command.
- A pass is the acceptance command's and the gates' exit status. Code the change adds
  can set that status itself, and no tier rule can see it: the typed yes rests on the
  owner reading the change, whose paths the question lists.
- Pull requests are opened and merged through the `gh` CLI, which uses the owner's own
  login. Every write is preceded by a read, and repeated only after a read shows it did
  not happen.
- The loop runs on the owner's machine, never in GitHub Actions.
- The wait for reviewers, the run-wide session cap and the gates' time limit are the
  builder's defaults.
- On 4 December 2026 the owner answered "No, open PR, hold merge" to whether the loop
  should stop opening pull requests for tier-1 tasks.

## Scope

`devloop run` only. Until session isolation is built (answer 4), a session runs as the
owner, with the owner's files and `gh` login: it can act as the owner on GitHub and can
write the loop's own ledger and records. The attended merge, the loop's own judging after
the session has ended, the reviewers and the repository's branch protection stand in the
way; none of them is isolation.

## Date and source

3 December 2026: the owner's answers "In scope, your token", "Tier 2 and 3
(Recommended)" and "3 sessions, 2M tokens" to section 8 of the autonomy plan, and
"Attended now, isolate next (Recommended)", "Weight cache reads x0.1", "Stop only that
task (Recommended)" and "20 minutes (Recommended)" to the questions that followed the
council's review, relayed to the `run` builder by the session that put them.
