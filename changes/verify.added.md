- **`devloop verify`.** One command runs every local gate the way CI runs it: the
  project's own commands from the new `[verify]` section of `devloop.toml` (lint, types,
  tests, the docs build), then `devloop doctor --check`, `devloop changelog check` and
  `devloop size --base`. Each gate prints its output and one line with its real exit
  code. The exit is 1 if any gate failed, 3 if none failed but one was not judged (it
  could not start, timed out or was killed) or skipped (`--quick` skips the gates marked
  `slow`), and 0 only when every gate ran and passed. The `pr-workflow` and
  `review-locally` skills use it.
