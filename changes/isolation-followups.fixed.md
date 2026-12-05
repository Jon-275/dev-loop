- **A box's import and git reads keep their promises.** An import whose git times out,
  or whose disk fails, once the ref transaction is sent now raises `Unsettled`, not a
  refusal: the refs may have moved, so the caller re-reads `run/<task>`. A refusal still
  writes no ref. Plain's git reads its output against a deadline, so a process that left
  git's group (`setsid`) and holds the output no longer outlasts the time limit, and git
  is killed in the calling thread before it is reaped.
