- **dev-loop's own CI uses fewer runner slots and finishes sooner.** The tests run in
  parallel (pytest-xdist), the two longest sync tests are split into cases, and the type
  checker's cache is restored on pull requests from what main saved (main itself starts
  from scratch). The documents-only answer, `devloop doctor` and the changelog check
  share one job, still reported as `hygiene / devloop doctor`, so an invalid changelog
  fragment now blocks the merge; `hygiene / Changes` and `hygiene / Changelog` are no
  longer separate checks. The council status no longer runs on a draft or on an edit that keeps the
  base. The shared workflows adopters call are unchanged.
