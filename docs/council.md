# The council

The council is a set of roles that review tier-1 and tier-2 changes with proof: every P0
and P1 finding comes with a command that was run. Each project designs its own. This
page covers the role cards, the report, and the `Council review` status that records the
verdict on a pull request.

## Writing a role card

One Markdown file per role in `council.roles_dir` (default `devloop/council/`):

```markdown
---
name: payments
title: Payments Engineer
summoned_by: ["src/billing/**"]
tiers: [1, 2]
reviewer: money
---
Mandate: money is never lost, doubled or rounded wrong.
Checks: a double charge on retry; rounding before summing; floats for money.
Severity anchors: P0 = a customer charged twice; P1 = a rounding error in a total.
Proof methods: replay charges with injected timeouts; sum the ledger.
Decisions enforced: docs/decisions/0001-money.md
Out of scope: pricing decisions.
Known false positives: "missing retry" where the queue already retries.
```

- `name` matches the file name. `summoned_by` globs and `tiers` say when the role is
  called. Roles that share a `reviewer` run in one pass.
- `Mandate`, `Checks`, `Severity anchors` and `Proof methods` are required. An indented
  line continues the field above it.
- `Out of scope` and `Known false positives` come from the role's rejected findings.

## Planning a review

`devloop council plan` shows which roles and reviewers a change summons:

- The change is the branch's committed change since `--base` (git 2.41 or later), or the
  files given with `--paths`, relative to the project root. A `Files:` line says how many
  and from where.
- A moved file counts at its old and new path, so moving code out of a tier-1 folder does
  not lower the tier. `--paths` knows nothing about moves: name a file's old path too.
- The rules (`devloop.toml` and the role cards) are read from the `--base` commit, so a
  branch cannot change the rules it is judged by. A `Rules:` line names the base. The base
  is your local copy: fetch first.
- `--rules worktree` previews the working tree's rules instead. Its verdict says
  `Council review (a preview, not the verdict)`, and it cannot be posted. For a project
  kept in a folder of its repository it matches the project's globs against git's paths
  from the top of the repository, so it can summon too few reviewers: give `--paths`
  relative to the project there.

If the rules cannot be read at the base, the command exits 2 and says why. A base with no
`devloop.toml`, an invalid card, or a rules file or roles folder that is a link is fixed
on the base.

## The role library

`devloop council library` lists the roles devloop ships
([decision 0029](decisions/0029-council-library-takes-no-root.md)), and
`devloop council add <role>` copies one into the project to specialise.

- **Always present:** architect, test-quality, security, operability, claims-docs and
  editor.
- **Domain packs:** ml-statistics, data-engineering, crm-revops, gtm-strategy, payments,
  financial-modeling, regulated-data, frontend-ux, mobile, infrastructure, llm-apps,
  public-api.

Together they fit the default budget: five reviewers for tier 1 (core, security,
operations, claims, domain) and two for tier 2 (core, security).

## Reporting the result

The `council-review` skill writes its report to `review-pr<N>.md` in the notes folder. Its
frontmatter records what was judged: the pull request, the full `head` commit, the `tier`,
the `reviewers` that ran, the `verdict` (`"safe"` or `"not safe"`), the `findings` per
severity, and `base`, the merge base `devloop council plan` prints on its `Merge base:`
line ([decision 0034](decisions/0034-report-requires-base.md)). Plan with the pull
request's own base branch (`--base origin/<branch>`), or the merge base is not the one
GitHub compares.

`devloop council report --report <file>` judges it for the checkout's head. It exits 0
for success, 1 for pending or failure, and 2 when it could not judge.

| The report | `Council review` |
|---|---|
| The change's tier is not in `council.require_status` | success: `tier <n>: council review not required` |
| None for this head | pending: `no council report for <head> (tier <n>)` |
| For another pull request | pending: `the report is for #<n>, not #<m>` |
| For another commit | pending: `the report judged <commit>, not the head <head>: run a delta check` |
| Names no `base` | pending: `` the report names no `base`, so it cannot be posted. `` and where to find it |
| Judged with `--paths`, which compares no merge base | pending: `--paths names no merge base, so the report's base <commit> was not checked: run without --paths to judge it` |
| For another merge base than the `base` it names | pending: `the report judged against base <commit>, not <commit>: run a delta check` |
| At a less risky tier | pending: `reviewed as tier <n>, but the change is tier <m>` |
| Missing a summoned reviewer | pending: `not reviewed by: <reviewers>` |
| `not safe`, or any P0 or P1 | failure: `not safe: P0 <n>, P1 <n>, P2 <n>, P3 <n>` |
| Safe, no P0 or P1 | success: `safe: P0 0, P1 0, P2 <n>, P3 <n>` |

