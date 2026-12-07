# Adoption

## 1. Install and initialise

```bash
uv tool install git+https://github.com/Jon-275/dev-loop@v0.14.0
devloop init
```

`devloop init` writes `devloop.toml` (only when it is absent), the managed blocks of
`AGENTS.md`, every shipped skill for every tool, and the adapters. Edit `devloop.toml`
for anything this project does differently ([configuration](configuration.md)), add your
own skills under `devloop/skills/`, then run `devloop sync` and commit the result.

Once per clone, install the branch hook:

```bash
devloop pr-open --install   # never push to a branch whose PR already merged
```

## 2. Call the shared workflows

Pin each call to a commit, or to a release tag, which is easier to read but can be moved.
Move the workflow's ref and the `devloop` input together. Each workflow's header shows
the job to copy. The two workflows that take a secret, `review.yml` and
`settings-check.yml`, can instead install a release's wheel by its hash
([the release's wheel](security.md#the-releases-wheel)).

| Workflow | Trigger in the caller | What it does |
|---|---|---|
| `pr-validation.yml` | code events and pushes to the default branch | doctor, changelog, docs-only detection |
| `pr-size.yml` | a separate `pull_request` caller, including label changes | size and the approved exception |
| `pr-hygiene.yml` | `pull_request` | combined advisory hygiene for existing callers |
| `full-checks.yml` | a `workflow_dispatch` caller on the default branch | every check once on a pull request's head and test merge ([quick and full checks](checks.md)) |
| `gate-full.yml` | in place of `gate.yml`, once `[gate] full_workflow` is set | the merge gate, with one verified full run on the head and test merge ([quick and full checks](checks.md)) |
| `gate-bound.yml` | dev-loop's own callers only; adopters use `gate.yml` | `gate.yml` with `actions: read`, so dev-loop's gate may read workflow runs ([decision 0032](decisions/0032-dev-loop-checks-from-the-default-branch.md)) |
| `gate-wake.yml` | the last job of the `full-checks.yml` caller, with `gate-full.yml` | starts the gate again once the full run has reported |
| `gate-refresh.yml` | `push` to the default branch | starts the gate again where a full run's tree may have changed |
| `drift-check.yml` | separate `pull_request` workflow on code and review lifecycle events | repository drift verdict for branch protection |
| `review.yml` | `pull_request_target` | one job per model reviewer ([model reviews](review.md)) |
| `unapprove.yml` | the same `pull_request_target` workflow as the reviews | removes the approval label from an outside pull request on every push ([outside pull requests](review.md#outside-pull-requests)) |
| `labels.yml` | after the review jobs, and on review replies | the `Review labels` status |
| `gate.yml` | last job of the review and labels callers | the `Merge gate` status: one required status in place of one per reviewer ([merge gate](gate.md)) |
| `council.yml` | `pull_request_target`, on every push to a pull request and every edit of it | the `Council review` status, for projects with a council ([the council](council.md#the-council-review-status)) |
| `base.yml` | `pull_request_target`, on every event that runs a check and every edit | the `Base check` status: whether a head's checks ran against a base the pull request's base contains (github.com and Enterprise Cloud: it needs `queue: max`) |
| `main-health.yml` | `push` to the default branch, last job | opens and closes a "main is red" issue |
| `metrics.yml` | `schedule`, weekly | the weekly report, per authoring tool |
| `settings-check.yml` | `schedule`, weekly, and `workflow_dispatch` | compares the repository's GitHub settings with `[github]`; opens one issue when they differ and closes it when they match ([GitHub settings](github-settings.md#check-the-settings)) |

The review caller runs on `pull_request_target`, so it holds secrets: it must never check
out or run the pull request's code. `review.yml` only reads the pull request through git.

In a public repository, GitHub starts a `pull_request_target` workflow only when an
Actions policy of the repository allows it (since 2 December 2026): allow the event for
the callers of `review.yml`, `council.yml` and `base.yml`, and any other caller of yours
on that event (a `labels.yml` caller written like the example at the top of
`labels.yml`), and no other file. `devloop doctor --repo OWNER/NAME` says whether each
one is allowed ([check the settings](github-settings.md#check-the-settings)).

### Let `devloop init` write the callers

`devloop init --callers` writes a caller file for each name you give it, from templates
that ship with devloop, all pinned to one ref:

```bash
devloop init --callers validation,size,drift,council --default-branch main
devloop init --callers reviews,review-replies --reviewers gemini --ref <commit>
```

| Caller | File in `.github/workflows/` | Calls | Needs |
|---|---|---|---|
| `validation` | `devloop-validation.yml` | `pr-validation.yml`, as job `hygiene` | `--default-branch` |
| `size` | `devloop-size.yml` | `pr-size.yml`, as job `hygiene` | |
| `drift` | `devloop-drift.yml` | `drift-check.yml` | `--default-branch` |
| `council` | `devloop-council.yml` | `council.yml` | a council ([the council](council.md)) |
| `base` | `devloop-base.yml` | `base.yml` | report it only ([Base check](base-check.md)) |
| `metrics` | `devloop-metrics.yml` | `metrics.yml`, weekly | |
| `settings` | `devloop-settings.yml` | `settings-check.yml`, weekly | |
| `reviews` | `devloop-reviews.yml` | `unapprove.yml`, `review.yml` once for each reviewer, then `labels.yml` and `gate.yml` | `--reviewers`, a commit as `--ref`, each reviewer's key as a secret |
| `review-replies` | `devloop-review-replies.yml` | `labels.yml` and `gate.yml`, on reviews and replies | |

Which callers a project has is its own choice: init writes only the ones named, and none
without `--callers`.

- **The default branch.** `validation` and `drift` run on pushes to the default branch
  and name it, so they need `--default-branch`, up to 100 characters. It has no
  default, because a wrong name is a check that never runs
  ([decision 0016](decisions/0016-init-callers-refusals.md)).
- **The reviewers.** `--reviewers gemini,mine=MINE_KEY` names each model
  reviewer and, after `=`, the secret that holds its key (`<NAME>_API_KEY` when left
  out). Each gets one job, which is passed that one secret by name. A reviewer's name is
  up to 90 characters and a secret's up to 100. A reviewer cannot be named like one of
  the caller's other jobs, and its secret cannot be one of GitHub's own (`GITHUB_TOKEN`
  would be sent to the model's vendor). Init does not check that the reviewer exists in
  `devloop.toml` or that the secret is set: a review whose key is missing fails closed.
  `reviews` holds the keys, so init pins it to a commit and refuses a tag
  ([security model](security.md), [decision 0016](decisions/0016-init-callers-refusals.md)). The labels check and the merge
  gate may be called from other workflows of yours too (when an app's check finishes,
  or by hand): those are left alone. Another caller of `review.yml` or `unapprove.yml`
  refuses the run.
- **The ref.** Every call and every `devloop` input in the files of one run names the
  same ref. It is the commit the installed devloop was built from, when the install
  records one and came from `https://github.com/Jon-275/dev-loop` (an install from a
  fork or a local clone does not count; one of a branch or a pull request's head from
  that repository does, and pins that commit as is). Otherwise pass `--ref`
  with a commit, or with a release tag of the installed version; init says that a tag
  can be moved. Init does not contact GitHub, so it prints a note for any ref that is
  not the install's own commit: it could not know that the ref holds the workflows its
  templates were written for. A caller file that was not written and names another ref
  is named too.
- **What init replaces.** The first line of each file is a seal: the caller's name, the
  values it was rendered with and a hash of the rest. Init replaces a file only while
  that seal verifies, so only a file it wrote and nobody changed. Anything else at a
  caller's path (a file you edited, a file of your own, a link) refuses the whole run,
  and so does another workflow that already calls the same workflow of
  `Jon-275/dev-loop` (one of that name elsewhere does not count), which would run every
  check twice, or a workflow file that is a link or not UTF-8, which init does not read.
  Init reads no YAML, so a mention of that workflow's reference outside a comment (on a
  `run:` or `name:` line, for example) refuses the run too: move the mention or remove it.
  The error names every such file and nothing is written. To change a caller, edit it and keep it out
  of later runs, or move it aside, run init, and make the edit again. Keep these files
  out of a YAML formatter: a reformatted file no longer verifies. A caller of the
  combined `pr-hygiene.yml` counts as a caller of `validation`'s and `size`'s workflows,
  since it runs the same checks: remove it when you add either.
- **One pin.** The ref the workflows call is the one place a project pins devloop, and
  `devloop doctor` holds the rest to it, in caller files init wrote and in your own:
  every ref of `Jon-275/dev-loop` the workflows name is one commit or one release tag (a
  branch such as `@main` is a problem); each calling job's `devloop` input is
  `git+https://github.com/Jon-275/dev-loop@<that ref>`, or the release's wheel pin in a
  job that calls `review.yml` or `settings-check.yml` and nowhere else
  ([decision 0013](decisions/0013-release-wheel-pin.md)); and a tag `vA.B.C`, or a wheel
  pin `A.B.C`, matches `framework.version = "A.B"`. Doctor does not contact GitHub, so it
  cannot tell which release a commit is: the drift caller checks that, since it installs
  devloop from the input and doctor compares the installed version with
  `framework.version`. A commit and a tag of the same release are two refs: pin the
  commit everywhere. Refs in a `git+ssh://` install or a source archive URL count too; a
  release's wheel download URL in a step of your own is not compared. A
  workflow doctor cannot read for this (a link, not UTF-8, jobs not written one key per
  line, an input written as a block, an anchor or an expression) is named as a problem.
  Doctor reads a job's `with:` in two forms only: `key: value` lines, or a `{ ... }`
  that starts right after `with:` (it may span lines of `key: value` pairs); any other
  form says to write the input as `devloop: <value>`.
- **Stopped part-way.** Each file takes its place in one step. Run the same command
  again and it finishes; a second run changes nothing.
- **What it does not do.** It creates no secret, label or branch protection, and adds no
  `merge_group` trigger. A `pull_request_target` caller (`council`, `base`, `reviews`) first
  reports on the pull request after the one that adds it, so require its status only
  after that ([rule 10](status-checks.md#10-introduce-a-required-status-in-three-steps)).
  Require the statuses (`Council review`, `<Name> review`, `Review labels`,
  `Merge gate`), not the jobs' check runs, and never a job that can be skipped: a
  skipped job reports success.

## 3. Secrets

| Secret | Used by | Notes |
|---|---|---|
| One API key per model reviewer (for example `GEMINI_API_KEY`) | `review.yml` | passed as `api_key`; only the trusted job sees it |
| `GITHUB_TOKEN` | every workflow | the default token, with the permissions each job's header lists |

No workflow needs a personal access token.

## 4. Branch protection

On the default branch, require a pull request, conversation resolution, and these
statuses:

- the caller's code checks and its dedicated repository drift check;
- `<Name> review` for each model reviewer (for example `Gemini review`);
- `Review labels`;
- `Council review`, if the project has a council.

Or require the one `Merge gate` status in place of the reviewers' statuses and
`Review labels` ([merge gate](gate.md#rolling-it-out)).

A required status is what turns a rule into a gate. The other settings (administrators,
force pushes, the workflow token, secret scanning, the merge method and the rest) are one
table, each with its reason: [GitHub settings](github-settings.md).
`devloop doctor --repo OWNER/NAME` compares the live settings with that table
([check the settings](github-settings.md#check-the-settings)).

For the drift check, use a separate caller like the [repository drift workflow](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/repository-drift.yml).
Replace its local workflow call and `devloop: '.'` with the same pinned commit for the
reusable workflow and the installed tool. Use the repository's default branch and keep the `edited` trigger for retargeted PRs. If
using a merge queue, also trigger the caller for `merge_group` with `checks_requested`.

The advisory workflow runs on label events and skips its doctor job on those events.
GitHub can count a skipped job as a pass. Keep label events and conditional skips out of
the dedicated caller. On a disposable PR, prove that an intentional drift failure stays
failed when a label is added and removed, then prove that a repaired revision passes.
Record the check name and source reported by GitHub. Require the verified check before
retiring any previous drift requirement. Audit other required checks for the same skip
behavior. If older code CI also handles label events, move its size check into one
separate caller for both the normal PR events and label changes. Keep label events out
of code CI and use `pr-validation.yml` there. Use caller job ID `hygiene` in both
workflows to preserve the reported check names. Use a single publisher for
`hygiene / PR size`, so the size exception can update the current result.
See the [code caller](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/ci.yml)
and the size caller that `devloop init --callers size` writes.
In the rehearsal, verify that only size runs on label changes and that the failing
code, doctor, or changelog verdict stays on the same check run. Use the actual size
exception label to verify that size can pass and fail again on the same PR head. [GitHub's required status checks guide](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)

## 5. Optional commit attribution

Repositories that want per-tool metrics can set `commit_attribution = true` under
`[agents]` in `devloop.toml`. Run `devloop sync`, install the hook with
`devloop agent --install`, and set `DEVLOOP_AGENT=<tool>/<model>` when committing.
The resulting trailer is visible in the commit message.

## 6. The council

Run the `council-design` skill to draft the project's council from devloop's role library,
and record it as a decision ([the council](council.md)). `devloop doctor` then checks the
cards stay current. Read the [security model](security.md) before adding secrets.
