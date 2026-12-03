- **`devloop status` gives up on GitHub sooner.** It has its own budget for GitHub's
  failures, 1 retry and 45 seconds, instead of the short jobs' 4 retries and 120 seconds,
  as the owner decided (decision 0012). Each of its requests times out after 14 seconds
  per socket operation instead of 30, so the one retry fits after an attempt that timed
  out. With no network a session's first step is told "not read" after one try, a
  15-second wait and one more try: about 43 seconds when both attempts time out.
