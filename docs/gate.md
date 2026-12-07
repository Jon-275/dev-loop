# Merge gate

The merge gate is one commit status, `Merge gate` by default, that says whether a pull
request may merge as far as the reviews go. Require it in branch protection in place of
one status per reviewer, so a pull request of documents only does not wait for reviewers
that never run.

`devloop gate` decides it, and the shared workflow `gate.yml` runs it. The settings are
the [`[gate]` table](configuration.md#gate) of `devloop.toml`.

## Two lanes

A pull request is in the **light lane** when every changed file is a document:

- the path matches a `gate.light` glob, in exactly that spelling. By default these are
  Markdown and images under `docs/`, a `.md` file directly under the changelog folder,
  and `README.md`, `CONTRIBUTING.md`, `SUPPORT.md` and `CODE_OF_CONDUCT.md` at the root;
- the path is plain: ASCII letters, digits, `.`, `_`, `-` and `/`, at most 200
  characters, with no part that starts with `.` or `-`;
- the file is a regular file that cannot be run (git mode `100644`), unless it was removed;
- a renamed file is a document under both names;
- no path differs only by case from another changed path or from a path on the default
  branch;
- the pull request changes at most `gate.max_light_files` files (100 by default).

The light lane waits for no reviewer. Markdown and SVG can hold raw HTML or script, so if
the project publishes its docs, read such changes from outside authors as you would read
code.

Everything else is in the **strict lane**. It needs every status in `gate.statuses` and
every check in `gate.checks` to have passed on the head commit.

## Control files

A control file defines, configures or is run by a check, a reviewer or an agent. It is
never a document. These are built in, compared without regard to case:

- any hidden file or folder, such as `.github/`, `.claude/` or `.gitattributes`;
- `devloop.toml` and the `devloop/` folder;
- the folders and files `devloop.toml` names: the skills and the folders they are
  rendered to, the lenses, the council roles, the lessons seed, page and rules file, and
  the review's feedback and patterns files;
- in any folder: `AGENTS.*`, `CLAUDE.*`, `AGENT.md`, `GEMINI.md`, `SKILL.md`,
  `pyproject.toml`, `setup.py`, `setup.cfg`, `conftest.py`, `sitecustomize.py`,
  `usercustomize.py`, `*.pth`, `mypy.ini`, `pytest.ini`, `.pytest.ini`, `pytest.toml`,
  `.pytest.toml`, `tox.ini`, `ruff.toml`, `uv.toml`, `Dockerfile`, `Dockerfile.*` and
  `CODEOWNERS`;
- at the root: `uv.lock`, `mkdocs.yml` and `docker-compose.yml`.

`gate.control` adds more, such as `scripts/**`. It cannot remove a built-in one. The
built-in list is for a Python project; add other tools' settings to `gate.control`.

A pull request that changes a control file is strict. If its author is not trusted, it
never passes, because its own checks may have run with its own copy of the rules. A
maintainer opens the change again from a branch of the repository.

## Who is trusted

- The owner, members and collaborators, as GitHub reports the author's association.
- A bot in `gate.trusted_bots` (Dependabot by default), or the workflow account
  `github-actions[bot]`, when the pull request comes from a branch of the repository.

Only a trusted author's change to a control file can pass. For a trusted author, a check
that ended `skipped` or `neutral` passes; for anyone else the gate waits for `success`.

## The verdict

| State | Text | What to do |
|---|---|---|
| success | `Light lane (documents only): no outside review needed` | nothing |
| success | `Strict lane (<why>): reviews complete` | nothing |
| pending | `Strict lane (<why>): waiting for <names>` | wait for the named reviews; a missing one is never a pass |
| pending | `Light lane: waiting for <names>` | wait for the named check bound to its workflow (below) |
| failure | `Strict lane (<why>): failed: <names>` | fix what the named reviews found, then push |
| failure | `Light lane: failed: <names>` | a `gate.light_blocks` status (`Review labels` by default: label the finding threads) or a check bound to its workflow failed: read the named one |
| failure | `Not judged (<why>): a maintainer re-opens it from a branch here` | the author is not trusted, and control files change or the changed files could not be read whole: a maintainer opens the change again from a branch of the repository |
| failure | `The merge gate could not check this head; re-run it` | re-run the job ([could not check](status-checks.md#3-could-not-check-is-a-failure)) |
| failure | `The merge gate could not run; re-run it` | posted by the workflow when the run broke before devloop answered: re-run the job |

`<why>` is the reason the pull request is strict, such as `files other than documents
change` or `the list of changed files is not complete`. When the names do not fit in the
status, the text gives their number and the run's log names each one.

`devloop gate` exits 0 when it posted a verdict or no status was due, 1 when it could not
check, and 2 when it cannot start: `GITHUB_TOKEN` is missing, `--repo` is not
`owner/name`, `--pr` is missing or not positive, `devloop.toml` cannot be read, its `gate.context` differs from the
workflow's `context` input, or `GITHUB_OUTPUT` cannot be written.

The gate posts nothing for a closed pull request, one into a branch other than the
default one, or a fork's pull request whose head commit also heads a branch here
([rule 1](status-checks.md#1-a-status-belongs-to-a-commit-so-guard-before-any-write)).

One limit is known. The guard does not cover two pull requests from forks on one head
commit. An outside author's pull request on a member's fork head can turn the shared
status to `failure`, never to green. Then run the gate again for the member's pull
request, or push to it.

## What it trusts

- A status counts only when the workflow account `github-actions[bot]` posted it. The
  newest one counts.
- A check counts only under its name and from the app whose id `gate.checks` gives.
- A check bound to its workflow (`workflow` and `title` in `gate.checks`) counts only
  from a run of that file that GitHub started on `pull_request_target` on this head,
  whose `run-name` is exactly `<title> #<number>`, and whose every called workflow comes
  from the default branch (call the gate last, so there is at least one). Only a success
  passes. Any other check run of that name, from any app, fails the gate in both lanes,
  and the light lane waits for the check too. Such a run for another pull request on the
  same head is left aside. A workflow the pull request adds, with a job of the same name,
  is caught this way ([decision 0032](decisions/0032-dev-loop-checks-from-the-default-branch.md)).
  The gate job then needs `actions: read`, which `gate.yml` does not ask for: call
  `gate-bound.yml`, which adds it. Without it the gate fails as could not check and says
  so.
- The changed files are read by the base and head commits, and the list must cover as
  many commits and files as the pull request reports. A list that cannot be read whole
  is strict, never light.
- `devloop` and `devloop.toml` come from the default branch, so a change to `[gate]`
  takes effect once it is merged.

Any workflow on a branch of the repository can post a status as the workflow account
([statuses any workflow can post](security.md#statuses-any-workflow-can-post)). Protect
`.github/workflows/` with a code-owner review.

## Base check

With `gate.base_check = true`, both lanes also need the pull request's
[`Base check`](base-check.md): the checks on the head must stand for the base it would
merge into ([decision 0033](decisions/0033-gate-reads-base-check.md)). It is off by
default, so a project without a `base.yml` caller is unchanged. On, the gate needs both:

- **The base job passed.** `gate.checks` must name the base job once: its check run is
  `<caller job> / Base check run`, such as `base / Base check run`, bound to the caller
  (`workflow`, `title`, a `run-name` of `<title> #<number>` and a last job that calls the
  gate), as dev-loop does, so only the default branch's run for this pull request
  counts. An unbound entry is refused: by name alone, a newer run still waiting is not
  seen, and another pull request's run on the same head could decide. Its newest run must have succeeded, and none of that file's runs for this pull
  request may be waiting with no check run of the job yet. A
  skipped run never passes, whoever the author is.
- **The status stands for this base.** Of the `Base check` statuses the workflow
  account posted on the head, the newest (by id) that is this pull request's decides.
  Another pull request's, or one that names none, is left aside. It passes only as a
  success whose record names the default branch's tip, which the gate reads last in
  each pass. A success recorded at another tip judged an older base: the gate waits.
  At 1,000 `Base check` statuses on the head, from any account, GitHub takes no more, so
  the gate fails.

| The gate's log says | What to do |
|---|---|
| `Base check: waiting (no Base check for this pull request yet)` | wait for the base job; if none runs, push |
| `Base check: waiting (Base check judged base <a>, the base is now <b>: re-run Base status)` | the default branch moved since the base job ran: re-run that run's jobs (its last job runs the gate again), or push |
| `Base check: failed (Base check failed: see its status)` | do what the status says ([base check](base-check.md#what-it-says)) |
| `Base check: failed (1,000 statuses on this head: push a new commit)` | push |
| `<caller job> / Base check run: waiting (a newer run has not started it)` | wait for that run of the caller to start its job |

Nothing runs the base job when the default branch moves, so a gate woken then (by a
review, or by `gate-refresh.yml`) waits until the base job runs again. Call the gate as
the last job of the base caller, or the gate is not run again when the base job ends.

## Full checks

With `gate.full_workflow` set and `gate-full.yml` called in place of `gate.yml`, the
strict lane also needs one full run on the exact head and test merge. The gate starts it
once every other review has passed, and judges the run itself, never a `Full checks`
status ([the merge gate and the full run](checks.md#the-merge-gate-and-the-full-run)).

## When it runs

Call `gate.yml` as the last job of each workflow that posts something the gate reads:

```yaml
gate:
  needs: [labels]
  if: always()
  uses: Jon-275/dev-loop/.github/workflows/gate.yml@<tag>
  permissions: { checks: read, contents: read, pull-requests: read, statuses: write }
  with:
    devloop: "git+https://github.com/Jon-275/dev-loop@<tag>"
    pr: ${{ inputs.pr }}   # only in a caller with a manual trigger
```

- Call it from the workflow of the model reviews (a push, an open or reopen, a label) and
  from the one that runs `labels.yml` on reviews and replies.
- If the gate reads an app's check, also start it on `check_run` `completed`.
- Add `workflow_dispatch` with a `pr` input to one caller, to run the gate by hand.

One run judges a pull request at a time
([rule 4](status-checks.md#4-one-run-at-a-time-for-each-pull-request-and-never-cancel-one)).

A fork's pull request gets no gate run on a review or reply (its token is read-only
there, so skip the job with
`github.event.pull_request.head.repo.full_name == github.repository`), nor when a check
run finishes (that event does not name it). The next push runs the gate, and so does a
manual run.

## Rolling it out

1. **Report it.** Add the gate job to the callers and merge. The status appears on every
   pull request, and nothing requires it.
2. **Compare it.** On real pull requests, check the gate against the statuses it
   replaces: a strict pull request before and after its reviews pass, one of documents
   only, one from a fork, and one whose branch was updated from the base. The gate must
   be `success` only when each of those statuses would let the pull request merge.
3. **Require it.** In branch protection, require `Merge gate` and remove the reviewers'
   statuses and `Review labels`. They still decide every strict pull request, through the
   gate. Keep the code checks required.

Require it only on the default branch. The gate gives no verdict for a pull request into
another branch.

If you set `gate.context`, require that name, and pass the same name as the workflow's
`context` input. `devloop gate` does not start when the two differ.

## A second gate beside another

To compare the gate with a status a project already posts as `Merge gate`, give the new
one another name with `gate.context` and the workflow's `context` input. Runs queue per
name, so the two never wait on or replace each other. Require the new name only once the
two have agreed on real pull requests.
