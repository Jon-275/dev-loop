- **The changelog, the benchmark's scorecards and session records are replaced whole.**
  `devloop changelog build` replaces the changelog whole, so a failed or interrupted build
  leaves it and every fragment as they were. The benchmark's scorecards are written under
  random names, so a link left in the output folder is never written through, and both are
  flushed to disk before either takes its name; session records are flushed to disk too.
