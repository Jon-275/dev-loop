- **`devloop status` gives up on GitHub sooner.** It has its own budget for GitHub's
  failures, 1 retry and 45 seconds, instead of the short jobs' 4 retries and 120 seconds,
  as the owner decided (decision 0012). With no network a session's first step is told
  "not read" after one 15-second wait.
