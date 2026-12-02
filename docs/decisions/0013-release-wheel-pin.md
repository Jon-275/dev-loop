# 0013: Installing devloop by a release's pin, in the two workflows that hold a secret

Status: accepted, 2026-12-02.

## Decision

A release carries its wheel, and its notes end with the wheel's pin,
`dev-loop==X.Y.Z --hash=sha256:<64 hex digits>`. On 2 December 2026 the owner answered
three questions from the design of that work:

1. Refusing, in `review.yml` and `settings-check.yml`, a `devloop` input that is not the
   pin, `.` or a URL requirement: "Keep it".
2. The pin always downloads from `Jon-275/dev-loop`'s releases, so a fork cannot use it
   and keeps the URL form: "Accept".
3. Which workflows take the pin: "2 sites for now". Only the two workflows that hold a
   secret take it.

## Why

The two workflows that take a secret are where an install matters most. With the pin,
the job that holds the key builds nothing and asks no package index for anything: it
installs only the file whose hash the caller's own workflow names. An input a package
index would answer is refused there because the name `dev-loop` is not registered on
PyPI, so anyone could register it, and a wheel from an index needs no build, so no hash
would be checked.

## How to apply

The decision is the section above. What follows is how the code keeps it, and can
change without a new decision.

- The install step in `review.yml` and `settings-check.yml` takes three shapes of input:
  the pin, a URL requirement that is the whole input and starts with `git+https://`,
  `https://` or `dev-loop @ ` (with extras if any), or `.`. Anything else fails the step
  before anything runs, including a URL elsewhere in the input, such as in a marker,
  where uv would still take `dev-loop` from an index. The other 15 steps in the shared
  workflows that install devloop (14 `uv tool install`, 1 `uvx` in `drift-check.yml`)
  build from the input as before and do not take the pin.
- The pin's download URL is a function of the version only, under
  `https://github.com/Jon-275/dev-loop/releases/download/`.
- `devloop release-wheel` writes the pin into the notes; `release.yml` publishes the
  wheel with the tag and reads it back.
- `docs/security.md` ("The release's wheel") and `docs/upgrading.md` describe this.

## Scope

dev-loop's release, and every project that calls `review.yml` or `settings-check.yml`.
Not decided, and open: when the pin becomes the default (recommended: after one adopter
has installed by pin and the install step is one shared piece); turning on immutable
releases for dev-loop; attestations or
signing of the wheel; registering `dev-loop` on PyPI as a placeholder; refusing a wheel
URL with a `#sha256=` fragment, which uv does not check; and whether `release-due` should
fail, not say "not due", when the tag exists and the release or its wheel does not (a
publish whose reply was lost).
