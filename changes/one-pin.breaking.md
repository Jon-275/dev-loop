- **One pin.** `devloop doctor` holds every place a project names devloop to the ref its
  workflows call: one commit or release tag across all workflows (a branch is a
  problem), each calling job's `devloop` input at that same ref (or the release's wheel
  pin, only where decision 0013 allows it), and a tag or wheel pin of the same minor as
  `framework.version`. A workflow it cannot read for this is named, never skipped.
  `devloop init --callers` now also names a caller it did not write that is pinned to a
  branch.
