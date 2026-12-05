- **`devloop run`**: works through `.devloop/tasks.json` on your own machine. Each task
  gets an agent session in its own worktree, is judged by the loop itself (its
  acceptance command and the local gates, in a fresh checkout), opened as a pull request
  with your `gh` login and reviewed; with the default settings every merge asks you on
  the terminal (`run.confirm_tiers`), and a merge that asks never happens with no
  terminal. A task that waits for you is set aside with its dependents, and
  `devloop run --release <id>` ends the wait. See `docs/run.md`.
