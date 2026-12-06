- **dev-loop's own changes, changelog and size checks are judged by the default branch.**
  They run on `pull_request_target` from the default branch's workflow and code, and read
  the pull request only as git objects. A pull request can't change the checks that judge
  it ([decision 0032](docs/decisions/0032-dev-loop-checks-from-the-default-branch.md)).
