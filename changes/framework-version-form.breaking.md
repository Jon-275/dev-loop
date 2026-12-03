- **A malformed `framework.version` is refused when `devloop.toml` loads.** A value that
  is not two numbers, `"X.Y"`, used to load and was reported only by `devloop doctor`;
  now every command refuses it with exit 2, CI's review, labels, gate, council and base
  jobs included. Fix the value on the default branch before upgrading
  ([upgrading](docs/upgrading.md)).
