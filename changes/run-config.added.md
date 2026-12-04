- **`[run]` in `devloop.toml`, and decision 0017.** The budget, stop rules, time limits and
  merge authority of the coming `devloop run`, with the owner's numbers as defaults (3
  sessions and 2,000,000 weighted tokens per task, cache reads counting a tenth, stop
  after 2 sessions with no progress, a 20-minute silence limit, merge tiers 2 and 3
  only). `run.merge_tiers` cannot name tier 1, and `run.base` must be a branch name git
  allows. dev-loop's own `[tiers]` now put the loop's code (`src/devloop/run/`,
  `session.py`, `task_*.py`) in tier 1.
