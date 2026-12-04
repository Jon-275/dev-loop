# 0019: Test lines count half toward the size limit

Status: accepted, 2026-12-03.

## Decision

Asked how test files should count toward the 800-line pull request limit, the owner
answered "Tests count half (Recommended)" on 3 December 2026. The option read: "Lines
in tests/ count 0.5; source and docs count fully; limit stays 800. Big test-only PRs
still get split."

This changes how a reported figure is computed (decision 0005: "Changing how a reported
figure is computed needs the owner's approval"), and the owner approved it with the
answer above.

## Why

The owner gave no reason with the answer. The question came from wave 2 of dev-loop's
own work: twice, tests or a test timeout were cut from a branch to keep it under 800
lines, and each cut cost a review round.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading:

- `devloop size` sorts each counted line by its file: a file matching `pr.test_paths`
  (default `["tests/*"]`, the same glob syntax as `pr.exclude`) is a test file. The
  figure judged against `pr.max_lines` is the other lines plus half the test lines,
  rounded up once on the test total, so splitting tests into more files never lowers it.
- Exclusion comes first: a file left out by `pr.exclude`, a sync copy or a marked block
  is left out, never halved.
- Every run prints both parts, the patterns used and the raw total (decision 0005), for
  example `Within the limit: 620 of 800 (source and docs 480 + tests 280 at half,
  rounded up).` Test files are marked `(tests, half)` in the largest-files list.
- In CI the patterns, like the limit, come from the base's `devloop.toml`, so a pull
  request cannot make its own files count half. In dev-loop itself the pull request's
  own size code judges it ([security model](../security.md#a-pull-request-does-not-choose-its-own-rules)).
- `tests/` means everything in that folder, the same as `tests/*`.
- The `pr.large_label` label works as before: it waives the limit for the figure judged.
- `pr.test_paths` refuses a pattern that does not start with a folder's own name
  (`*`, `**`, `*.py`), as it would halve every file or every source file.

## Scope

`devloop size`, locally (`--base`) and in CI, and every text that states the limit.
Halving is by path only: a file placed under a test path is halved whatever it holds,
and reviewers judge where a file belongs. `devloop metrics` is not changed: it reads
GitHub's added and deleted lines per pull request, not per file, so its count over the
limit stays the raw figure and says so.
