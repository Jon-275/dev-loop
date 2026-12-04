- **`devloop ci-time`.** Reads a repository's newest completed workflow runs and shows,
  per job, how long it waited for a runner and how long it ran, and the share of job
  time spent waiting. It says whether fewer, larger jobs or fewer tests per push would
  save more. Every job or run it leaves out is counted and named.
