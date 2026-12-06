- **The size check fails on any doubt about the pull request.** In CI, `devloop size`
  passed with a note when the labels of a pull request over the limit could not be read,
  when a re-run had only the event payload's stale labels, on an event other than
  `pull_request` that carries a pull request (`issue_comment`, `workflow_run`, the check
  events, `merge_group`), and when HEAD was not this pull request's merge ref. Each
  now exits 3, not judged, and the `PR size` job fails, saying why. A consumer whose size
  job checks out something other than the merge ref, or runs on another pull request
  event, goes from green to red. Only `push`, `schedule`, `workflow_dispatch`,
  `release` and `create`, with a readable payload naming no pull request, still pass;
  every other event, `merge_group` included, is not judged. `pull_request_target` is measured, and `devloop size --merge REV` measures the
  merge `REV` rather than HEAD. A git timeout no longer says a re-run will help when the
  file cannot be diffed in time
  ([decision 0030](docs/decisions/0030-size-fails-closed-on-git.md)).
