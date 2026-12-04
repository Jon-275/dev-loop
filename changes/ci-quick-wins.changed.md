- **dev-loop's own CI uses fewer runner slots and finishes sooner.** The tests run in
  parallel (pytest-xdist), the two longest sync tests are split into cases, and no job
  restores or saves a cache (a full run's code could write one). The documents-only
  answer, `devloop doctor` and the changelog check share one job, still reported as
  `hygiene / devloop doctor`, so an invalid changelog fragment, or a failure of the
  documents-only answer, now blocks the merge; each of the three still runs when one
  before it failed. `hygiene / Changes` and `hygiene / Changelog` are no longer separate
  checks. The council status no longer runs on a draft or on an edit that keeps the
  base. The shared workflows adopters call are unchanged.
