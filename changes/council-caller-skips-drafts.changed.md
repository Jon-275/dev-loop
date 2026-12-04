- **The council caller skips drafts.** `devloop init --callers` writes the council caller
  with an `if:` that runs no job on a draft, or on an edit that keeps the base (the
  owner's answer of 3 December 2026, "Yes, separate PR (Recommended)"). `devloop doctor`
  warns about a caller that skips drafts without the `ready_for_review` event. See
  [upgrading](docs/upgrading.md) for a caller you wrote yourself.
