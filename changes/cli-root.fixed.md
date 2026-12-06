- **`--root` means one thing on every command.** Wherever it is taken it is the
  project's folder, relative to the current folder, links followed. `devloop run` and
  `devloop notes` now resolve it too, so what they print and record names the full
  folder. `devloop changelog check --root X` works, as does `changelog --root X check`.
  `devloop main-health --root X` now runs gh in X, so without `GH_REPO` it names X's
  repository (CI sets `GH_REPO`, so nothing changes there). The commands that parse
  their own arguments no longer carry a `--root` in the top-level parser they never
  read.
- **The commit-msg hook reads the clone's `devloop.toml` from any folder.** `devloop agent
  --commit-msg` reads the file at the top of the clone git names, not in the current
  folder, so a run from a subfolder adds the trailer when the project opts in; outside a
  clone it adds none and says so. Each git call stops after the local time limit and
  says git did not answer, never blocking the commit. `devloop agent --install` writes
  the hook whole and executable; a write that fails keeps the old hook and exits 2
  naming the file, not a traceback.
- **The `run.poll_seconds` refusal names its unit:** both values, in seconds.