Pending is never a pass. A report on an older commit judged that commit, so a new push
needs a delta check and a new report. `--post` refuses a report that names no `base`
(exit 2) before it reads the pull request, and posts nothing, even where the tier needs
no council. The refusal says where `base` comes from: the plan the review followed, or
notes written then, never a plan run afterwards. A `Council review` that an older
devloop posted from such a report ("safe: base not named, …") is no longer kept: CI
judges that head again, and it goes back to pending.

### Proof blocks

A report carries each finding's proof in a fenced block that `devloop council report`
reads, beside the prose that explains it:

````markdown
1. **P1 (security): a 404 that is not "branch gone" reads as "no such branch".** (F1)

   ```proof P1 open F1
   $ gh api repos/o/r/branches/nope-missing
   {"message": "Branch not found", "status": "404"}
   ```
````

- The first line is three or more backticks, `proof`, the severity, `open` or `fixed`,
  and an id unique in the report (an ASCII letter or digit, then letters, digits, `.`,
  `-` or `_`, at most 32 characters), separated by spaces. It is on a line of its own,
  indented by spaces at most.
- Inside: a command on a line that starts with `$ `, then at least one line of what it
  printed. For a command that prints nothing, add `; echo exit=$?`.
- `open` is a finding that stands on the head; the `findings` counts include it. `fixed`
  is a finding a later commit fixed; the counts leave it out.
- If the output holds three backticks, open and close the block with more.

`--require-proof` holds the report to this, with `report` and with `report --post`:

| The body and the counts | Result |
|---|---|
| Open P0 and P1 blocks equal the P0 and P1 counts; open P2 and P3 blocks are no more than theirs | judged as above |
| A counted P0 or P1 has no open block of its severity | refused |
| A block marks open a finding the counts leave out | refused |
| A line with a proof fence that is not in the form above (a list marker or `>` before it, other words, a tab, no command or output, never closed, an id used twice) | refused |
| An odd line break (a form feed, a lone carriage return, a Unicode separator), or a count named twice in `findings` | refused |

A refused report exits 2 with its problems listed and posts nothing, so an earlier
verdict for the same head still stands. A proof fence counts wherever it is, so a report
cannot quote one as an example.

The check shows that each counted P0 and P1 has a block, not that the command is real or
shows the finding. Without `--require-proof` the body is not read, and a line
`Proof: not checked…` comes before the verdict: read the verdict from the last line.

## The Council review status

