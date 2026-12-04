- **The replay names no project of its own.** `replay.yml` takes the source repository
  as a required `repository` input (owner/name, no default) and reads it with the
  `REPLAY_READ_TOKEN` secret, in place of a fixed repository and `GTM_READ_TOKEN`.
  `scripts/replay.py` takes `--source DIR` in place of `--gtm DIR`, and its report says
  "the source".
  Manual step: create the `REPLAY_READ_TOKEN` secret before running the replay again.
