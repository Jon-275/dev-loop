# Upgrading

Upgrade in its own pull request. After step 1, `devloop upgrade` does steps 2 to 4 for
you (see [below](#devloop-upgrade)); the steps by hand are:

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

## `devloop upgrade`

Run it with the new release installed, from the project's root:

```bash
devloop upgrade --dry-run          # print what it would write
devloop upgrade --ref <commit>     # the release's commit, when the install records none
```

It moves the project to the installed release, in this order: every caller
`devloop init --callers` wrote is rendered again at the release's commit (the one the
install records, as `init` takes it, or `--ref`), and in any other workflow that names
`Jon-275/dev-loop` only the refs move (a `# vX.Y.Z` label after a moved ref names the
new tag, or is dropped for a commit); `devloop sync` runs; the steps are printed; and
last, `framework.version` becomes the release's minor version, the one line of
`devloop.toml` that changes.

The steps are each section of this page from the old release to the new one, which
`upgrade` does not check. The old release is the lowest the project names:
`framework.version` and any release tag the workflows call. Which release a commit is
cannot be told offline: when the callers move from a commit and `framework.version` is
already the new one (set by hand), the steps are "not judged", and so is a `## From`
heading it cannot place. It exits 3 when it printed steps or something is not judged,
0 when neither, 1 when it refused, and 2 when it could not run; `--dry-run` exits 0 or
1. When the ref is the commit the install records, it notes that whether that commit is
the release or a later one is not checked.

It refuses, before it writes anything and naming each file:

- a `--ref` that is not a 40-character commit or a release tag;
- a release tag in the workflows newer than the installed release or than the target
  tag (a downgrade), and a `framework.version` newer than the installed one;
- a workflow init did not write, while the workflows name more than one old ref (or a
  branch), while it installs by a wheel pin, or when, moved, it would fail doctor's
  [pin checks](adoption.md#let-devloop-init-write-the-callers): point it at the new ref
  by hand, or move it aside and write it with `devloop init --callers`;
- any pin problem left in the workflows once moved;
- a caller the new release's templates cannot render from what its first line records;
- a `devloop.toml` that is a link, or whose version is not one line
  `version = "X.Y"` under `[framework]`;
- a layout `devloop sync` refuses.

It reads nothing from the network and sends nothing. A run that stops part-way is
finished by running the same command again, which prints the steps again: before its
first write it records the old release in `.devloop/upgrade.json` (ignored by git),
which the next run reads if it is a record of the same upgrade, and the version is written, and the record removed, only after the steps were
printed. A workflow folder reached through a link (`.github` or `.github/workflows`) is
refused before anything is written. It does not install devloop, commit, or update a wheel pin:
copy the pin from the release's notes.

## From 0.14 to the next version

- **`devloop base` takes no `--root`** ([decision 0028](decisions/0028-base-takes-no-root.md)).
  It never read it, and is now refused with exit 2. If a workflow or script of your own
  passes `--root` to `devloop base`, remove it: until you do, the Base check posts its
  failure. `base.yml` does not pass it.

- **`devloop council library` takes no `--root`** ([decision 0029](decisions/0029-council-library-takes-no-root.md)).
  It never read it, and is now refused with exit 2. If a script of your own runs
  `devloop council library --root ...`, drop `--root`: the list is the same without it.

- **The size check fails when it cannot read git** ([decision 0030](decisions/0030-size-fails-closed-on-git.md)).
  In CI, `devloop size` used to pass, marked advisory, when git failed, did not answer or
  gave output it could not read. It now exits 3, not judged, and the `PR size` job
  fails; re-run it, as the label does not help. A checkout that stops at HEAD
  (`fetch-depth: 1`) fails the same way: keep `fetch-depth: 2`, as `pr-size.yml` has.
  A file name that is not UTF-8 makes git's output unreadable, so a pull request that
  adds one fails until it is renamed. `devloop size --base` still exits 2 when git fails,
  and now names git and why rather than asking whether the base is fetched; a `--base`
  that starts with `-` is refused.

- **The size check fails on any doubt about the pull request** ([decision 0030](decisions/0030-size-fails-closed-on-git.md)).
  In CI, `devloop size` used to pass with a note in four cases; each now exits 3, not
  judged, and the `PR size` job fails, naming the cause:
  - over the limit, labels that could not be read, and on a re-run (`GITHUB_RUN_ATTEMPT`
    above 1) the event payload's labels, which a re-run does not refresh: re-run once the
    API can be read (`GITHUB_TOKEN` with `pull-requests: read`), or push or relabel;
  - any event other than `pull_request` or `pull_request_target`, unless it is one of
    `push`, `schedule`, `workflow_dispatch`, `release` and `create` with a readable
    payload naming no pull request: call the size job on `pull_request`, as
    `pr-size.yml`'s callers do. It measures a pull request on `pull_request`; do not
    trigger it on `merge_group`, where it is not judged;
  - a checkout that is not GitHub's merge ref: check out the default ref on
    `pull_request` (`actions/checkout` does), with `fetch-depth: 2`;
  - a merge ref whose second parent is not the event's pull request head.

  `push`, `schedule`, `workflow_dispatch`, `release` and `create` still pass. If your own size job checks out something
  else, or runs on another pull request event, it turns red until you fix it.
  `pull_request_target` is now measured, and `devloop size --merge REV` measures the
  merge `REV` instead of HEAD.

- **No `.gitattributes` changes the size.** `devloop size` once read the checkout's
  `.gitattributes`, so a pull request that added `* -diff` counted 0 lines. It now
  ignores every `.gitattributes`. A text file you marked `-diff` or `binary` (a lock
  file, say) to keep it out of the count now counts: list it in `pr.exclude` instead,
  where it is named. A binary file (an image, or any file with a NUL byte near its
  start) used to count 0 lines; its lines are now counted as text and it is named under
  "Binary files, their lines counted as text". List real binaries such as images in
  `pr.exclude` ([decision 0031](decisions/0031-size-counts-every-file.md)).
  `devloop size` needs git 2.41 or later (Ubuntu 24.04 has 2.43); on an older git it is
  not judged: exit 3 in CI, 2 with `--base`.

- **Doctor checks the pins.** `devloop doctor --check` now fails while the project's
  workflows name more than one ref of `Jon-275/dev-loop`, a branch, or a job's `devloop`
  input at another ref than its call, or while a tag or wheel pin is of another minor than
  `framework.version` ([one pin](adoption.md#let-devloop-init-write-the-callers)). Each
  problem names the file and the job. Before you upgrade, run the new doctor and move
  every caller to one ref; in the drift job, this check runs on every pull request.

- **Test lines count half toward the size limit** ([decision 0019](decisions/0019-tests-count-half.md)).
  Lines in `pr.test_paths`, `["tests/*"]` unless set, count half in `devloop size`, so a
  branch with tests fits more under `pr.max_lines` than before. Name your test folders
  if they are elsewhere (`test_paths = ["packages/*/tests/*"]`), or set
  `test_paths = []` to count every line in full as before. Upgrade the devloop your CI
  runs before adding the key: an older devloop refuses a key it does not know.
- **`devloop verify` and `[verify]`.** List your gates in a `[verify]` section
  ([configuration](configuration.md#verify)) to run them all with `devloop verify`.
  Upgrade the devloop your CI runs first: an older devloop refuses the unknown section,
  and every CI command that reads `devloop.toml` fails.

- **The `session-start` skill.** It makes `devloop status` the first step of every
  session ([session status](status.md)). A project whose `devloop.toml` lists its skills
  in `[skills] include` (every project `devloop init` made does) gets it only once the
  list names it: add `"session-start"` to `[skills] include`, then run `devloop sync`.
- **The replay (dev-loop's own, run by hand).** `replay.yml` now asks for the source
  repository as its `repository` input and reads it with the `REPLAY_READ_TOKEN`
  secret. Manual step: create that secret (a fine-grained token that can read the
  source repository's contents and pull requests) before running the replay again;
  `GTM_READ_TOKEN` is no longer read. `scripts/replay.py` takes `--source` in place of
  `--gtm`.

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

- **The council caller skips drafts.** `devloop init --callers` now writes the council
  caller with an `if:` that runs no job on a draft, or on an edit that keeps the base.
  To get the same in a caller you wrote, copy the `if:` from `docs/council.md` and keep
  `ready_for_review` in its events; `devloop doctor` warns if a caller skips drafts
  without it. A draft then has no `Council review` until it is marked ready.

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
