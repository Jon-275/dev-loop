- **dev-loop's own changes, changelog and size checks are judged by the default branch.**
  They run on `pull_request_target` from the default branch's workflow and code, and read
  the pull request only as git objects, so its own code no longer runs them. A workflow
  the pull request adds can still post a check of the same name
  ([decision 0032](docs/decisions/0032-dev-loop-checks-from-the-default-branch.md)).
