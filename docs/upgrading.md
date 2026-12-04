# Upgrading

Upgrade in its own pull request:

1. Install the new version: `uv tool install --force git+https://github.com/Jon-275/dev-loop@v<version>`.
   `devloop --version` prints the one that is installed.
2. Set `framework.version` in `devloop.toml` to its minor version: the first two
   numbers, so `"1.4"` for version 1.4.2.
   `devloop doctor` reports a problem while the two differ. A value written any other
   way, such as `"1.4.2"`, does not load: every command that reads the settings refuses
   it, and `devloop doctor` reports it.
3. Point every shared workflow call at the new tag, and its `devloop` input with it.
   In the jobs that install by hash, the input is the new release's pin instead
   ([the release's wheel](security.md#the-releases-wheel)).
   For callers `devloop init --callers` wrote, run the same command again with the new
   ref ([adoption](adoption.md#let-devloop-init-write-the-callers)).
   `devloop doctor` names every workflow and job whose ref or input still differs
   ([one pin](adoption.md#let-devloop-init-write-the-callers)).
4. Run `devloop sync`. It rewrites the managed blocks of `AGENTS.md`, every rendered skill
   and the adapters, and leaves the project's own text and skills untouched.
5. Read the changelog's entries for each version you skip, especially "Breaking
   changes", and apply what they say.
6. Run `devloop doctor --check` and the project's own gates, then commit everything
   together.

## From 0.14 to the next version

- **Doctor checks the pins.** `devloop doctor --check` now fails while the project's
  workflows name more than one ref of `Jon-275/dev-loop`, a branch, or a job's `devloop`
  input at another ref than its call, or while a tag or wheel pin is of another minor than
  `framework.version` ([one pin](adoption.md#let-devloop-init-write-the-callers)). Each
  problem names the file and the job. Before you upgrade, run the new doctor and move
  every caller to one ref; in the drift job, this check runs on every pull request.
- **The `session-start` skill.** It makes `devloop status` the first step of every
  session ([session status](status.md)). A project whose `devloop.toml` lists its skills
  in `[skills] include` (every project `devloop init` made does) gets it only once the
  list names it: add `"session-start"` to `[skills] include`, then run `devloop sync`.

- **`framework.version` must be two numbers.** A `devloop.toml` whose
  `framework.version` is not written `"X.Y"` (such as `"0.14.0"`, `"v0.14"` or
  `"latest"`) no longer loads. Before, only `devloop doctor` reported it. Now every
  command that reads the settings refuses it with exit 2: `sync`, `size`, `changelog`,
  `lessons` and `council`. In CI that means:
    - the review, labels, merge gate and council jobs post a failure on the head
      (`<Name> review`, `Review labels`, `Merge gate`, `Council review`), each saying the
      check could not run; none of them passes or stays missing;
    - the hygiene, size and drift jobs fail (their check runs are red);
    - the `Base check` job is unchanged: `devloop base` does not read the file.

  `devloop doctor` reports the value as a problem (exit 1 with `--check`); the
  commit-msg hook adds no trailer and says why; `pr-open` does not read it. The review,
  labels, gate and council jobs read the base branch's `devloop.toml`, so fix the value
  on the default branch first, while the old release is still installed, in a pull
  request of its own, and only then move the pins. If the pins moved first, the pull
  request that fixes the value gets those failures too, as its base still holds the
  malformed value: an administrator merges it past the required statuses, and the next
  pull request is judged again.

- **`.devloop/.gitignore` gains `upgrade.json`** on the next `devloop sync`, so the record
  a stopped `devloop upgrade` leaves is never committed. Nothing to do but sync.

## From 0.13 to 0.14

`devloop sync` and `devloop doctor` now refuse some linked layouts they used to follow.
Each is an error that names the link, and nothing is changed until you act:

- **Linked folders.** Sync no longer writes or deletes through a linked folder
  ([where sync writes](security.md#where-sync-writes)). A skills target linked to another
  folder in `agents.skills_targets` works as before. Any other link at a skills target, on
  the way to a file below one, or at `.gemini` in a project that uses Gemini, is refused:
  make it a real folder, move the files you want to keep into it, then sync. Files an
  earlier version wrote through the link are left where they are.
- **Linked adapters.** `AGENTS.md`, `CLAUDE.md` or `.gemini/settings.json` that is a link
  to a file outside the project, or inside `.git`, is refused; a link to a file inside the
  project is still written through. A `CLAUDE.md` that is a link to `AGENTS.md` is left
  alone. Two other adapters that are one file on disk with different contents are refused.
- **`.devloop`.** `.devloop` or `.devloop/tmp` reached through a link is refused. A linked
  `.devloop/sync.lock` is refused by a sync that has something to do.

- **`council.yml`.** Move the workflow reference and its `devloop` input to the new
  release in the same commit. The workflow now passes only when devloop reports what it
  did, which an older devloop does not: the new workflow with an older devloop fails every
  run and writes a failure on the head. The caller's permissions need no change; its
  triggers gain `edited` (next item).
- **`Base check`, a new status you may add.** Nothing changes until you call `base.yml`
  ([Base check](base-check.md)). It cannot be required yet: report it only, until the
  merge gate reads it. Pull requests already open are pending until pushed to, and a
  change of base to one that does not contain the old one needs a push. It needs `queue: max`, which GitHub documents
  for github.com and Enterprise Cloud.
- **`council.yml` callers: add `edited`.** Add `edited` to the `pull_request_target`
  types of the workflow that calls `council.yml`, so a pull request whose base changes
  is judged against the new base at once and not at its next push. `devloop doctor`
  warns about a caller without it. A new title or description also starts a run, which
  posts nothing when nothing changed. When GitHub moves a pull request to another base
  itself, after its base branch is deleted, it has sent the same event; if no run
  starts, re-run the job.
- **`Council review` verdicts posted before the upgrade.** A status now ends with what
  it judged, and CI keeps only a council's verdict that names this pull request, merge
  base and tier ([the status](council.md#the-council-review-status)). A verdict posted
  by 0.13 or earlier, or by hand, has no such ending: the next time the job runs on that
  head with no new push (a re-run, a reopened pull request, a draft marked ready, or an
  edit of the pull request),
  the status goes back to pending, with a notice on the run. Post the report again with
  the new release. Whoever posts reports needs the new release installed too: a verdict
  posted by an older one is dropped the same way. A new push needed a new report already.

- **Installing by hash, if you choose to.** From this release on, a release carries its
  wheel, and its notes end with the wheel's pin, `dev-loop==X.Y.Z --hash=sha256:...`
  ([the release's wheel](security.md#the-releases-wheel)). To use it, in the same pull
  request that moves the workflow refs to the release:
    1. In the jobs that call `review.yml` and `settings-check.yml`, and only those, set
       `devloop:` to the pin, in quotes.
    2. Check the pin before you commit it: against the release job's own run, or by
       rebuilding the tag.
    3. Leave `devloop: git+https://...@<commit>` in every other job: the other shared
       workflows do not take a pin and fail on one, as does any workflow ref older than
       this release.

  Nothing changes if you do not: the `git+https://` form works as before, and so does
  `.` in dev-loop itself. A reviewer that needs `dev-loop[anthropic]` keeps the URL
  form. Releases up to 0.13.0 have no wheel, so a pin for one fails to download. To go
  back, revert the pull request.
- **`review.yml` and `settings-check.yml` refuse a requirement a package index would
  answer.** A `devloop` input that is not a pin, not `.` and has no `://` (a bare
  `dev-loop`, or `dev-loop==X.Y.Z` with no hash) now fails the step and says so, as
  does a relative path such as `./`. The name `dev-loop` is not registered on PyPI, so
  such an input either failed or installed whatever someone registered under it.

GitHub Enterprise Server is no longer supported
([decision 0012](decisions/0012-github-budget.md)). Do not run devloop's commands or
shared workflows on a GitHub Enterprise Server runner: every other command that calls
GitHub, in this version and before it, sends its token to `https://api.github.com/`,
whatever `GITHUB_API_URL` names. Only `devloop size` read `GITHUB_API_URL`; it now reads labels
only from `https://api.github.com/`, and where `GITHUB_API_URL` names another host it
sends nothing and uses the event payload's labels, as when the read fails, so a label
added after the push counts only on a new push. If a repository is on GitHub Enterprise
Server, take devloop's shared workflows out of it.

Not a change in devloop, but one you may meet while upgrading: since 2 December 2026,
GitHub does not start `pull_request_target` workflows in a public repository unless an
Actions policy allows them. These callers use that event, so without a policy their
statuses never arrive and the pull request waits:

- the caller of `review.yml` (with `unapprove.yml`, `labels.yml` and `gate.yml` in the
  same file; `devloop-reviews.yml` when `devloop init --callers reviews` wrote it);
- the caller of `council.yml` (`devloop-council.yml`);
- the caller of `base.yml` (`devloop-base.yml`);
- a caller of `labels.yml` written like the example at the top of `labels.yml`, which
  lists `pull_request_target` among its events. `devloop-review-replies.yml` does not
  use it.

Allow `pull_request_target` for those caller files only, in the repository's Actions
policy. `devloop doctor --repo OWNER/NAME` names any workflow on that event that no
policy allows ([check the settings](github-settings.md#check-the-settings)).

And one change that needs nothing from you: `.devloop/.gitignore` gains `tmp/` and
`sync.lock` on the first sync.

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
