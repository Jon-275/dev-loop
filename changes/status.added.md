- **`devloop status`: one screen to start a session.** It prints the task to work on and
  its acceptance command, the tasks' figures, the branch's pull request, its unresolved
  review threads and failing checks, and the newest hand-off note, reading only. A part
  it could not read (no `GITHUB_TOKEN`, no network, a broken file) says "not read" with
  its reason and makes the exit code 3; it is never shown as none. `--json` prints one
  record. The new `session-start` skill makes it the first step of a session; a new
  project gets it by default, and an existing one adds `"session-start"` to
  `[skills] include` and runs `devloop sync` ([upgrading](docs/upgrading.md)).
