# 0014: Task records live outside the committed task file

Status: accepted, 2026-12-02.

## Decision

What devloop records about a task (its state, its last pass, a regression) is kept
outside the committed `.devloop/tasks.json`, in the clone's git common directory
(`<git common dir>/devloop/task-records.json`). The task file holds only definitions,
written by people in reviewed commits; devloop never writes it.

The owner was asked, on 2 December 2026, whether task state may live outside the
committed `tasks.json`, in the git common directory, so that state never dirties the
work tree and an agent cannot commit a forged "passed". The answer was "Keep outside".

## Why

The question gave two reasons, and the answer kept both: recording a result never
changes a tracked file, so verifying never dirties the tree it judges; and no commit can
carry a "passed", so a pass cannot arrive through a pull request. The owner gave no
further reason.

This departs from the plan's first wording for item 13, which put state in `tasks.json`.

## How to apply

- Only `devloop.task_store.read_records` and `update_record` know the records' path.
- Nothing writes `.devloop/tasks.json`; a check or a test that finds devloop writing it
  is a finding.
- The records are not tamper-proof: anyone who can write the clone can write them, and
  `docs/tasks.md` says so. A fresh clone has no records, so every task there is `todo`.

## Scope

Task state for `devloop tasks` and the loop that reads it. It does not decide where
acceptance commands may run: refusing to run them in GitHub Actions is current
behaviour, not an owner decision, and is open.

## Date and source

2 December 2026, the owner's answer "Keep outside" to the question above, put to them by
the main session during the `tasks-file` stream's review.
