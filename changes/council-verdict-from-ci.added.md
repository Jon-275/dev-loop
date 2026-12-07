- **dev-loop posts its council verdicts from CI.** A new `council-verdict.yml`, started
  with `workflow_dispatch` on the default branch, posts the `Council review` verdict with
  the Actions token, so `main`'s required check can be bound to GitHub Actions
  (decision 0035). The report is a comment on the pull request by the person who
  dispatches the run, checked by its hash; a refused run posts nothing. The docs and the
  `council-review` skill say how to post from CI where the check is bound to GitHub
  Actions; other projects keep `devloop council report --post` until they bind it.
