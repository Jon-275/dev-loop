- **The merge gate's full-run reader says "could not check" where it guessed.** The
  bind and test jobs were found by the end of their names, so a job such as
  `full / Not Every check` could stand in for the test job, and with a passing result
  the gate passed. Only a maintainer could cause this, since the job must be in the
  default branch's workflow file; now the last ` / ` part of the name must be the job's
  name exactly. A comparison of a full run's commit with the default branch that was not
  one of GitHub's four answers read as "not on the default branch": the gate could start
  another run and later say it "did not finish cleanly", or pass on another, verified run
  beside it. Such an answer on any run named for this tree is now "could not check" and
  blocks a pass, and the request asks for one commit and one file. A test merge with no
  commit date counted every finished run of the head toward the start bound, so starts
  stopped early (never a pass); the test merge's date, and the creation time of each
  finished run the bound may count, must now be in GitHub's form, or the gate says
  "could not check". The start-bound count changes only in that last case. Runs for this
  head but another tree are still counted without an id check (a known limit, for its
  own change).
