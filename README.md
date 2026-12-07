# dev-loop

A standard review and delivery loop across coding agents. Review rules come from one
source and are enforced in CI.

It works with Claude Code, Codex, Gemini CLI, Antigravity CLI, Cursor and Copilot.

devloop runs on Linux and macOS only. It uses `fcntl` locks, process groups (`killpg`),
`O_NOFOLLOW` and `/bin/sh`, which Windows does not have.

## How it works

- **One source.** Rules live in `AGENTS.md` and skills in one folder. devloop copies
  them to where each tool looks.
- **Enforced in CI.** Git hooks and CI check the rules, so no tool can skip them
  ([decision 0001](docs/decisions/0001-enforce-in-git-and-ci.md)).
- **No drift.** `devloop doctor --check` fails when a copy differs from its source.

## Get started

```bash
uv tool install git+https://github.com/Jon-275/dev-loop@v0.14.0
cd your-project
devloop init              # set up the project
devloop doctor --check    # check nothing has drifted; run this in CI
```

## Commands

- `devloop --version`: print the installed version, as `devloop X.Y.Z`.
- `devloop init`: create `devloop.toml` and set up the project.
- `devloop sync`: update every copy from its source. Edit the source, never a copy.
- `devloop doctor [--check]`: list any problems. `--check` exits 1 if there are any.
- `devloop upgrade [--dry-run]`: move every devloop pin to the installed release ([upgrading](docs/upgrading.md#devloop-upgrade)).
- `devloop doctor --repo OWNER/NAME [--json]`: compare the repository's live GitHub
  settings with `[github]` in `devloop.toml`, read-only. Each setting is ok, differs or
  not judged; the exit code is 1, or 3 when something could not be judged
  ([GitHub settings](docs/github-settings.md)).
- `devloop size`: in CI, count a pull request's changed lines and fail one over
  `pr.max_lines`, unless it has the `pr.large_label` label. Skill copies and the paths
  in `pr.exclude` are not counted, and lines in `pr.test_paths` (default `tests/*`)
  count half ([decision 0019](docs/decisions/0019-tests-count-half.md)); both parts and
  the raw total are printed. A size git could not read, or any doubt about the pull
  request (not its merge ref, another event, labels that cannot be read), is not judged
  and fails, exit 3; it measures a pull request on `pull_request`, so do not trigger it
  on `merge_group`, where it is not judged ([decision 0030](docs/decisions/0030-size-fails-closed-on-git.md)). No
  `.gitattributes` changes the count, and a binary file's lines are counted as text
  ([decision 0031](docs/decisions/0031-size-counts-every-file.md)); it needs git 2.41.
  `devloop size --base origin/main` measures the committed branch locally, the same way.
- `devloop verify [--quick] [--base REF]`: run every local gate the way CI runs it:
  the project's commands in `[verify]` (lint, types, tests, the docs build), then
  `devloop doctor --check`, `devloop changelog check` and `devloop size --base`. Each
  gate prints its own output and one line with its real exit code; the exit is 1 if any
  failed, 3 if none failed but one was not judged or skipped (`--quick` skips the gates
  marked `slow`, so it exits 3 when it skipped one), 2 if `devloop.toml` cannot be read, 130 if interrupted, and 0 only
  when every gate ran and passed. In a stack, pass `--base` the branch below.
- `devloop changelog check|build`: check the changelog fragments in `changes/`, or add
  them to `CHANGELOG.md` (see [changes/README.md](changes/README.md)).
- `devloop release-notes [--version X.Y.Z]`: print a version's section of `CHANGELOG.md`,
  as its release notes. `devloop release-due`: in CI, on a push to main, say whether the
  commit set a new version to tag and publish ([release.yml](.github/workflows/release.yml)).
  `devloop release-wheel`: in CI, record the wheel built for that release, its SHA-256
  and the line that pins it.
- `devloop changes`: in CI, say whether a pull request changes only documentation, so
  the code checks can be skipped; with `[checks]`, also which tests its push needs, read
  from the module import graph ([quick and full checks](docs/checks.md)).
- `devloop pr-open [branch ...]`: refuse to push to a branch whose pull request has
  already merged or closed. It also refuses when git fails (outside a repository, a
  remote that is not there). Set `ALLOW_PUSH_TO_FINISHED_PR=1` to push anyway.
  `devloop pr-open --install` makes it git's pre-push hook, once per clone. For a
  branch with no pull request yet it also warns, never refusing, when no
  `devloop review --local` is recorded for the pushed commit ([local review](docs/review.md#locally)).
- `devloop main-health`: after a push to main, open a "main is red" issue for a failing
  workflow and close it when the workflow passes again.
- `devloop review --provider NAME`: review a pull request with a model and post each
  blocking finding as a thread (P3 findings go in the summary only). `--local` reviews
  the current branch and prints the findings. See [docs/review.md](docs/review.md).
- `devloop feedback`, `devloop labels`, `devloop lessons`: collect labelled review
  findings, require a label on every finding thread, and rank the bug classes review
  found into the rules every agent reads ([concepts](docs/concepts.md)).
- `devloop gate --pr N --repo OWNER/NAME`: in CI, post the one `Merge gate` status: a
  pull request of documents only waits for no reviewer, any other needs every review on
  its head ([merge gate](docs/gate.md)).
- `devloop base --pr N --event ACTION --head SHA --base SHA --base-ref NAME`: in CI, post the `Base check`
  status: whether a head's checks ran against a base the pull request's base contains.
- `devloop metrics [--days N]`: the review loop's figures for the pull requests merged in
  a window, per authoring tool. `devloop agent --install` adds the `Agent:` trailer.
- `devloop ci-time [--runs N] [--workflow FILE]`: how much of recent CI job time was spent
  waiting for a runner rather than running ([cost model](docs/cost.md#waiting-or-running)).
- `devloop council plan|check|library|add|report`: the council's role cards, and the
  `Council review` verdict for a change ([the council](docs/council.md);
  [skills](docs/skills.md): `council-design`, `council-build`, `council-review`).
- `devloop notes add|show`: append a hand-off note for the branch to `.devloop/notes/`
  in the main checkout (never committed), or print the newest ones for the next session
  ([notes](docs/notes.md)).
- `devloop hook pre-tool`: a Claude Code hook that refuses every tool call
  `[agents.permissions]` does not allow, and fails closed ([agent permissions](docs/permissions.md)).
- `devloop bench`: run a coding agent on the conformance benchmark's tasks, on your own
  machine only ([benchmark](docs/benchmark.md)).
- `devloop tasks check|verify`: validate a plan's task file, `.devloop/tasks.json`, and
  name every problem; or run each task's acceptance command on a clean commit and record
  the result, on your own machine only ([task file](docs/tasks.md)).
- `devloop status`: one read-only screen to start a session: the task to work on, the
  branch's pull request, its checks and threads, and the last note ([status](docs/status.md)).
- `devloop run`: work through the task file with a coding agent, one task at a time, to
  pull requests it merges (by default tiers 2 and 3, when you type yes), within a budget,
  on your own machine only ([the loop](docs/run.md)).

This list is a summary: `devloop <command> --help` prints every flag of a command, and
the page linked from it explains them.

Full documentation: [concepts](docs/concepts.md), [adoption](docs/adoption.md),
[configuration](docs/configuration.md) and [skills](docs/skills.md). Build it with
`mkdocs build --strict`.

## In CI

Shared workflows run the checks, so every project's CI calls the same code:

- [`pr-validation.yml`](.github/workflows/pr-validation.yml): `devloop doctor --check`,
  `changelog check --pr` and `changes`, on code events. Its `code` output is `"false"`
  for a docs-only pull request, so the caller can skip its code checks.
- [`pr-size.yml`](.github/workflows/pr-size.yml): `devloop size`, from a separate caller
  that also runs when a label is added or removed.
- [`pr-hygiene.yml`](.github/workflows/pr-hygiene.yml): the two above in one workflow,
  for callers that already use it.
- [`full-checks.yml`](.github/workflows/full-checks.yml): every check once on a pull
  request's exact head merged with the default branch, started by `workflow_dispatch` on
  the default branch; posts `Full checks` ([quick and full checks](docs/checks.md)).
- [`gate-full.yml`](.github/workflows/gate-full.yml): `gate.yml`'s gate with the
  full-run requirement (`[gate] full_workflow`): it reads the full-checks runs and starts
  one when due ([quick and full checks](docs/checks.md)).
- [`gate-bound.yml`](.github/workflows/gate-bound.yml): `gate.yml` word for word with
  `actions: read`, for dev-loop's own callers only: its gate may read workflow runs, to
  check where dev-loop's own checks came from (decision 0032). Adopters keep `gate.yml`.
- [`gate-wake.yml`](.github/workflows/gate-wake.yml): the last job of a full-checks
  caller, with `gate-full.yml`: starts the gate again once the full run has reported.
- [`gate-refresh.yml`](.github/workflows/gate-refresh.yml): on a push to the default
  branch, starts the gate again for pull requests whose full run's tree may have changed.
- [`drift-check.yml`](.github/workflows/drift-check.yml): the standalone doctor check for branch protection,
  called separately from label events.
- [`review.yml`](.github/workflows/review.yml): `devloop review`, one job per reviewer,
  from a caller on `pull_request_target`.
- [`unapprove.yml`](.github/workflows/unapprove.yml): removes the approval label from an
  outside pull request on every push, so new commits are looked at before they are reviewed.
- [`labels.yml`](.github/workflows/labels.yml): `devloop labels`, the `Review labels`
  status, after the review jobs and on every review reply.
- [`gate.yml`](.github/workflows/gate.yml): `devloop gate`, the one `Merge gate` status,
  as the last job of the review and labels callers.
- [`council.yml`](.github/workflows/council.yml): the `Council review` status, pending
  while a pull request's tier needs a council review.
- [`base.yml`](.github/workflows/base.yml): `devloop base`, the `Base check` status:
  whether a head's checks ran against a base the pull request's base contains.
- [`main-health.yml`](.github/workflows/main-health.yml): `devloop main-health`, as the
  caller's last job on every push to main.
- [`settings-check.yml`](.github/workflows/settings-check.yml): `devloop doctor --repo`
  on a schedule; one issue while the repository's settings differ from `devloop.toml`.
- [`metrics.yml`](.github/workflows/metrics.yml): `devloop metrics`, from a weekly
  schedule.

`devloop init --callers` writes a caller for each name you give it
([adoption](docs/adoption.md#let-devloop-init-write-the-callers)). This repository's own
callers show each one:

| `--callers` name | Calls | This repository's caller |
|---|---|---|
| `validation` | `pr-validation.yml` | [`ci.yml`](.github/workflows/ci.yml)'s `hygiene` job runs the layout check; [`repository-pr-checks.yml`](.github/workflows/repository-pr-checks.yml) runs the documents-only answer and the changelog check on `pull_request_target`, from the default branch ([decision 0032](docs/decisions/0032-dev-loop-checks-from-the-default-branch.md)) |
| `size` | `pr-size.yml` | [`repository-pr-size.yml`](.github/workflows/repository-pr-size.yml) runs the same check on `pull_request_target`, from the default branch ([decision 0032](docs/decisions/0032-dev-loop-checks-from-the-default-branch.md)) |
| `drift` | `drift-check.yml` | [`repository-drift.yml`](.github/workflows/repository-drift.yml) |
| `council` | `council.yml` | [`council-trusted.yml`](.github/workflows/council-trusted.yml) |
| `base` | `base.yml` | [`base-trusted.yml`](.github/workflows/base-trusted.yml) |
| `metrics` | `metrics.yml` | [`metrics-weekly.yml`](.github/workflows/metrics-weekly.yml) |
| `settings` | `settings-check.yml` | [`settings-weekly.yml`](.github/workflows/settings-weekly.yml) |
| `reviews` | `unapprove.yml`, `review.yml`, `labels.yml`, `gate.yml` | [`review-trusted.yml`](.github/workflows/review-trusted.yml) |
| `review-replies` | `labels.yml`, `gate.yml` | [`labels-replies.yml`](.github/workflows/labels-replies.yml) |

init does not write a caller for the rest. Here,
[`pr-full-checks.yml`](.github/workflows/pr-full-checks.yml) calls `full-checks.yml`, and `ci.yml`
calls `main-health.yml` as its last job on a push to main.
[`release.yml`](.github/workflows/release.yml) and [`replay.yml`](.github/workflows/replay.yml) are this repository's
own workflows and call no shared one.

## What `init` writes

| File | Purpose |
|---|---|
| `devloop.toml` | Project settings |
| `AGENTS.md` | Shared rules. devloop updates the marked blocks; the rest is yours |
| `CLAUDE.md` | Points Claude Code at `AGENTS.md` |
| `.gemini/settings.json` | Points Gemini CLI at `AGENTS.md` |
| `.claude/skills/`, `.agents/skills/`, `.github/skills/` | Skill copies for each tool |
| `.devloop/manifest.json` | The files devloop wrote, so it never touches yours |

Your own skills go in `devloop/skills/<name>/SKILL.md`. Where each tool looks:
[docs/tool-matrix.md](docs/tool-matrix.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE).
