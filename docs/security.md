# Security model

What devloop defends against, how, and where each defense stops. Read it before you
adopt the review workflows, give a reviewer a key, or let an agent work in the project.

## Threat model

| Who | Can | Must not |
|---|---|---|
| A pull request's author, from a fork or a branch | choose every file, file name and config value in the pull request | run code where a key or a write token is; change the rules it is judged by; post a pass it did not earn |
| A model vendor | read what is sent for review | receive a key, or text the owner kept out of `review.files` |
| A coding agent on your machine | run the commands and write the files you allowed | rewrite its own rules, hooks or settings ([agent permissions](permissions.md)) |
| A writer of the repository | push, and post statuses with the Actions token | — trusted ([decision 0032](decisions/0032-dev-loop-checks-from-the-default-branch.md)) |

Every check fails closed: what it cannot judge is a failure or "not judged", never a
pass ([decision 0003](decisions/0003-fail-closed.md)). The repository settings this model
relies on are in [GitHub settings](github-settings.md).

## Trusted reviews on `pull_request_target`

A review needs an API key and a token that can post. A fork's `pull_request` run gets
neither, so the review runs on `pull_request_target`, which runs the **default
branch's** workflow with secrets, whatever the pull request's base.

**Covers.** Nothing the pull request controls runs:

