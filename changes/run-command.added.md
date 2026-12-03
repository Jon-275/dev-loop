- **`devloop run`**: works through `.devloop/tasks.json` on your own machine. Each task
  gets an agent session in its own worktree, is judged by the loop itself (its
  acceptance command and the local gates, in a fresh checkout), opened as a pull request
  with your `gh` login and reviewed; every merge asks you on the terminal, and a run
  with no terminal never merges. A task that waits for you is set aside with its
  dependents, and `devloop run --release <id>` ends the wait. See `docs/run.md`.
