# dev-loop

dev-loop gives every coding agent in a project the same rules and the same review loop.
The rules live in one place, and git hooks and CI enforce them, so no agent can skip them.

It is for teams whose pull requests are written by coding agents: Claude Code, Codex,
Gemini CLI, Antigravity CLI, Cursor and Copilot. It runs on Linux and macOS, not Windows.

## Install

```bash
uv tool install git+https://github.com/Jon-275/dev-loop@v0.15.0
devloop --version    # devloop 0.15.0
```

## Quick start

```bash
cd your-project
devloop init               # devloop.toml, AGENTS.md, the skills and each tool's adapter
devloop doctor --check     # exit 0: nothing has drifted
devloop pr-open --install  # once per clone: never push to a merged pull request's branch
git add -A && git commit -m "chore: adopt devloop"
```

`init` writes `devloop.toml`, the managed blocks of `AGENTS.md`, `CLAUDE.md`,
`.gemini/settings.json`, a copy of each skill for each tool, and `.devloop/manifest.json`,
the list of files devloop wrote, so it never touches yours. Edit
`devloop.toml` and your own skills in `devloop/skills/`, then run `devloop sync`; never
edit a copy. Next, call the shared workflows from CI and require their statuses:
[adoption](docs/adoption.md).

## Commands

`devloop <command> --help` prints every flag; the linked page explains them.

- **Set up:** `devloop init`, `devloop sync`, `devloop doctor`, `devloop upgrade`
  ([upgrading](docs/upgrading.md)).
- **Before a push:** `devloop verify`, `devloop size --base origin/main`,
  `devloop pr-open`, `devloop review --local` ([model reviews](docs/review.md)).
  `devloop verify` runs every local gate the way CI does; in a stack, pass `--base` the
  branch below. It exits 0 when every gate ran and passed, 1 when one failed, 2 when
  `devloop.toml` cannot be read, 3 when none failed but one was not judged or skipped
  (so `--quick` exits 3 whenever it skips a gate), and 130 when interrupted. The
  pre-push hook `devloop pr-open` refuses a branch whose pull request merged or closed;
  `ALLOW_PUSH_TO_FINISHED_PR=1` pushes anyway.
- **Pull request checks in CI:** `devloop changes` ([quick and full checks](docs/checks.md)),
  `devloop changelog check|build`, `devloop labels`, `devloop gate`
  ([merge gate](docs/gate.md)), `devloop base` ([base check](docs/base-check.md)),
  `devloop main-health`.
- **Review feedback:** `devloop feedback`, `devloop lessons`, `devloop metrics`,
  `devloop ci-time` ([cost](docs/cost.md)).
- **Council:** `devloop council plan|check|library|add|report` ([the council](docs/council.md)).
- **The loop:** `devloop status`, `devloop tasks check|verify`, `devloop run`,
  `devloop notes add|show` ([the loop](docs/run.md)).
- **Agents:** `devloop hook pre-tool` ([permissions](docs/permissions.md)),
  `devloop agent --install` (the `Agent:` commit trailer), `devloop bench`
  ([benchmark](docs/benchmark.md)).
- **Releases:** `devloop release-notes` (a version's changelog section), `devloop release-due`
  (in CI, whether a push to main is a new version), `devloop release-wheel`.

## In CI

Shared workflows run the checks, so every project's CI runs the same code.
`devloop init --callers` writes the callers for most of them
([adoption](docs/adoption.md#let-devloop-init-write-the-callers)).

- [`pr-validation.yml`](.github/workflows/pr-validation.yml): doctor, changelog, and whether only documents changed, so the code checks can be skipped.
- [`pr-size.yml`](.github/workflows/pr-size.yml): the size limit.
- [`pr-hygiene.yml`](.github/workflows/pr-hygiene.yml): the two above in one workflow.
- [`drift-check.yml`](.github/workflows/drift-check.yml): doctor alone, for branch protection.
- [`review.yml`](.github/workflows/review.yml): one model review per job.
- [`unapprove.yml`](.github/workflows/unapprove.yml): removes the approval label from an outside pull request on each push.
- [`labels.yml`](.github/workflows/labels.yml): the `Review labels` status.
- [`gate.yml`](.github/workflows/gate.yml): the `Merge gate` status.
- [`gate-full.yml`](.github/workflows/gate-full.yml): the merge gate that also needs one full run.
- [`gate-bound.yml`](.github/workflows/gate-bound.yml): `gate.yml` with `actions: read`, for dev-loop's own callers only.
- [`gate-wake.yml`](.github/workflows/gate-wake.yml): starts the gate again when a full run reports.
- [`gate-refresh.yml`](.github/workflows/gate-refresh.yml): starts the gate again after a push to the default branch.
- [`full-checks.yml`](.github/workflows/full-checks.yml): every check once on a pull request's head, as `Full checks`.
- [`council.yml`](.github/workflows/council.yml): the `Council review` status.
- [`base.yml`](.github/workflows/base.yml): the `Base check` status.
- [`main-health.yml`](.github/workflows/main-health.yml): opens and closes a "main is red" issue.
- [`settings-check.yml`](.github/workflows/settings-check.yml): compares the GitHub settings with `devloop.toml`.
- [`metrics.yml`](.github/workflows/metrics.yml): the weekly metrics report.

## Documentation

Start with [concepts](docs/concepts.md), then [adoption](docs/adoption.md). The
[docs home](docs/index.md) maps every page. Build the site with `mkdocs build --strict`.

## Licence

Apache-2.0. See [LICENSE](LICENSE).
