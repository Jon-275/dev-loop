- **Council cards name decisions 0008 and 0009; trusted-workflow docs name the right
  branch.** dev-loop's own role cards now enforce decision 0008 (a review GitHub would
  not take is kept on the run page: llm-apps, operability, security) and 0009 (one
  outside model reviewer here: ci-workflows, public-api), which no card named, so no
  council role was told to check them. The comments and docs that said
  `pull_request_target` runs the base branch's copy of a workflow, or reads the base
  branch's checkout, now say the default branch's: GitHub runs that event from the
  default branch whatever the pull request's base, and `github.sha` is its tip.
