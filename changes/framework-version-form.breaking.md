- **A malformed `framework.version` is refused when `devloop.toml` loads.** A value that
  is not two numbers, `"X.Y"`, used to load and was reported only by `devloop doctor`;
  now every command that reads the settings refuses it with exit 2, and doctor reports
  it. In CI the review, labels, merge gate and council jobs post a failure saying the
  check could not run, and the hygiene, size and drift jobs fail. Fix the value on the
  default branch before upgrading ([upgrading](docs/upgrading.md)).
