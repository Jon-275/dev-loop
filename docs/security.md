# Security model

## Trusted reviews on `pull_request_target`

A model review needs an API key and a token that can post comments and statuses. A
`pull_request` workflow from a fork gets neither, so the review runs on
`pull_request_target`, which runs the **base branch's** copy of the workflow with secrets.
That is safe only if nothing the pull request controls is executed:

- devloop is installed from the source the caller names (a release; in dev-loop
  itself, the base branch's checkout), never from the pull request. It is built there
  with build tools fixed by version and hash ([build tools](#build-tools)), or it is
  the release's wheel, taken only when its SHA-256 is the one the caller pinned
  ([the release's wheel](#the-releases-wheel)).
- `devloop.toml`, the lenses, the feedback store and the reviewer endpoints are read from
  the base branch's checkout. A pull request cannot point a key at another host.
- The pull request's commit is fetched apart and only read through git, with its
  `.gitattributes`, diff drivers and text conversion disabled. Nothing in it is installed,
  imported or run, and no cache is shared with it.

The `Review labels` reply workflow runs on review events with no secrets and the default
token, using the base branch's devloop.

## A pull request does not choose its own rules

`pr-hygiene.yml`, `pr-validation.yml` and `pr-size.yml` run on `pull_request`, so the
`devloop.toml` in their checkout is the pull request's own copy. The checks that judge a
pull request do not use that copy.

- **Rules come from the base.** `devloop changes`, `devloop size` and
  `devloop changelog check` run with `--config-from HEAD^1` and read `devloop.toml` from
  the base commit. A pull request cannot widen `docs.files`, raise `pr.max_lines`, add
  to `pr.exclude` or `pr.test_paths`, or move `changelog.dir` for its own run. A change
  to these settings takes effect from the next pull request.
- **No `.gitattributes` changes the size.** `devloop size` reads attributes from the
  empty tree, not from the checkout, so `* -diff` or `* binary` in the pull request (or
  in the base) cannot make its files count 0 lines. Only the machine's own attributes
  (`$GIT_DIR/info/attributes`, `core.attributesFile`), which no pull request can set,
  and a file's content decide whether git calls a file binary. A binary file, one NUL
  byte being enough, has its lines counted as text and is named under "Binary files,
  their lines counted as text" ([decision 0031](decisions/0031-size-counts-every-file.md)).
  A submodule counts even if `.gitmodules` says `ignore = all`. This needs git 2.41 or
  later; an older git leaves the size not judged.
- **A change to `devloop.toml` is code.** Like a change under `.github/` or a skills
  folder, it never skips the caller's code checks.
- **A base with no `devloop.toml`.** This is the pull request that adopts devloop. Its
  own file is used, and the log says so. It is the only case where a pull request's own
  rules apply.
- **A base file that cannot be read or is not valid.** The check fails with exit code 2,
  and `devloop changes` answers `code=true`. It never falls back without saying so.

`devloop doctor --check` still reads the pull request's own `devloop.toml`. That is on
purpose: the file must be valid once the pull request is merged.

This protects the rules, not the workflow. A `pull_request` run uses the pull request's
copy of the calling workflow. So protect `.github/workflows/` as described under
[Statuses any workflow can post](#statuses-any-workflow-can-post), and pin the shared
workflow and devloop to a release.

### In dev-loop, the pull request's code does not run these checks

dev-loop's own changes, changelog and size checks (`Changes from base`,
`Changelog from base`, `PR size`) run on `pull_request_target`
([decision 0032](decisions/0032-dev-loop-checks-from-the-default-branch.md)). That event
runs the default branch's workflow, which may hold a write token and secrets, while the
pull request's author controls its content. Each control below has a test in
`tests/test_workflows.py`:

| Threat | Control |
|---|---|
| The pull request's code runs | Nothing from it is checked out, installed, imported or run. Its merge is fetched into `refs/devloop/pr` and read only with `git diff`, `ls-tree` and `cat-file` (`--merge`); devloop is installed from the default branch's checkout |
| Secrets, or a token that can write | The files name no secret. `permissions: {}` at the top; each job reads contents, and the size job also reads pull requests, with the token only in that step's `env` |
| Script injection | No `${{ }}` in a `run:`; the pull request number reaches the shell through `env`. Its title and branch name are never used |
| Credentials or git behaviour from the pull request | `persist-credentials: false` and an anonymous fetch. No checkout, so its `.gitattributes`, `.gitmodules` and hooks never reach the disk; `--no-recurse-submodules` |
| Its own rules | `devloop.toml` is read from `refs/devloop/pr^1`, the base GitHub merged it into |
| A stale or forged merge, or a payload that cannot be read | The merge's second parent must be the event's `pull_request.head.sha`, or the check is not judged and fails |
| A poisoned cache | No cache is restored or saved |
| A label event replacing a required result with a skip | Two workflows with concurrency groups of their own, keyed on the pull request number; the required jobs have no `if:` |
| A workflow the pull request adds, with a job of the same name | Its check run comes from the same GitHub Actions app, so branch protection alone would take its pass. The merge gate checks where each of the three came from: a run of the default branch's file, started by `pull_request_target`, on this head, whose `run-name` names this pull request and whose every called workflow is the default branch's. The default branch's run for another pull request on the same head is left aside, so a second pull request cannot block this one. Any other check run of the name, from any app, fails `Merge gate` in both lanes. Closed for a fork's author once `Merge gate` is a required check (decision 0032, step 6). Tests: `tests/gate/test_gate_origin.py` (one forged run per rule), `tests/gate/test_gate_reader.py` (`test_a_check_run_of_the_name_from_another_app_fails_the_gate` and the could-not-check reads), `tests/test_workflows.py` (`test_each_own_check_workflow_names_its_pull_request_in_its_run_name`, `test_each_own_check_workflow_ends_by_waking_the_default_branch_s_gate`) |
| A same-repository writer posts `Merge gate` or `Review labels` | **Accepted.** Anyone with push access can post a commit status with the Actions token, from a workflow of their own or from the pull request's copy of `labels-replies.yml`, and nothing here stops that. People with push access are trusted (decision 0032); a dedicated GitHub App that alone posts the gate waits for the move to the organisation at public launch. See [Statuses any workflow can post](#statuses-any-workflow-can-post) |

Residual risk: git itself parses the pull request's objects, as it does for the review
and council workflows. `devloop doctor --check` in `ci.yml` still runs the pull
request's own code, on purpose: the layout must match the pull request's own files.

`devloop council report --post` reads those rules as git objects at the commit GitHub
names as the default branch's tip. Two limits: it trusts that GitHub resolves `HEAD` to
that branch, and it trusts the clone's object store. Git checks a commit against its id
but not every file or folder it reads from it, so someone who can write into the clone
where a maintainer posts could plant other rules. That access already lets them run
code as the maintainer (hooks, git configuration); CI's fresh checkout is not exposed.

## What each model vendor receives

For each pull request a reviewer reviews, its vendor receives:

- the reviewer's lens, the shared finding rules, and the feedback examples;
- the diff of the files matching `review.files` (up to 120,000 characters);
- the full text of up to 15 changed files (up to 250,000 characters in all);
- the names of changed files the diff leaves out.

By default nothing is sent for a pull request from an outside author until a maintainer
has looked at it and added the approval label
([outside pull requests](review.md#outside-pull-requests)).

devloop does not redact that text. Before the first request it checks what it is about
to send for likely secrets (`review.secret_scan`, on by default). If it finds one, it
sends nothing to any reviewer and the check fails
([secrets are not sent](review.md#secrets-are-not-sent)). The check knows exact key
formats only. A password or a random token has no such format, so one committed in a
pull request is still sent to every reviewer's vendor. Turn on secret scanning with push
protection, and leave secret-bearing files out of `review.files`.

## Build tools

The shared workflows that use devloop install it from source, so a run builds it. The
build backend (hatchling) and everything it needs are listed in `build-constraints.txt`,
each at one version with the hash of one wheel. Every workflow step that installs
devloop writes its own copy of that list and builds under it with hashes required: a
build tool whose file changed, or one that is not on the list, fails the step. No step
falls back to an unpinned build, and none reuses a cache, because a wheel of devloop
already in the cache can be used as it is, with no build and so no check. A workflow
called from another repository has no checkout of dev-loop, which is why each step
carries a copy.

A test holds this in place: any workflow step that names an installer (uv, pip, pipx,
`python -m pip` or `build`, and a few more, by any path) must be, word for word, one of
the five known install steps, and each step that is not is named. The test goes by
the command's name, so a step that hides the name, or an action that installs, is for
review to catch.

To renew the list, run `uv run python scripts/renew_build_constraints.py`. It resolves
the tools again, keeps the wheel's hash for each, writes the file and updates every
step's copy. The tests then build devloop under the new list.

If PyPI stops serving a listed file, every install fails, and so does every check that
needs devloop, in every project that calls these workflows. The list travels with the
workflow, not with the `devloop` input, so the fix is a devloop release with a renewed
list and then moving the workflow's ref in each project. In dev-loop itself the
reviews of that renewal run the base branch's copy and fail for the same reason, so
the owner has to merge it past them.

### What is not pinned

- **The `anthropic` extra.** `dev-loop[anthropic]` installs the SDK and what it needs
  at their newest versions, without hashes, into the job that holds the key. The build
  constraints cover build tools, not these. A release pin
  ([the release's wheel](#the-releases-wheel)) cannot name an extra: a reviewer that
  needs the SDK stays on the URL form.
- **A hash in a URL.** `...whl#sha256=...` in a URL requirement is not checked when uv
  installs a tool (seen with uv 0.13.6: a wheel with another hash was installed). Only
  the release pin is checked. The two workflows that take a secret accept such a URL
  today.
- **The replay job's packages.** `replay.yml`, which only dev-loop runs, by hand,
  installs `google-genai`, `openai` and `requests` by version range, without hashes,
  into a job that holds model keys and a read token.
- **dev-loop's own CI.** `ci.yml` installs with `uv sync` and builds devloop without
  the constraints. That job holds no secret and runs the pull request's own code. It
  restores and saves no cache: a full run's code, on the default branch, could write one.
- **A tag.** `@<tag>` names whatever the tag points at, and a tag can be moved. Only a
  full commit is fixed, for the `devloop` input and for the workflow you call.
- **uv, Python and the runner image.** uv and Python are fixed by version, not by
  hash, and the runner is `ubuntu-24.04` as GitHub provides it that day.
- **PyPI must serve the listed files** (above).
- **The hash check is a uv preview feature** (`--require-build-hashes`) in the pinned
  uv 0.13.7. dev-loop's CI runs real builds with that version on every pull request,
  so a change of uv version is tested against it there.
- **Another source for the `devloop` input.** A fork that builds with other tools
  fails to install until its tools are on the list.
- **Installs outside the workflows**, such as `uv tool install` on your machine.

## The release's wheel

From the first release after 0.13.0, a release carries one file: the wheel the release
job built from the tagged commit, under the build tools above. Its identity is its
version and the SHA-256 of its bytes, written as one line, the **pin**:

```text
dev-loop==X.Y.Z --hash=sha256:<64 hex digits>
```

**Which workflows take it.** Two of the 17 steps in the shared workflows that install
devloop take the pin: the ones in `review.yml` and `settings-check.yml`, the two that
take a secret. The other 15 hold only the job's own `github.token`: 14 install with
`uv tool install`, which refuses the pin as a requirement it cannot parse ("Trailing
`--hash=...` is not allowed", uv 0.13.6) before any network call, and one, in
`drift-check.yml`, runs devloop with `uvx --from`. Give those the URL form. The pin is
opt-in, and taken at those two steps only, by the owner's
[decision 0013](decisions/0013-release-wheel-pin.md); when it becomes the default is not
decided.

**What the step does.** It downloads
`releases/download/vX.Y.Z/dev_loop-X.Y.Z-py3-none-any.whl` from `Jon-275/dev-loop`
over the network, computes the file's SHA-256, and installs the file only when it is
the one in the pin. The install itself is offline: no package index and no build. A
missing file, a failed download or another hash fails the step with an error that
names the cause, and nothing is installed; `review.yml` then posts its failure status
as for any review that could not run. The job that holds the key so builds nothing and
asks PyPI for nothing. The URL always names `Jon-275/dev-loop`, so a fork's own
release cannot be installed by pin; a fork keeps the URL form ([decision 0013](decisions/0013-release-wheel-pin.md)).

**Where the hash comes from.** From your own workflow file, on your default branch,
where a pull request you reviewed put it. No job reads a hash from the release page.
The release page is only where you copy the pin from, once per upgrade, so:

- Anyone who can write to dev-loop can replace a release's file and edit its notes.
  After you have pinned, a replaced file has another hash and your job fails: you lose
  the review until it is put right, not the key.
- At the moment you copy the pin, you trust that the page shows the wheel the release
  job built. To check it, compare with the pin the release job printed in its run
  (the "Record the wheel" step and the run's summary, which a writer can delete but
  not edit), or rebuild it: check out the tag and run
  `uv build --wheel --build-constraints build-constraints.txt --require-build-hashes`.
  The build gives the same file from another folder at another time on one machine,
  which a test holds; that macOS and the Linux runner give the same file is expected
  and not proved. When they do, `sha256sum dist/*.whl` prints the pin's hash.
- The pin fixes devloop, not the workflow that installs it. Pin the workflow to a full
  commit too: a moved tag changes the steps around the install.

**What the two workflows refuse.** By the owner's [decision 0013](decisions/0013-release-wheel-pin.md), they take only three shapes of
`devloop` input: the pin, a URL requirement that is the whole input and starts with
`git+https://`, `https://` or `dev-loop @ ` (such as
`git+https://github.com/Jon-275/dev-loop@<full commit>`), or `.`. A URL anywhere else
in the input is refused: in `dev-loop==X.Y.Z ; platform_release != "x://y"` it sits
in a marker, and uv takes `dev-loop` from an index. Anything else is refused before anything runs: a bare name
(`dev-loop`), a version with no hash (`dev-loop==X.Y.Z`), another spelling of the name
(`dev_loop==X.Y.Z`), a version range, an extra (`dev-loop[anthropic]==X.Y.Z`), and a
relative path such as `./`. Each of these, but the path, is a request a package index
would answer. The name `dev-loop` is not registered on PyPI, so anyone could register
it, and a wheel from there needs no build, so no hash would be checked.

## What a failed post leaves on the run page

When a review was written but GitHub did not take it, the run's summary page holds what
would have been posted: the summary and the inline comments, as built for the pull
request. On a public repository that page is public, as the review would have been. It
is written to the step summary file only, so no line of it is read as a workflow
command, and it is never the model's raw reply. File names and model text are shown
there as code, not rendered, so neither can add a heading or HTML to the page
([decision 0008](decisions/0008-unposted-review-on-the-run-page.md)).

## Nothing a pull request names becomes a command in the job log

A GitHub Actions runner reads a line of a job's output as a command when it starts with
`::`, and also when `##[` appears anywhere in it. That is read from the runner's source
(`actions/runner`, 30 November 2026), not tried on a real run. A pull request chooses
its file names and, where a check reads them, the values in its own `devloop.toml`, and
devloop prints both. So when `GITHUB_ACTIONS` is `true`, the `devloop` command judges
every line it writes to standard output and standard error before writing it:

- `##[` is shown as `# #[`;
- a line whose first text is `::` gets `> ` in front;
- a control or format character (Unicode Cc and Cf, zero-width ones included) or a lone
  surrogate is shown as its escape (`\x1b`, `\u200b`), and so is a character the output
  cannot encode;
- characters outside ASCII between `#`, `#` and `[`, or before a leading `::`, do not
  hide them.

devloop's own `::error` and `::notice` lines pass. When a line was altered and the run
ends normally, one last line on standard error says how many. Output sent to a file or a
pipe in a workflow is judged the same way, so it is safe to print later; a line that was
altered is not byte-exact there. devloop has no option to turn this off: the variable
is the switch, and a step that unsets it is not guarded.

Outside GitHub Actions what a run prints is unchanged, with three differences: devloop's
own `::error` and `::notice` lines show a control or format character as its escape
everywhere, an error's traceback now starts in `entry`, and an interrupt exits with
code 130 instead of dying of the signal.

Not covered:

- a program that imports `devloop.cli.main` and calls it, and `scripts/replay.py`;
- the workflows' own shell lines (they print `gh`'s answers, not devloop's) and the
  output of `uv` while it installs devloop;
- an editable install made before this release, which keeps the old entry until it is
  reinstalled;
- a process that is killed: complete lines are already out, a line it had not finished
  is lost, and nothing unjudged is written.

## Statuses any workflow can post

Any workflow in a same-repository pull request can post any commit status, including a
required one such as `Gemini review`. A required status is only as trustworthy as the
workflows that can run. Protect `.github/workflows/` with a `CODEOWNERS` entry and
require code-owner review, so a pull request cannot add a workflow that posts a fake pass.
With one maintainer that review cannot be required; [GitHub settings](github-settings.md)
says what to do then, and lists the other repository settings this model relies on.
In dev-loop the merge gate also checks where its own three checks came from, which stops
a fork's author; a writer here is trusted
([in dev-loop](#in-dev-loop-the-pull-requests-code-does-not-run-these-checks)).

## A status belongs to a commit

GitHub stores a commit status on the commit, not on the pull request. That matters when
two pull requests share a head commit. Anyone can point a branch in their fork at the
head of one of your branches and open a pull request from it. A status written for that
pull request would replace the status your own pull request earned on the same commit.

`Review labels` shows the risk. The fork's pull request has no review threads, so it
passes, and that pass would replace a failure on yours.

So devloop writes no status for a pull request from a fork when its head commit is also
the head of a branch in your repository. This applies to `labels.yml`, `review.yml`,
`council.yml`, `gate.yml`, `base.yml` and `devloop council report --post`:

- No status is written, neither pending nor a result. The log says why, and the job
  succeeds.
- The review does not run, so no key is used.
- A fork that has been deleted still counts as a fork.
- A pull request from your own repository is not checked and behaves as before.
- If the check cannot be made, the job fails. It may still post a failure, which can
  never let a pull request pass.

Limits:

- A fork's pull request in this state gets no status, so it cannot merge where those
  statuses are required. Add a commit to it, or open it from a branch in the repository.
- The branches are read when the job starts. If you later push a contributor's commit,
  unchanged, to a branch of your own, that branch shares the statuses the fork's pull
  request already has on the commit. Check them, or add a commit.
- Only devloop's workflows have this check. Any other workflow that posts a status on
  `pull_request_target` or on review events needs its own.

## Skills supply chain

Skills are instructions an agent follows with the user's permissions. devloop renders only
its own skills and the project's, from files in the repository, and every rendered copy is
checked by `devloop doctor --check`. Never install a community skill without reading it:
malicious skills have been found in public registries.

## Where sync writes

`devloop sync` runs in a checkout, sometimes of a branch nobody has read yet, and that
branch chooses the project's links and its manifest. So neither says where sync may write.
Every write and delete lands in one of the project's own skills targets, in the folder of
an adapter, in `.devloop`, or in the one file inside the project that an adapter link names:

- a skills target may be a link only to another folder in `agents.skills_targets`, so two
  targets can be one folder (`.claude/skills` linked to `../.agents/skills`);
- below a target, no folder on the way to a file sync writes or deletes is a link, and
  `.gemini` is not a link in a project that uses Gemini;
- no target is inside `.git`;
- `AGENTS.md`, `CLAUDE.md` or `.gemini/settings.json` that is itself a link is written
  through only to a file inside the project and outside `.git`;
- sync's own working files, `.devloop/tmp` and its lock, are never reached through a link.

A layout that breaks one of these is an error from `sync` and a problem in `doctor`, and
nothing is written or deleted. The first three are judged together, before a skill folder
is walked or an adapter is read, and one error names every such link. Sync does not
replace or remove a linked folder: it is the project's. A link at the place of a
file inside a rendered skill's folder is different: that folder is sync's, so the link is
replaced or deleted like any file there, and what it named is left alone.

Not covered:

- a skills target is any folder the project names in `devloop.toml`, so a branch that
  edits that file can point one elsewhere in the project;
- an adapter that is a link to another file inside the project is written through to it;
- a file or folder in the project's own skills folder that is a link is read and copied
  like any other;
- a linked folder inside a rendered skill that leads to no file sync writes is left as it
  is, and nothing is read or written through it.

## Hooks

The git hooks devloop installs (`pre-push`, `commit-msg`) never replace another tool's
hook, and the `commit-msg` hook never blocks a commit. They are fast feedback, not the
gate: CI is.

## Local gates

`devloop verify` runs the commands in `[verify]` of this checkout's `devloop.toml`, with
your environment (without `GIT_*`) and your files, in the project root. It is not a
sandbox: running it on someone else's branch runs their commands, as running their tests
would. Run it only on a checkout whose tests you would run. It never runs in CI.
