- **The pre-push guard reminds you to review locally.** A completed
  `devloop review --local` (one that asked the model) records the commit it reviewed in
  the clone's git folder: the reviewer, base, time and number of finding threads, never
  the key, diff or findings. `devloop pr-open` reads it for a branch with no pull request
  yet: it warns when no review is recorded for any of the branch's own commits (those
  no other remote branch holds, up to 50), and notes how many commits ago the last one
  was. It never refuses a push and calls no
  model. The record is a note that a review ran, not proof.
