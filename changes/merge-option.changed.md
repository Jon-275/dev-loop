- **`devloop changes` and `devloop changelog check` take `--merge REV`, as `devloop size`
  does.** They read the pull request's merge `REV` (`REV^1..REV`) only as git objects,
  never the working tree, and accept `pull_request_target`. A merge that is not the
  event's pull request's, or a payload that cannot be read, is not judged: both exit 3,
  and `changes` answers `code=true`. `changes --merge` with a `[checks]` table is not
  judged either: its test selection still reads the working tree. Without `--merge`
  nothing changes.
