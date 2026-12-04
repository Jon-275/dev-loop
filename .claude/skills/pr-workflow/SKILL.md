---
name: pr-workflow
description: Take one change from a fresh branch to a merged pull request (worktree, gates, PR, one push per review round, merge only when every check is green and every thread labelled). Use for any code or docs change; not for a change over the size limit (split-stack) or for answering review threads (address-review).
---

# Pull request workflow

One concern per pull request. CI enforces every gate below; this skill is the order that
gets a change through them first time.

## Steps

1. **Start clean.** Fetch, then create a worktree on a new branch from the default branch:
   `git worktree add -b <type>/<slug> .worktrees/<slug> origin/main`. Never commit to the
   default branch, and never switch the branch of a checkout another agent is using.
2. **Read first.** Run the `lessons-intake` skill for the area you are changing. For a
   tier-1 or tier-2 change, design it with the council before writing it
   (`council-build`).
3. **Tests first.** Write the test that fails without the change, watch it fail, then make
   it pass. A stateful change follows the `stateful-change` skill.
4. **Run the gates** with `devloop verify` until it exits 0. It runs the project's
   gates from `[verify]` in `devloop.toml`, then `devloop doctor --check`,
   `devloop changelog check` and `devloop size`, and prints one line per gate with its
   real exit code. While iterating, `devloop verify --quick` skips the slow gates; it
   exits 3 when it skipped a gate (not a pass) and 0 only when nothing was skipped and
   every gate passed. Run it in full before you push. Exit 3 is never a pass: read which
   gate was not judged. In a stack, add `--base <the branch below>` so the size is this
   branch's own. If `[verify]` in `devloop.toml` lists no commands, `devloop verify`
   never exits 0 (3 at best, 1 if a built-in gate fails), because the project's own
   gates were not run: list them there
   (`commands`, see the configuration docs' `[verify]` section). Until then, and
   without `devloop verify`, run each gate listed under "Commands" in `AGENTS.md` one
   by one so you see its own exit code. Do not pipe a gate through a filter and
   trust the last line: `pytest | tail -3` exits 0 when the tests fail.
5. **Add a changelog fragment** under the changelog folder (`changes/` by default), named
   `<slug>.<section>.md`, and check it with `devloop changelog check`.
6. **Check the size** with `devloop size --base origin/main`, which counts the committed
   branch with the same exclusions CI uses, test lines (`pr.test_paths`) at half. Over
   `pr.max_lines`, stop and run `split-stack`. Never cut a test to fit: split the branch.
7. **Prove it** twice before opening:
   - Revert the fix in a scratch copy, keep the new test, and watch the test fail. A
     test that still passes proves nothing.
   - Look at what a user would see, not only at the tests: render the page, run the
     command, open the report.
8. **Review locally** with the `review-locally` skill and fix what it finds. Do not skip
   it: `devloop pr-open` warns on the first push of a branch whose commit has no
   recorded `devloop review --local`.
9. **Commit** with a conventional message (`feat:`, `fix:`, `docs:`, `chore:`), then run
   `devloop pr-open` before pushing: never push to a branch whose PR already merged or
   closed. `devloop pr-open --install` makes git run it on every push.
10. **Open the PR** with `gh pr create --body-file <file>` (write multi-line bodies and
    comments to a scratch file rather than a shell heredoc so backticks and quotes are
    never expanded). Say what changed and why; for a stateful change, put the states,
    identities and invariants in the description.
11. **Review rounds** follow the `address-review` skill: wait for every reviewer, answer
    every thread, push once.
12. **Merge** only when the required checks pass and every thread is resolved with a
    labelled reply. Merge with a merge commit. In a stack, move the next PR's base to the
    default branch before deleting the merged branch.

## When not to use

- A change over the size limit: plan the stack first with `split-stack`.
- Releasing a version: use `release`.
- Never bypass a gate (`--no-verify`, skipping a check): fix what it reports.
