# Adoption

This page sets dev-loop up in a project, from the install to the first pull request.
Read [concepts](concepts.md) first.

## 1. Install and initialise

```bash
uv tool install git+https://github.com/Jon-275/dev-loop@v0.15.0
cd your-project
devloop init
devloop pr-open --install   # once per clone: never push to a merged pull request's branch
```

`devloop init` writes:

| File | Purpose |
|---|---|
| `devloop.toml` | Project settings, only when absent ([configuration](configuration.md)) |
| `AGENTS.md` | Shared rules. devloop owns the marked blocks; the rest is yours |
| `CLAUDE.md`, `.gemini/settings.json` | Point Claude Code and Gemini CLI at `AGENTS.md` |
| `.claude/skills/`, `.agents/skills/`, `.github/skills/` | A copy of each skill for each tool ([tool matrix](tool-matrix.md)) |
| `.devloop/manifest.json`, `.devloop/.gitignore` | The files devloop wrote, so it never touches yours |

Change what this project does differently in `devloop.toml`, and put your own skills in
`devloop/skills/<name>/SKILL.md` ([skills](skills.md)). Then:

```bash
devloop sync             # copy every source to where each tool reads it
devloop doctor --check   # exit 1 on any problem, such as a copy edited by hand
```

Edit the source and run `devloop sync`, never edit a copy. Commit the result.

## 2. Call the shared workflows

A project's CI calls devloop's shared workflows. Pin every call, and its `devloop` input,
to one commit or one release tag; a tag is easier to read but can be moved. The `reviews`
caller needs a commit, so with it, pin that commit everywhere. The two
workflows that hold a secret, `review.yml` and `settings-check.yml`, may install the
release's wheel by its hash instead ([security](security.md)).

| Workflow | Trigger in the caller | What it does |
|---|---|---|
| `pr-validation.yml` | code events and pushes to the default branch | doctor, changelog, docs-only detection |
| `pr-size.yml` | a separate `pull_request` caller, including label changes | size and the approved exception |
| `pr-hygiene.yml` | `pull_request` | the two above in one workflow, for existing callers |
| `drift-check.yml` | a separate `pull_request` caller with no label events | doctor alone, for branch protection |
| `review.yml` | `pull_request_target` | one job per model reviewer ([model reviews](review.md)) |
| `unapprove.yml` | the same workflow as the reviews | removes the approval label from an outside pull request on every push |
| `labels.yml` | after the review jobs, and on review replies | the `Review labels` status |
| `gate.yml` | last job of the review and labels callers | the `Merge gate` status ([merge gate](gate.md)) |
| `full-checks.yml` | a `workflow_dispatch` caller on the default branch | every check once on a pull request's head ([quick and full checks](checks.md)) |
| `gate-full.yml` | in place of `gate.yml`, once `[gate] full_workflow` is set | the merge gate, with one verified full run |
| `gate-bound.yml` | dev-loop's own callers only; adopters use `gate.yml` | `gate.yml` with `actions: read` |
| `gate-wake.yml` | the last job of the `full-checks.yml` caller | starts the gate again once the full run has reported |
| `gate-refresh.yml` | `push` to the default branch | starts the gate again where a full run's tree may have changed |
| `council.yml` | `pull_request_target`, on every push and edit | the `Council review` status ([council](council.md)) |
| `base.yml` | `pull_request_target`, on every event that runs a check and every edit | the `Base check` status ([base check](base-check.md)) |
| `main-health.yml` | `push` to the default branch, last job | opens and closes a "main is red" issue |
| `metrics.yml` | `schedule`, weekly | the weekly report, per authoring tool |
| `settings-check.yml` | `schedule`, weekly, and `workflow_dispatch` | one issue while the GitHub settings differ from `[github]` ([GitHub settings](github-settings.md)) |

The review, council and base callers run on `pull_request_target`, so they hold secrets
and never run the pull request's code. In a public repository, GitHub starts such a
workflow only when an Actions policy allows it: allow that event for those caller files
only. `devloop doctor --repo OWNER/NAME` names any that no policy allows.

### Let `devloop init` write the callers

`devloop init --callers` writes one caller file for each name you give, all pinned to
one ref:

```bash
devloop init --callers validation,size,drift,council --default-branch main
devloop init --callers reviews,review-replies --reviewers gemini --ref <commit>
```

