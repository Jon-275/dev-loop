- **The merge gate can need one verified full run.** With `[gate] full_workflow` set and
  `gate-full.yml` called in place of `gate.yml`, the strict lane passes only on a run of
  that workflow, started from the default branch at a commit it contains, that names the
  pull request, its head and its current test-merge tree, and passed. The gate starts
  the run when the reviews are done (a job that holds only `actions: write` and
  `pull-requests: read`, and starts nothing once the head or test merge has moved), never trusts
  a `Full checks` status, and never starts a run again after one failed.
  A start that fails posts a failure while the gate's newest status on the head is
  still its own (the refresh retries it), and a second start finds the first run.
  `gate-wake.yml`, as the last job of the full-checks caller, starts the gate again when
  the run has reported, and `gate-refresh.yml` starts it again on each push to the
  default branch for pull requests whose result may be stale. Unset, the gate is as
  before.
  The gate judges a run by its bind and test jobs, reads the workflow file at the
  run's commit, and bounds how many runs it starts for one head.