- devloop is installed from the source the caller names, never from the pull request,
  under pinned [build tools](#build-tools) or as the [release's wheel](#the-releases-wheel);
- `devloop.toml`, lenses, the feedback store and reviewer endpoints come from the
  default branch's checkout, so a pull request cannot send a key to another host;
- the pull request's commit is only read through git, with `.gitattributes`, diff
  drivers and text conversion off, and no cache is shared with it.

**Does not cover.** Git itself parses the pull request's objects. A step you add to the
caller, or `secrets: inherit`, breaks the model.

## A pull request does not choose its own rules

`devloop changes`, `devloop size` and `devloop changelog check` run with
`--config-from HEAD^1` and read `devloop.toml` from the base commit.

**Covers.**

- A pull request cannot widen `docs.files`, raise `pr.max_lines`, add to `pr.exclude` or
  `pr.test_paths`, or move `changelog.dir` for its own run.
- `devloop size` reads attributes from the empty tree, so `* -diff` or `* binary` cannot
  make a file count 0 lines; a binary file's lines count as text, and a submodule counts
  ([decision 0031](decisions/0031-size-counts-every-file.md)). This needs git 2.41 or
  later; an older git leaves the size not judged.
- A change to `devloop.toml`, `.github/` or a skills folder is code, never docs.
- A base file that cannot be read or is invalid fails the check with exit 2, and
  `devloop changes` answers `code=true`.

**Does not cover.**

- The pull request that adopts devloop: the base has no `devloop.toml`, so its own file
  is used, and the log says so.
- `devloop doctor --check`, which reads the pull request's own file on purpose.
- The calling workflow: a `pull_request` run uses the pull request's copy. Protect
  `.github/workflows/` ([below](#statuses-any-workflow-can-post)).

### In dev-loop, the pull request's code does not run these checks

dev-loop's own `Changes from base`, `Changelog from base` and `PR size` run on
`pull_request_target` ([decision 0032](decisions/0032-dev-loop-checks-from-the-default-branch.md)).
Each control has a test in `tests/test_workflows.py`:

| Threat | Control |
|---|---|
| The pull request's code runs | No checkout. The merge is fetched to `refs/devloop/pr` and read only with `git diff`, `ls-tree` and `cat-file`; devloop comes from the default branch. |
| Secrets or a write token | No secret named; `permissions: {}`, each job reads only. |
| Script injection | No `${{ }}` in a `run:`; the number reaches the shell through `env`. |
| Credentials or git behaviour from the pull request | `persist-credentials: false`, anonymous fetch, `--no-recurse-submodules`. |
| Its own rules | `devloop.toml` is read from `refs/devloop/pr^1`. |
| A stale or forged merge | The merge's second parent must be the event's head, or the check fails. |
| A poisoned cache | No cache. |
| A label event replacing a result with a skip | Separate workflows and concurrency groups; required jobs have no `if:`. |
| A workflow the pull request adds, posting a check of the same name | The gate counts only the default branch's run of the bound workflow for this pull request; any other run of the name fails `Merge gate` (`gate.checks`, [configuration](configuration.md#gate)). |
| A writer posts `Merge gate` or `Review labels` | **Accepted**: writers are trusted. |

## What each model vendor receives

For each pull request it reviews, a reviewer's vendor receives:

- the lens, the shared finding rules and the feedback examples;
- the diff of the files matching `review.files` (up to 120,000 characters);
- the full text of up to 15 changed files (up to 250,000 characters in all);
- the names of changed files the diff leaves out.

**Covers.** By default (`gate: members` in the review caller), nothing is sent for an
outside author's pull request until a maintainer approves it; `gate: everyone` sends it
with no approval ([outside pull requests](review.md#outside-pull-requests)). `review.secret_scan`
sends nothing when the text holds a known key format
([secrets are not sent](review.md#secrets-are-not-sent)).

**Does not cover.** devloop does not redact. A password or random token has no format,
so it is sent. Turn on push protection, and keep secret-bearing files out of
`review.files`.

## Build tools

Every workflow step that installs devloop from source builds it under
`build-constraints.txt`: each build tool at one version with one wheel's hash, hashes
required, no cache. A test holds every installer step in the shared workflows to one of
the known steps. Renew the list with `uv run python scripts/renew_build_constraints.py`.
If PyPI stops serving a listed file, every install fails. Each step carries its own copy
of the list, so the fix is a devloop release with a renewed list and then moving each
caller's workflow ref to it.

### What is not pinned

- the `anthropic` extra, installed at its newest versions without hashes;
- a `#sha256=` in a URL requirement, which uv does not check;
- `replay.yml`'s packages (dev-loop only, run by hand);
- dev-loop's own `ci.yml` (`uv sync`), which holds no secret and runs the pull request's
  code anyway;
- a tag: only a full commit is fixed;
- uv, Python and the runner image, fixed by version, not hash;
- installs outside the workflows, such as `uv tool install` on your machine.

## The release's wheel

A release carries the wheel its job built from the tagged commit. Its **pin** is one line:

```text
dev-loop==X.Y.Z --hash=sha256:<64 hex digits>
```

Only the two steps that take a secret, in `review.yml` and `settings-check.yml`, accept
it ([decision 0013](decisions/0013-release-wheel-pin.md)); give the others the URL form.
The step downloads the wheel from `Jon-275/dev-loop`'s release, installs it only when
its SHA-256 matches, offline, and fails otherwise.

**Covers.** The job that holds the key builds nothing and asks no package index. A
replaced release file has another hash, so the job fails instead of installing it.

**Does not cover.**

- The moment you copy the pin: check it against the release job's "Record the wheel"
  step, or rebuild the tag with
  `uv build --wheel --build-constraints build-constraints.txt --require-build-hashes`.
- The workflow around the install: pin it to a full commit too.
- A fork's own release: the URL always names `Jon-275/dev-loop`.

These two workflows accept only the pin, a whole-input URL requirement
(`git+https://`, `https://`, `dev-loop @ ` or, for the `anthropic` reviewer's SDK,
`dev-loop[anthropic] @ `), or `.`. A bare name, a version without a hash, another
spelling, a range, an extra on a version (`dev-loop[anthropic]==X.Y.Z`) or a relative
path is refused, since a package index could answer it and `dev-loop` is not registered
on PyPI.

## Statuses any workflow can post

Any workflow in a same-repository pull request can post any commit status, a required
one included. Protect `.github/workflows/` with `CODEOWNERS` and code-owner review, so
a pull request cannot add a workflow that posts a fake pass. With one maintainer that
review cannot be required ([GitHub settings](github-settings.md)). The merge gate's
bound checks stop a fork's author
([in dev-loop](#in-dev-loop-the-pull-requests-code-does-not-run-these-checks)); a writer
is trusted. Binding a required status to GitHub Actions shuts out tokens and other apps,
not workflows: in dev-loop, `Council review` is bound so and its verdicts are posted from
CI ([decision 0035](decisions/0035-council-verdict-from-ci.md)), and a writer's own
workflow could still post one.

## A status belongs to a commit

GitHub stores a status on a commit, not a pull request. A fork can open a pull request
whose head is your branch's head, and a status written for it would replace yours.

**Covers.** `labels.yml`, `review.yml`, `council.yml`, `gate.yml`, `base.yml` and
`devloop council report --post` write no status for a fork's pull request whose head is
also the head of a branch in your repository. The job succeeds, the log says why, and
the review does not run. If the check cannot be made, the job fails.

**Does not cover.**

- Such a fork's pull request gets no status, so it cannot merge: add a commit to it.
- Branches are read when the job starts; a branch moved onto the fork's head later
  shares its statuses.
- Other workflows that post statuses need their own guard.

## Nothing a pull request names becomes a command in the job log

When `GITHUB_ACTIONS` is `true`, devloop rewrites every output line that GitHub could
read as a workflow command: `##[` becomes `# #[`, a leading `::` gets `> `, and control
and format characters are shown escaped. devloop's own `::error` and `::notice` lines
pass. Not covered: a program that imports `devloop.cli.main`, `scripts/replay.py`, the
workflows' own shell lines and `uv`'s output.

## What a failed post leaves on the run page

When GitHub did not take a review, the run summary shows what would have been posted,
as code, never the model's raw reply
([decision 0008](decisions/0008-unposted-review-on-the-run-page.md)). On a public
repository that page is public.

## Where sync writes

A branch nobody has read can choose the project's links and manifest, so `devloop sync`
writes and deletes only in the skills targets, the adapters' folders, `.devloop`, and
the one in-project file an adapter link names. A skills target may link only to another
target; below a target, no folder on the way to a file sync writes or deletes may be a
link, nor `.gemini` when sync writes the Gemini adapter; no target is in `.git`;
`AGENTS.md`, `CLAUDE.md` or `.gemini/settings.json` as a link is written through only to
a file inside the project and outside `.git`. A layout that breaks one is an error, and
nothing is written.

**Does not cover.** A branch that edits `devloop.toml` can point a target elsewhere in
the project; links inside the project's own skills folder are read and copied.

## Skills, hooks and local gates

- **Skills** are instructions an agent follows with your permissions. devloop renders
  only its own and the project's, and `devloop doctor --check` checks every copy. Read
  any community skill before you install it.
- **Git hooks** (`pre-push`, `commit-msg`) never replace another tool's hook and are fast
  feedback, not the gate: CI is ([decision 0001](decisions/0001-enforce-in-git-and-ci.md)).
- **`devloop verify`** runs `[verify]` commands with your environment and files. It is
  not a sandbox: run it only on a checkout whose tests you would run.
