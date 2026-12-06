- **The size check fails when it cannot read git.** In CI, `devloop size` passed, marked
  advisory, when git failed, did not answer or gave output it could not read, and when
  a shallow checkout stopped at HEAD. It now exits 3, not judged, and the `PR size` job
  fails, saying why; the `large-pr-approved` label does not change that. A pull request
  that adds a file name that is not UTF-8 now fails there until it is renamed.
  `devloop size --base` names git and its reason when git fails, and asks "is it
  fetched?" only when the base is not a commit here; it refuses a `--base` that starts
  with `-` ([decision 0030](docs/decisions/0030-size-fails-closed-on-git.md)).