| Caller | File in `.github/workflows/` | Calls | Needs |
|---|---|---|---|
| `validation` | `devloop-validation.yml` | `pr-validation.yml`, as job `hygiene` | `--default-branch` |
| `size` | `devloop-size.yml` | `pr-size.yml`, as job `hygiene` | |
| `drift` | `devloop-drift.yml` | `drift-check.yml` | `--default-branch` |
| `council` | `devloop-council.yml` | `council.yml` | a council ([council](council.md)) |
| `base` | `devloop-base.yml` | `base.yml` | report it only ([base check](base-check.md)) |
| `metrics` | `devloop-metrics.yml` | `metrics.yml`, weekly | |
| `settings` | `devloop-settings.yml` | `settings-check.yml`, weekly | |
| `reviews` | `devloop-reviews.yml` | `unapprove.yml`, `review.yml` once per reviewer, then `labels.yml` and `gate.yml` | `--reviewers`, a commit as `--ref`, each reviewer's key as a secret |
| `review-replies` | `devloop-review-replies.yml` | `labels.yml` and `gate.yml`, on reviews and replies | |

- **`--default-branch`** has no default, because a wrong name is a check that never runs
  ([decision 0016](decisions/0016-init-callers-refusals.md)).
- **`--reviewers gemini,mine=MINE_KEY`** names each reviewer and, after `=`, the secret
  that holds its key (`<NAME>_API_KEY` when left out). The secret cannot be one of
  GitHub's own. Init does not check that the reviewer or the secret exists: a review
  whose key is missing fails closed. `reviews` holds the keys, so it needs a commit and
  refuses a tag.
- **`--ref`** defaults to the commit the installed devloop was built from, when it was
  installed from `https://github.com/Jon-275/dev-loop`. Otherwise pass a commit or a
  release tag.
- **The seal.** The first line of each file records what init wrote. Init replaces a file
  only while that line still matches it. Any other file at a caller's path, or another
  workflow that already calls the same shared workflow, refuses the whole run, names the
  file, and writes nothing. A caller of `pr-hygiene.yml` counts as a caller of
  `validation`'s and `size`'s workflows. A mention of a shared workflow's reference on a
  `run:` or `name:` line refuses the run too. Keep caller files out of a YAML formatter.
- **One pin.** `devloop doctor` fails while the workflows name more than one ref of
  `Jon-275/dev-loop`, a branch, a `devloop` input at another ref than its call, or a tag
  of another minor version than `framework.version`
  ([decision 0013](decisions/0013-release-wheel-pin.md)).
- **Stopped part-way,** run the same command again: it finishes, and a second run
  changes nothing.

Init creates no secret, label or branch protection, and adds no `merge_group` trigger:
with a merge queue, add `merge_group` with `checks_requested` to the drift caller.

## 3. Secrets

| Secret | Used by | Notes |
|---|---|---|
| One API key per model reviewer, such as `GEMINI_API_KEY` | `review.yml` | only that reviewer's job receives it |
| `GITHUB_TOKEN` | every workflow | the default token, with the permissions each job asks for |

No workflow needs a personal access token. Read the [security model](security.md) before
you add a key.

## 4. Branch protection

On the default branch, require a pull request, conversation resolution, and these
statuses:

- `hygiene / PR size`, `hygiene / Changelog`, your own CI's code checks, and
  `drift / Repository drift check`;
- `Merge gate`, or else `<Name> review` for each reviewer (such as `Gemini review`) and
  `Review labels`;
- `Council review`, if the project has a council.

Require statuses, never a job that can be skipped: GitHub counts a skipped job as a pass.
A `pull_request_target` caller first reports on the pull request after the one that adds
it, so require its status only after that ([status checks](status-checks.md)).

The other settings (administrators, force pushes, the workflow token, secret scanning,
the merge method) are one table, each with its reason: [GitHub settings](github-settings.md).
`devloop doctor --repo OWNER/NAME` compares the live settings with it.

## 5. The first pull request

1. Branch: `git checkout -b feat/<name>`.
2. Make the change. Add a changelog fragment, `changes/<slug>.<section>.md`, when it
   touches `[changelog] code` paths.
3. Run `devloop verify`: the built-in gates plus the project's own commands, the way
   CI runs them. List your lint, type and test commands in `[verify] commands` first
   ([configuration](configuration.md)); while it is empty, `verify` exits 3.
4. Run `devloop review --provider gemini --local` and fix what it finds. The provider's
   API key must be set in your shell; the repository secret is only for CI
   ([model reviews](review.md)).
5. Push and open the pull request. The pre-push hook refuses a branch whose pull request
   already merged or closed.
6. Wait for every reviewer, then reply to each finding thread with `accepted:` or
   `rejected:` and resolve it. Push once per review round.
7. Merge when every required status passes.

## 6. Optional

- **Commit attribution.** For metrics per coding tool, set `commit_attribution = true`
  under `[agents]`, run `devloop sync` and `devloop agent --install`, and set
  `DEVLOOP_AGENT=<tool>/<model>` when committing.
- **The council.** Run the `council-design` skill to draft the project's council from
  devloop's role library, and record it as a decision ([council](council.md)).