`devloop council report --post --pr <N> --report <file>` posts the verdict as the
`Council review` status on the pull request's head, with `GITHUB_TOKEN` or
`gh auth token`; where the status is bound to GitHub Actions, post it
[from CI](#posting-the-verdict-from-ci) instead. Without `--report` it posts what CI knows: pending while the head's tier
needs a council, success where none is required.

Every pending, pass and verdict devloop posts here ends with what was judged:
`[#<number> base <merge base> tier <n>]`; the two "could not" failures below do not. The text before it is cut to GitHub's 140
characters; the binding never is. Where a council is needed, CI keeps only a council's
verdict for exactly this change: a success that starts `safe:` or a failure that starts
`not safe:`, bound to this pull request, its merge base and its tier as they are now. CI
sets anything else back to pending, with a notice on the run; post the report again,
after a delta check if the files changed
([decision 0010](decisions/0010-council-verdict-identity.md)).

| State | Text | What to do |
|---|---|---|
| pending | `no council report for <head>: GitHub did not list every file: see the run` | GitHub lists at most 300 files, so the change is judged as the strictest tier that needs a council: split a large pull request, or re-run the job for a small one |
| failure | `Council review could not check this head; see the run` | re-run the job ([could not check](status-checks.md#3-could-not-check-is-a-failure)) |
| failure | `Council review could not run; re-run the job` | posted by the workflow when devloop broke; re-run, then post the report again if a verdict stood |

The other texts are in the table under [reporting the result](#reporting-the-result).

The rules that judge a post are the default branch's, read as git objects at its tip, and
a `Rules:` line names the commit. A clone that does not hold the tip exits 2: run
`git fetch`. Post from the project that owns the change, with the devloop release the
project pins.

A change that cannot be read is not judged: a failed GitHub read, a pull request that
changes no file, a malformed file record, or rules that cannot be read. The job fails,
and CI writes "could not check" on the head unless a council's verdict for this pull
request stands there. A maintainer's post that cannot read the change writes nothing.

With `--post`, devloop exits 0 when the status is success or none is due (a fork's pull
request; see [the security model](security.md#a-status-belongs-to-a-commit)), 1 when it
is pending or failure, and 2 when it could not judge.

Call the shared `council.yml` on every push, so a new head never keeps an old verdict,
and on `edited`, so a change of base is judged again. Then require `Council review`:

```yaml
on:
  pull_request_target: { types: [opened, synchronize, reopened, ready_for_review, edited] }
jobs:
  council:
    # No job on a draft, or on an edit that keeps the base; keep ready_for_review above.
    if: >-
      ${{ !github.event.pull_request.draft
      && (github.event.action != 'edited' || github.event.changes.base != null) }}
    uses: Jon-275/dev-loop/.github/workflows/council.yml@<tag>
    permissions: { contents: read, pull-requests: read, statuses: write }
    with: { devloop: "git+https://github.com/Jon-275/dev-loop@<tag>" }
```

The workflow and the `devloop` input must be the same release. One run per pull request
goes at a time, and none is cancelled. A draft gets no status until `ready_for_review`
judges its head; `devloop doctor` warns about a caller that skips drafts without that
event.

### Posting the verdict from CI

Where `Council review` is bound to GitHub Actions, as in dev-loop
([decision 0035](decisions/0035-council-verdict-from-ci.md)), a status you post with
your own token does not count: a workflow run posts the verdict. dev-loop's is
[`council-verdict.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/council-verdict.yml).
Check the report, post it as a comment on the pull request, and dispatch the workflow
on the default branch with the comment's id and the hash of its text:

```bash
devloop council report --base origin/main --report review-pr12.md  # the verdict, not posted
id="$(gh api repos/OWNER/NAME/issues/12/comments -F body=@review-pr12.md --jq .id)"
sha="$(gh api "repos/OWNER/NAME/issues/comments/$id" --jq .body | tr -d '\r' | sha256sum | cut -d ' ' -f 1)"
head="$(gh pr view 12 --json headRefOid --jq .headRefOid)"
gh workflow run council-verdict.yml --ref main -f pr=12 -f head="$head" -f comment="$id" -f sha256="$sha"
```

The run is called `Council verdict: PR 12 comment <id>`; follow it with
`gh run list --workflow council-verdict.yml` and `gh run watch <run id>`. It reads the
comment once and posts nothing, failing with the reason, when:

- it was dispatched on another branch;
- an input is not a number, or not lowercase hex of the right length;
- the comment cannot be read, is on another pull request, or was not written by the
  person who dispatched the run;
- the comment's text, carriage returns removed, does not have the hash given: it was
  edited, or the hash was taken another way. Post the report as a new comment;
- the pull request's head is not the one given: review the new head;
- the default branch moved while the run started (devloop says its tip "is not in this
  clone"): dispatch again.

Then devloop judges the report as `devloop council report --post` does and posts the
status, linked to the run; the log names the comment and the hash it checked. The run
passes when a status was posted; read it on
the head: only a description that starts `safe:` or `not safe:` is the verdict, and
pending says why the report does not fit the change. A run that fails posts nothing, so
what stood on the head stays.

The run shares one queue with the Council status run of the same pull request, and
GitHub keeps only the newest waiting run of a queue. So either can replace the other
while it waits, and the replaced run shows as cancelled:

- a verdict run replaced by a Council status run (a push): dispatch again, for the new
  head;
- a Council status run replaced by a verdict run: the new head may have no
  `Council review` status at all. Re-run the cancelled "Council status" run, or push
  again.

This is kept rather than giving the two runs separate queues: run side by side, CI's
pending could land over the verdict just posted.

Another project can copy the workflow, with the devloop release it pins in place of
`DEVLOOP: "."`.

## What the status proves

A `Council review` success says one of two things, and its text says which: the change's
tier needs no council, or a report was posted that says a council found this pull
request, head and merge base safe. It is a record that someone with write access posted,
not proof of the review: read the report. Anyone who can write statuses can post one, so
require it alongside branch protection that limits who can push. Bound to GitHub
Actions, the check counts only statuses a workflow run here wrote, but any workflow
with `statuses: write` can write one, a same-repository pull request's own included
([the security model](security.md#statuses-any-workflow-can-post)).

## In dev-loop itself

dev-loop calls `council.yml` on its own pull requests, on each push and each change of
base
([`council-trusted.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/council-trusted.yml)).
A pending `Council review` means a council review is owed on this head and none is
recorded. It blocks the merge: `main` requires the status (decision 0010). Verdicts are
posted only through `council-verdict.yml`
([decision 0035](decisions/0035-council-verdict-from-ci.md)), so that the check can be
bound to GitHub Actions; the job named "Council verdict post" passing means a status
was posted, not that it is a pass.
`Merge gate` does not count it. The job named "Council review run" passing means the
status was written, not that a council reviewed anything. Only a success whose
description starts "safe:" is a council's verdict.

Not fixed: when GitHub itself moves a pull request to another base (its base branch was
deleted after a merge), it has sent `edited` each time we looked (three pull requests
here), but its documentation does not say so: if no run starts, re-run the job.
A verdict that says it judged this change is kept whoever posted it; after a run that
could not read the change, a verdict for this pull request is left whatever base and tier
it names; a role card changed at the same tier does not drop a verdict; two pull requests
on one commit share the status, and each one's run replaces the other's verdict with its
own status; a run that times out or is cancelled writes nothing; and where the tier needs
no council the status is a pass whatever a posted report says, a "not safe" one included.
devloop cannot tell a `base` written at review time from one added afterwards: a report
given a base from a plan run after a retarget passes for the new base. The skill says
never to do that.
No status is written for a pull request that was open before the workflow existed, until
its next push; for one whose base branch does not have the workflow; or for a fork's pull
request on a commit that a branch here heads.

## Drift warnings

`devloop doctor` and `devloop council check` warn, without failing, when the council may
no longer fit the project:

- **A signal no role covers:** a dependency or file that calls for a pack the council has
  no card for, such as `stripe` for payments or `*.tf` for infrastructure. Add the pack
  with `devloop council add <pack>`, or list it in `council.declined`.
- **A decision no role enforces:** a file in `docs/decisions/` that no card names under
  "Decisions enforced".
- **A caller of `council.yml` without `edited`**, where a tier needs the council: no run
  starts when a pull request's base changes.
- **A merge gate told to wait for `Council review`:** the gate counts only the workflow
  account's statuses, so it never passes such a pull request. Set `gate.statuses` without
  it and require `Council review` as its own check.
- **A caller of `base.yml` that leaves out an event** of the seven the
  [Base check](base-check.md) needs.

A project without role cards gets only the last three. The workflow checks read the text
of the workflows at the project's root, so they can miss a caller written in an unusual
way.

## Building with the council

For a tier-1 or tier-2 change, the `council-build` skill writes a short brief, runs
`devloop council plan --paths <the paths the change will touch>`, and asks each reviewer
for a design in its own area: what must hold, what the reader sees, the decisions that
bind it and the tests that would prove it. The author folds those into one design, takes
any owner's choice to the owner, and only then builds. A design round is not a verdict:
`council-review` still judges the finished change.

## Designing and proving a council

Run the `council-design` skill. It scans the project, interviews the owner, picks and
specialises cards, groups them within `council.max_reviewers`, and records the council as
a decision record (`docs/decisions/NNNN-council.md`).

Trust a new council only once it catches known defects: run it on past pull requests
before their fixes and measure recall and precision against a bar the owner sets, such as
70% of replayed P0 and P1 defects.

## Keeping it current

`devloop doctor` fails when a card is invalid, a `summoned_by` glob matches no file, a
named decision file does not exist, or a tier has more reviewers than its budget.

Review the council each quarter. Add a role where accepted findings cluster in an area no
role covers, merge or retire a role with almost no unique accepted findings, and re-run
the proof after any change, in a pull request that updates the council's decision record.
