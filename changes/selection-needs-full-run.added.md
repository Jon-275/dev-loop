- **Selection needs the full run.** `devloop doctor` warns about `[checks]` set without
  `gate.full_workflow`: without a full run, a selection could decide a merge.
  `docs/checks.md` describes the merge gate's part in the full run, the refresh and its
  cost, and the accepted limits.
