- **`full-checks.yml`: every check once on a pull request's exact head.** A shared
  workflow, started by `workflow_dispatch` on the default branch, that binds the run to
  the pull request's current head and test merge, runs the project's commands with only
  a read token (no secret, no OIDC token, no cache restored or saved), and posts `Full
  checks` from a job with no checkout. A run whose head or test merge has moved posts
  nothing; a cancelled or timed-out job otherwise is a failure. dev-loop calls it from
  `pr-full-checks.yml`; nothing starts it yet but a maintainer.
