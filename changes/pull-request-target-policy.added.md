- **`devloop doctor --repo` checks the Actions policy for `pull_request_target`.** A new
  line, `pull_request_target_allowed`, names each workflow of the checkout on that event
  that no active repository policy allows, in a public repository, where GitHub has not
  started such workflows without one since 2 December 2026. It is "not judged" when the
  policies cannot be read (GitHub answers them only to a token with Administration
  write), a policy has a rule it does not read, or two policies disagree. The callers `devloop init` writes on that event say so in a
  comment (so the next `devloop init --callers` updates the `base`, `council` and
  `reviews` callers it wrote), and the 0.13 to 0.14 upgrade note names every caller on the event
  ([GitHub settings](docs/github-settings.md#check-the-settings)).
  The settings-check workflow passes `--informational pull_request_target_allowed`, as
  its token can never read the policies: there the line is reported but its "not
  judged" does not count, while `devloop doctor --repo` run locally still exits 3 for it.
  `--json` records gain `informational`.
