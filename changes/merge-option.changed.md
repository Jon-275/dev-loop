- **`devloop changes` and `devloop changelog check` take `--merge REV`, as `devloop size`
  does.** They read the pull request's merge `REV` (`REV^1..REV`) only as git objects,
  never the working tree, and accept `pull_request_target`. A merge whose second parent
  is not the event's pull request head is not judged: `changes` answers `code=true`, and
  `changelog check` exits 2. Without `--merge` nothing changes.
