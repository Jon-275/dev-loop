- **A stalled `gh` or `git` stops and says so.** `devloop main-health`, `devloop council
  report --post` and `devloop ci-time` stop each `gh` or `git` call after a bound (30 s
  for `gh`, 5 s for local `git`) and exit 2 naming the command, instead of hanging until
  the job is killed or reading the silence as "not signed in" or "no origin". An empty
  or malformed answer for main's head is exit 2 too, not "main has moved on".
  `main-health` now reads every open `main-red` issue (it read only the first 100),
  matches the title exactly, names an extra open issue with the same title when red and
  closes them all when green, and runs one report at a time for each workflow, queued,
  so two runs no longer both open the issue.
