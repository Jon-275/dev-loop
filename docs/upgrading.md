# Upgrading

This page moves a project to a new devloop release. Upgrade in a pull request of its own.

## How to upgrade

`devloop upgrade` does steps 2 to 4 for you ([below](#devloop-upgrade)). By hand:

1. Install the new release:
   `uv tool install --force git+https://github.com/Jon-275/dev-loop@v<version>`.
   `devloop --version` prints the installed one.
2. Set `framework.version` in `devloop.toml` to its first two numbers, such as `"1.4"`
   for 1.4.2. Any other form, such as `"1.4.2"`, does not load.
3. Point every shared workflow call and its `devloop` input at the new ref. In a job that
   installs by hash, the input is the new release's wheel pin
   ([security](security.md)). For callers `devloop init --callers` wrote, run the same
   command again with the new ref ([adoption](adoption.md#let-devloop-init-write-the-callers)).
4. Run `devloop sync`. It rewrites the managed blocks of `AGENTS.md`, the skills and the
   adapters, and leaves your own text and skills alone.
5. Apply the notes below for each version you cross, and the changelog's "Breaking
   changes".
6. Run `devloop doctor --check` and the project's own gates, then commit it all together.

## `devloop upgrade`

Run it from the project's root, with the new release installed:

```bash
devloop upgrade --dry-run          # print what it would write
devloop upgrade --ref <commit>     # the release's commit, when the install records none
```

It moves the project to the installed release, in this order:

1. Renders every caller `devloop init --callers` wrote again, at the release's commit.
   In other workflows that name `Jon-275/dev-loop`, it moves only the refs.
2. Runs `devloop sync`.
3. Prints the sections of this page between the old release and the new one. It does
   not check that you applied them.
4. Sets `framework.version` to the new minor version, the only line of `devloop.toml` it
   changes.

The old release is the lowest one the project names, in `framework.version` or a release
tag in the workflows. If the callers move from a commit and `framework.version` is
already new, the old release is not known, and the steps are not judged.

| Exit | Meaning |
|---|---|
| 0 | done, with no steps to apply; or a `--dry-run` that was not refused |
| 1 | refused; nothing was written |
| 2 | could not run, such as a `devloop.toml` that does not load |
| 3 | done, but it printed steps to apply by hand, or something is not judged |

It refuses, before it writes anything, and names each file:

- a `--ref` that is not a 40-character commit or a release tag;
- a release tag in the workflows newer than the installed release or the target tag,
  and a `framework.version` newer than the installed release;
- a workflow init did not write, when moving its refs would not leave one pin: the
  workflows name more than one old ref or a branch, or it installs by a wheel pin. Move
  it by hand, or write it again with `devloop init --callers`;
- a caller the new templates cannot render;
- a `devloop.toml` that is a link, or whose version is not one `version = "X.Y"` line
  under `[framework]`; a workflow folder reached through a link; or a
  layout `devloop sync` refuses.

It reads nothing from the network. It does not install devloop, commit, or update a
wheel pin: copy the pin from the release notes. If it stops part-way, run it again: it
keeps the old release in `.devloop/upgrade.json` until it has printed the steps.

## From 0.15 to 0.16

- **A council report must name `base`.** `devloop council report --post` exits 2 for a
  report with no `base` and posts nothing, whatever the tier
  ([decision 0034](decisions/0034-report-requires-base.md)). Add `base` only if the plan
  output or notes from the review show the merge base the council read. Otherwise run
  `devloop council plan` again, review the files your review did not read, and write a
  new report. Never take `base` from a plan run after the review.
- **Old "base not named" verdicts are judged again.** A `Council review` that an older
  devloop posted from a report with no `base` ("safe: base not named, …") goes back to
  pending the next time CI runs on that head. It stays until then: after moving the
  `council.yml` pin, re-run the council job on each open pull request whose status says
  `base not named`, then post a report that names `base`.
- **`devloop council report` without `--post` never passes such a report.** A report
  with no `base` is pending (exit 1), and so is any report judged with `--paths`, which
  compares no merge base. Run it without `--paths` to judge.
- Move the `council.yml` pin and the devloop you post with together: an older CI keeps
  "base not named" verdicts.

## From 0.14 to 0.15

Fix `framework.version` first, then move the pins.

- **`framework.version` must be `"X.Y"`.** A value such as `"0.14.0"`, `"v0.14"` or
  `"latest"` does not load: every command that reads `devloop.toml` exits 2. In CI the
  review, labels, merge gate and council jobs post a failure, and the hygiene, size and
  drift jobs fail. The review, labels, merge gate and council jobs read the default
  branch's `devloop.toml`, the changes, size and changelog checks the pull request's base,
  and the doctor and drift jobs the pull request's own file, so fix the value on
  the default branch first, in its own pull request, while the old release is still
  pinned. If the pins moved first, that pull request fails too: an administrator merges
  it past the required statuses. `Base check` is not affected: `devloop base` reads no
  `devloop.toml`.
- **`devloop base` takes no `--root`.** A call that passes it exits 2, and the
  `Base check` posts a failure. Remove `--root` from any workflow or script of yours that
  runs `devloop base`; `base.yml` does not pass it
  ([decision 0028](decisions/0028-base-takes-no-root.md)).
- **`devloop council library` takes no `--root`.** A call that passes it exits 2. Drop
  `--root`; the list is the same ([decision 0029](decisions/0029-council-library-takes-no-root.md)).
- **Doctor checks the pins.** `devloop doctor --check` fails while the workflows name
  more than one ref of `Jon-275/dev-loop`, a branch, a `devloop` input at another ref
  than its call, or a tag or wheel pin of another minor than `framework.version`. Move
  every caller to one ref ([adoption](adoption.md#let-devloop-init-write-the-callers)).
- **The size check fails when it cannot read git.** In CI, `devloop size` exits 3, not
  judged, and the `PR size` job fails; the size label does not help. Keep
  `fetch-depth: 2`, as `pr-size.yml` has. A pull request that adds a file name that is
  not UTF-8 fails until the file is renamed. `devloop size` needs git 2.41 or later; on
  an older git it is not judged (exit 3 in CI, 2 with `--base`).
  `devloop size --base` exits 2 when git fails, and refuses a `--base` that starts with
  `-` ([decision 0030](decisions/0030-size-fails-closed-on-git.md)).
- **The size check fails on any doubt about the pull request.** In CI it exits 3 and the
  job fails when:
    - the labels of a pull request over the limit cannot be read, or a re-run has only
      the event's old labels: re-run once the API can be read, or push or relabel;
    - the event is not `pull_request` or `pull_request_target`, except `push`,
      `schedule`, `workflow_dispatch`, `release` and `create` with no pull request.
      Do not run it on `merge_group`;
    - the checkout is not the pull request's merge ref. Check out the default ref, with
      `fetch-depth: 2`;
    - the merge ref's second parent is not the event's pull request head.

  The label read needs `GITHUB_TOKEN` with `pull-requests: read`. `pull_request_target`
  is measured, and `devloop size --merge REV` measures the merge `REV` instead of HEAD.
- **No `.gitattributes` changes the size.** A file marked `-diff` or `binary` counts.
  A binary file's lines count as text, and it is named. List lock files and images in
  `pr.exclude` instead ([decision 0031](decisions/0031-size-counts-every-file.md)).
- **Test lines count half.** Lines in `pr.test_paths` (default `["tests/*"]`) count half
  toward `pr.max_lines`. Name your test folders if they are elsewhere, or set
  `test_paths = []` to count every line in full
  ([decision 0019](decisions/0019-tests-count-half.md)). Upgrade the devloop your CI runs
  before you add the key: an older devloop refuses a key it does not know.
- **`[verify]` and `devloop verify`.** List your gates in `[verify]`
  ([configuration](configuration.md)) to run them all with `devloop verify`. Upgrade the
  devloop your CI runs first, for the same reason.
- **Control files are never documents.** Without `[checks]`, `devloop changes` answers
  `code=true` for a change to `AGENTS.md`, `CLAUDE.md`, a `SKILL.md`, `pyproject.toml` or
  another control file, so a pull request of only those runs every code check.
- **The `session-start` skill.** If `devloop.toml` lists `[skills] include`, add
  `"session-start"` and run `devloop sync` ([status](status.md)).
- **The council caller skips drafts.** `devloop init --callers council` writes it with an
  `if:` that runs no job on a draft, or on an edit that keeps the base. In a caller you
  wrote, copy the `if:` from [council](council.md) and keep `ready_for_review` in its
  events; `devloop doctor` warns about a caller that skips drafts without it.
- **The benchmark scorecard.** `scorecard.json` has `"schema": 3`. It replaces `tasks`
  and `chosen` with `plan` and `runs`, one row per trial with its task and trial number.
  `not_run` lists a task and a trial, and `tokens_total` gives each kind of token its own
  `total`, `trials_counted` and `left_out`. New keys name the devloop version, the
  environment, the agent CLI versions, the hidden tests and each task's results. Each trial's files are in
  `<task>/trial-<n>/`, not `<task>/` ([benchmark](benchmark.md)).
- **`.devloop/.gitignore` gains `upgrade.json`** on the next `devloop sync`. Nothing to do.
- **The replay (dev-loop's own).** `replay.yml` takes the source repository as its
  `repository` input and reads it with the `REPLAY_READ_TOKEN` secret. Create that secret
  (a fine-grained token that reads the source's contents and pull requests) before the
  next replay. `scripts/replay.py` takes `--source` in place of `--gtm`.

## From 0.13 to 0.14

Sync and doctor refuse some linked layouts. Each refusal names the link, and nothing
changes until you act ([where sync writes](security.md)):

- **Linked folders.** Sync writes and deletes through no linked folder. A skills target
  in `agents.skills_targets` that links to another folder still works. Any other link at
  a skills target, on the way to a file below one, or at `.gemini` in a project that uses
  Gemini, is refused: make it a real folder, move in the files you keep, then sync. Files
  written through the link before stay where they are.
- **Linked adapters.** `AGENTS.md`, `CLAUDE.md` or `.gemini/settings.json` linked to a
  file outside the project, or inside `.git`, is refused; a link inside the project is
  written through. A `CLAUDE.md` linked to `AGENTS.md` is left alone. Two other adapters
  that are one file with different contents are refused.
- **`.devloop`.** `.devloop` or `.devloop/tmp` reached through a link is refused, and so
  is a linked `.devloop/sync.lock` when sync has something to do.

The workflows:

- **`council.yml`.** Move its ref and its `devloop` input in the same commit: the new
  workflow with an older devloop fails every run. Add `edited` to the caller's
  `pull_request_target` types, so a change of base is judged at once; doctor warns
  without it. If GitHub moves a pull request's base itself and no run starts, re-run
  the job.
- **`Council review` verdicts posted before the upgrade** go back to pending the next
  time the job runs on that head with no new push (a re-run, a reopen, ready for review,
  an edit). Post the report again with the new release; whoever posts reports needs it
  installed too ([council](council.md)).
- **`Base check`, optional.** Nothing changes until you call `base.yml`
  ([base check](base-check.md)). Report it only; do not require it. Open pull requests
  stay pending until pushed to, and a change of base to one that does not contain the old
  base needs a push. It needs `queue: max` (github.com and Enterprise Cloud).
- **Installing by hash, optional.** A release's notes end with its wheel pin,
  `dev-loop==X.Y.Z --hash=sha256:...` ([security](security.md)). To use it, in the pull
  request that moves the refs:
    1. set `devloop:` to the pin, in quotes, only in the jobs that call `review.yml` and
       `settings-check.yml`;
    2. check the pin against the release job's run, or by rebuilding the tag;
    3. leave `git+https://...@<commit>` in every other job: the other workflows fail on
       a pin.

  A reviewer that needs `dev-loop[anthropic]` keeps the URL form. Releases up to 0.13.0
  have no wheel. To go back, revert the pull request.
- **`review.yml` and `settings-check.yml` refuse a package-index requirement.** A
  `devloop` input that is not a pin, not `.` and has no `://` (`dev-loop`,
  `dev-loop==X.Y.Z` with no hash, `./`) fails the step. Use the URL form or a pin.

GitHub:

- **GitHub Enterprise Server is not supported**
  ([decision 0012](decisions/0012-github-budget.md)). devloop sends its token to
  `https://api.github.com/` whatever `GITHUB_API_URL` names, so take devloop's shared
  workflows out of a GHES repository. `devloop size` sends nothing when `GITHUB_API_URL`
  names another host, and uses the event's labels, so a label added after the push
  counts only on a new push.
- **`pull_request_target` needs an Actions policy** in a public repository; without one,
  these callers' statuses never arrive and the pull request waits. Allow it for
  these callers only: the `review.yml` caller (`devloop-reviews.yml`), the `council.yml`
  caller (`devloop-council.yml`), the `base.yml` caller (`devloop-base.yml`), and a
  `labels.yml` caller written like the example in `labels.yml`
  (`devloop-review-replies.yml` does not need it). `devloop doctor --repo OWNER/NAME`
  names any that no policy allows ([GitHub settings](github-settings.md)).
- **`.devloop/.gitignore` gains `tmp/` and `sync.lock`** on the first sync. Nothing to do.

## From 0.12 to 0.13

Nothing breaks. Three things to know:

- **The merge gate's workflow.** `gate.yml` has a `context` input, `Merge gate` by
  default. If you set `gate.context`, pass the same name to the workflow; `devloop gate`
  does not start when they differ.
- **Review rounds.** `review.max_rounds` is off by default. If you turn it on, create
  the `review-again` label, which a maintainer adds to get one more review.
- **Repository settings.** `devloop doctor --repo OWNER/NAME` compares the live GitHub
  settings with a `[github]` table. It reads only; list `required_checks` there so they
  are judged. See [GitHub settings](github-settings.md).

## From 0.11 to 0.12

- **Model reviews.** `review.yml` now reviews only the owner, members, collaborators and
  trusted bots unless a maintainer adds the approval label. If you passed no `gate` and
  want every pull request reviewed, pass `gate: everyone`. An empty `gate` is an error.
  To let outside pull requests be reviewed, trigger on `labeled` and call `unapprove.yml`.
- **Hygiene checks.** `pr-hygiene.yml` reads `[docs]`, `[pr]` and `[changelog]` from the
  base branch. A pull request that changes one of them is judged by the old values, so
  merge the settings change first. A pull request that touches `devloop.toml` now runs
  the full code checks.
- **Statuses.** The gate job of `review.yml` needs `contents: read`. A pull request from
  a fork whose head commit is also the head of a branch in your repository gets no
  status ([why](security.md#a-status-belongs-to-a-commit)).
- **New, and optional.** The [merge gate](gate.md) can replace one required status per
  reviewer with one status. Nothing changes until you call `gate.yml`.

A new minor version may add skills to the default `skills.include`; a project that sets
`skills.include` itself keeps its own list. See the [changelog][changelog] for what
changed in each version.

[changelog]: https://github.com/Jon-275/dev-loop/blob/main/CHANGELOG.md
