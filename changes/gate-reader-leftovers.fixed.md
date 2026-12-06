- **The merge gate's full-run reader says "could not check" where it guessed.** Three
  cases failed closed before (none could pass a pull request) but gave the wrong reason or
  the wrong count. A comparison of a full run's commit with the default branch that was
  not one of GitHub's four answers read as "not on the default branch", so the gate could
  start another run and later say it "did not finish cleanly"; it is now "could not
  check", and the request asks for one commit and one file. The bind and test jobs were
  found by the end of their names, so `full / Not Every check` was taken for the test
  job; now the last ` / ` part of the name must be the job's name exactly. A test merge
  with no commit date counted every finished run of the head toward the start bound, so
  starts stopped early; the test merge's date, and the creation time of each finished run
  the bound may count, must now be in GitHub's form, or the gate says "could not check".
  The start-bound count changes only in that last case. Runs for this head but another
  tree are still counted without an id check (a known limit, for its own change).
