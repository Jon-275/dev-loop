# The council

The council is a set of roles that review tier-1 and tier-2 changes with proof: every P0
and P1 finding comes with a command that was run. Each project designs its own.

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

- `name` matches the file name; `summoned_by` globs and `tiers` say when the role is
  called; roles that share a `reviewer` run in one pass.
- `Mandate`, `Checks`, `Severity anchors` and `Proof methods` are required. An indented
  line continues the field above it.
- `Out of scope` and `Known false positives` come from the role's rejected findings, and
  cut repeat noise.

`devloop council plan` shows which roles and reviewers a change summons. A `Files:`
line, in `plan` and in `devloop council report`, says how many paths were counted
and where the list came from: the branch's committed change since `--base`, or the
paths given with `--paths`. A moved file counts where it came from and where it went,
in `plan`, `report` and `report --post` alike, so moving code out of a tier-1 folder
does not lower a tier; so does a submodule's pointer, whatever `.gitmodules` says.
`--paths` takes files relative to the project root, and knows nothing about moves:
name each file, and for a file the change will move, its old path too. Listing a branch's change needs git 2.40 or later.

`plan` and `report` judge a change by the base's rules as the base is now:
`devloop.toml` and the role cards are read from the `--base` commit, not from the
working tree, so a branch that edits its own tier globs, its required tiers or its role
cards is still judged by the rules on the base. A `Rules:` line names the base and its
commit, and a further line says when the change's paths include `devloop.toml` or a
role card. The base is the local copy, so the rules are as fresh as the last `git fetch`.
For a project kept in a folder of its repository, the files are read from that folder
at the base, the `Rules:` line names them with it, and the branch's changed paths are
matched from that folder, as `--paths` are; a changed file outside the folder keeps its
path from the top of the repository; `report --post` does the same. `--rules worktree`
does not do that yet: it matches such a project's globs against paths from the top.

If the rules cannot be read at the base, the command exits 2 and says why; it never
falls back to the working tree. A base that is not fetched needs a fetch, or `--base`
where the default branch is not `main`. A base that was read but has no `devloop.toml`,
an invalid card, or a rules file or roles folder that is a link, is fixed on the base:
until then no branch can be planned by it, the branch that fixes it included.

`--rules worktree` reads the working tree's rules instead, to preview an edit to them,
to see who a project's first council will summon, or to plan in a folder with no git
history yet. Its `Rules:` line says it is a preview, `report` marks its verdict line
`Council review (a preview, not the verdict)`, and a preview cannot be posted:
`report --post --rules worktree` exits 2.
`report --post` ignores `--base`: it judges by the default branch's rules (below).

## The role library

`devloop council library` lists the roles devloop ships; it reads no project, so it takes
no `--root` ([decision 0029](decisions/0029-council-library-takes-no-root.md)).
`devloop council add <role>` copies one into the project to specialise.

- **Always present:** architect, test-quality, security, operability, claims-docs (every
  claim in docs and reports is true and reproducible) and editor (the council's own report
  is plain and proven).
- **Domain packs:** ml-statistics, data-engineering, crm-revops, gtm-strategy, payments,
  financial-modeling, regulated-data, frontend-ux, mobile, infrastructure, llm-apps,
  public-api.

Together they fit the default reviewer budget: five reviewers for tier 1 (core,
security, operations, claims, domain) and two for tier 2 (core, security).

## Reporting the result

The `council-review` skill writes its report to `review-pr<N>.md` in the notes folder,
starting with frontmatter that records what was judged: the pull request, the full
`head` commit reviewed, the `tier`, the `reviewers` that ran, the `verdict` (`"safe"` or
`"not safe"`) and the `findings` per severity. It may also name `base`, the merge base
the council read the change against, which `devloop council plan` prints as its
`Merge base:` line. `devloop council report --report <file>`
judges it for the checkout's head:

| The report | Council review |
|---|---|
| The change's tier is not in `council.require_status` | success: not required |
| Missing, for another commit, for another merge base than the `base` it names, at a lower tier, or missing a summoned reviewer | pending |
| `not safe`, or any P0 or P1 | failure |
| Safe, no P0 or P1, every reviewer, this head, this tier or riskier | success |

Pending is never a pass: a report on an older commit judged that commit, so a new push
needs a delta check and a new report. A report that names its `base` is held to it in
the same way: when a retarget, or merging the base branch in, changes the merge base,
the files between the head and the new one are not the ones the council read. Plan with
the pull request's own base branch (`--base origin/<branch>`), or the merge base
recorded is not the one GitHub compares. `base` is optional, and nothing requires it
yet: a report that names none is not held to one, so it can still be posted as safe
after a retarget. Its verdict says "base not named", on the status too, and the post
says so in its log. With `--paths` there is no comparison, so no merge base is printed
or checked. A report that cannot be read is an error (exit 2), and so
is one whose proof was required and is refused (below).

### Proof blocks

The council's rule is that every P0 and P1 finding comes with a command that was run.
A report can carry that proof in a form `devloop council report` reads: one fenced
block per finding, beside the prose that explains it.

````markdown
1. **P1 (security): a 404 that is not "branch gone" reads as "no such branch".** (F1)

   ```proof P1 open F1
   $ gh api repos/o/r/branches/nope-missing
   {"message": "Branch not found", "status": "404"}
   ```
````

- The first line is three or more backticks, `proof`, the severity, `open` or `fixed`,
  and an id that is the finding's alone in this report (an ASCII letter or digit first,
  then ASCII letters, digits, dots, hyphens or underscores, 32 characters at most),
  with spaces between them and no tab. It is on a line
  of its own: spaces may come before it, a list marker, a bullet or `>` may not.
- Inside, first the command on a line that starts with `$ `, then what it printed, at
  least one line. For a command that prints nothing, add `; echo exit=$?`. More `$ `
  lines are more commands.
- `open` is a finding that stands on the head the report judges: the frontmatter's
  `findings` counts it. `fixed` is a finding an earlier round found and a later commit
  fixed: the block holds the command and output that showed it when it was found, and
  the counts leave it out. A finding left for the owner still stands: it is `open`.
- The block may be indented with spaces, as in a list. If the output holds three
  backticks, open and close the block with more. A block ends at the first line of
  backticks alone that is at least as long as its opening.

`devloop council report --require-proof --report <file>` holds the report to this, and
so does `--post` with the flag, before anything is read from GitHub:

| The body and the counts | Result |
|---|---|
| Open P0 and P1 blocks equal the P0 and P1 counts; open P2 and P3 blocks are no more than theirs | judged as above |
| A P0 or P1 is counted and has no open block of its severity | refused |
| A block says a finding is open that the counts leave out | refused |
| A line that holds a proof fence (three backticks or tildes, then `proof`, spaces between allowed, in any case) and is not in the form: after a list marker, a bullet or `>`, other words, `Proof`, `~~~`, a tab, no command, no output, never closed, an id used twice | refused |
| A line break other than a line feed or CR LF (a form feed, a vertical tab, a lone carriage return, NEL, a Unicode separator), or a count named twice in `findings` | refused |

A refused report is not judged: exit 2, the problems listed (a block's with its line
number, a count's with the ids found; an odd line break or a count named twice alone,
before the body is read), no verdict line. With `--post` nothing is posted, so an
earlier "safe" for the same head still stands: post a report that is accepted. The
post step reads and checks the report again itself, and posts what it read.

A proof fence counts wherever it is, in another fenced block or a sentence too, so an
example of the form in a report is read as a block and refused unless it is one, and a
block's output cannot quote a proof fence. The fence is looked for in ASCII: a look-alike (a Cyrillic "о" in `proof`, a
fullwidth grave, a zero-width space) is not caught. A rendered page does not show a
block's first line, so any fenced block can look like a proof block there, and a block
inside an HTML comment is counted and not shown at all.

A `Proof:` line before the verdict counts the blocks and names each by its id; `--post`
prints none. Nothing from inside a block is printed or posted.

What the check shows: each P0 and P1 the report counts has a block in this form, and no
block marks open a finding the counts leave out. It does not run the command, and cannot
tell whether the output is real, shows the finding, or whether a `fixed` finding is
fixed, or find a finding the prose holds with no block. A report that counts P0 0 and
P1 0 needs no block; one that counts a P0 or P1 is never judged safe. Its author can make it
pass by changing a count, a severity or a state; a reader of the report can see that.

Without `--require-proof` the body is not read, and the verdict and exit code are what
earlier releases gave; one new line, `Proof: not checked…`, comes before the verdict
line, so read the verdict from the last line. With the flag, a report that counts no P0
or P1, holds no proof fence, has no odd line break and names no count twice gives the
same verdict; one that
quotes a proof fence or has a form feed is refused. There is no `devloop.toml` setting
for it yet.

## The Council review status

`devloop council report --post --pr <N> --report <file>` posts the verdict above as the
`Council review` commit status on the pull request's head, read from GitHub with
`GITHUB_TOKEN` (or `gh auth token`). Without `--report`, it posts what CI knows: pending
while the head's tier needs a council, success where none is required.

Every pending, pass and verdict devloop posts ends with what was judged, for example
`safe: P0 0, P1 0, P2 1, P3 0 [#12 base 3f2a…(40 characters) tier 1]`: the pull request's
number, the merge base of its head with its base branch, and the tier. The commit the
status sits on is the head. The text before it is cut to fit GitHub's 140 characters
(a long list of reviewers; the run's log has it whole); the binding never is. The
"could not check" failure below has no such ending.

Where a council is needed, CI leaves in place only a council's verdict for exactly this
change: a success that starts "safe:" or a failure that starts "not safe:", whose binding
names this pull request, the merge base as it is now and the tier as it is now. Any
other success or failure on the head is judged again, so the status goes back to
pending, with a notice on the run: a status with no binding (posted by devloop 0.13 or
earlier, or by hand), one posted for another pull request on the same commit, and one
judged before the pull request's base or the tier of its files changed. Post the report
again, after a delta check if the files changed. CI posts nothing when the head already
says what it would post. When GitHub loses the reply to CI's post, CI does not send it
again blind: it waits, reads the head's status, and sends it again only when the head
shows neither that status nor a verdict it would keep; if that read fails, the run fails
and sends only "could not check", from the reserve, never the status again ([decision 0012](decisions/0012-github-budget.md)). A verdict
posted while CI is running can still be set back to pending; post it again.

The pull request is read once, and its files are GitHub's comparison of the two commits
that read names (the base and the head), so a push during a run cannot put one head's
files under another head's status. A renamed file counts at both its old and new path.

GitHub compares at most 300 files. A pull request that changes 300 or more, or whose
comparison lists another number of files or commits than the pull request reports,
cannot be listed whole, so it is not judged by its files: it is judged as the strictest
tier that needs a council, with every reviewer named by a role card of any tier that
needs one. Its pending status says "GitHub did not list every file", and the run's log
names the tier and the reviewers. Split a large pull request to have it judged by its
files; for a small one, re-run the job.

The rules that judge a post are the default branch's: `devloop.toml` and the role cards
are read, as git objects, at the commit GitHub names as that branch's tip, wherever the
command runs and whatever is checked out or edited there (one request, for the commit
GitHub resolves `HEAD` to). The `Rules:` line names the commit. A clone that does not
hold it judges nothing and exits 2: with `--report` nothing is posted; without one the
head gets the "could not check" failure below, unless a council's verdict stands. Run `git fetch`
and run it again. Rules that cannot be read at the tip are fixed on the default branch.
In CI only, and only for CI's own status, a checkout that lacks the tip is used when
GitHub says it is behind the tip and no rule file changed between them. So a default
branch that moves during a run costs a re-run only when its rules changed, or when
GitHub cannot show that they did not (a comparison of 300 files or more, a rewritten
branch, a failed read). Post with the devloop release the project pins: an older one
still judges by the checkout's files. Run from a nested project's folder, a post judges
the whole pull request by that project's rules at the tip: post from the project that
owns the change.

A change that cannot be read is not judged, and not judged is never a pass: a GitHub
read that fails, a pull request that changes no file, a record with no file name
or with an earlier name that is not text, a comparison that names no merge base, a
head with more than 1,000 differently named statuses and no `Council review` among the
first 1,000, or whose list of them is not whole or has no count, or rules that cannot
be read as above.
The job fails, and CI writes a failure on the head, "Council review could not check this
head; see the run", unless it can read that a council's verdict for this pull request
stands there, which it leaves. The verdict must also name the merge base and the tier
when the run had read them; when it had not, the number decides. That
failure is not a verdict, so the next run judges again: re-run the job after a passing
fault. A pull request that really changes no file stays that way until it changes. A maintainer's post (`--report`) that cannot read the
change writes nothing. If the head itself cannot be read there is no commit to write
on, and the job fails.

Exit 0 is success, 1 pending or failure, 2 not judged: missing settings, an unreadable
report, a report refused for its proof, or a change or rules that could not be read. A fork's pull request whose status is not
due (see [the security model](security.md)) is exit 0 with nothing written.

Call the shared `council.yml` on every push to a pull request, so a new head never keeps
an old verdict, and on `edited`, so a pull request whose base changed is judged against
the new one. Then make `Council review` a required check:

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

A draft gets no `Council review` until it is marked ready (a draft cannot merge), and
`ready_for_review` then judges its head. `devloop doctor` warns about a caller that skips
drafts without that event: a pull request made ready would never get the status. It reads
the job that calls `council.yml` and the jobs it needs, not the file's other jobs.

`council.yml` ends every run with a status on the head or a failed job, never a passed
job with nothing said: it passes only when devloop reports that a status was posted or
kept, or that none is due (a fork's pull request on a commit a branch here heads). If
devloop itself broke, the workflow's last step writes "Council review could not run;
re-run the job" on the head, over whatever stands there: if that was the council's
verdict, post the report again. One run per pull request at a time, and a run that has
started is never cancelled. The workflow and the `devloop` input must be the same
release.

The status is an attestation: anyone who can write statuses can post one, with any
text, and CI cannot know who posted it. On each run that reads the change, the binding
stops a verdict from standing for a change it did not judge; it does not prove a council
wrote it. Require the status
alongside branch protection that limits who can push.

## What the status proves

A `Council review` success on a commit says one of two things, and its description says
which: the change's tier needs no council, or a report was posted that says a council
found this pull request, head and merge base safe. It is a record that someone with
write access posted, not proof of the review: read the report. It is a verdict for one
pull request, one head and one merge base (decision 0010), and each run that reads the
change checks all three against GitHub.

## In dev-loop itself

dev-loop calls `council.yml` on its own pull requests, on each push and each change of
base
([`council-trusted.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/council-trusted.yml)).
It starts no job on a draft (a draft cannot merge, and `ready_for_review` judges the head
then) or on an edit that keeps the base, such as a new title.
A pending `Council review` means a council review is owed on this head and none is
recorded. It blocks the merge: `main` requires the status (decision 0010). `Merge
gate` does not count it. The job named
"Council review run" passing means the status was written, not that a council reviewed
anything. Only a success whose description starts "safe:" is a council's verdict;
"council review not required" says only that the change's tier needs none.

Not fixed: when GitHub itself moves a pull request to another base (its base branch
was deleted after a merge), it has sent `edited` each time we looked (three pull
requests here), but its documentation does not say so: if no run starts, re-run the
job. A caller without `edited` starts no run on a change of base, and
`devloop doctor` warns about it. A
verdict that says it judged this change is kept whoever posted it; after a run that
could not read the change, a verdict for this pull request is left whatever base and
tier it names; a role card changed at the same tier does not drop a verdict; two pull requests on one commit share the
status, and each one's run replaces the other's verdict with its own status; a run that times out or is cancelled writes nothing;
and where the tier needs no council the status is a pass whatever a posted report
says, a "not safe" one included. No status is written for a pull request that was open
before the workflow existed, until its next push; for one whose base branch does not
have the workflow; or for a fork's pull request on a commit that a branch here heads.

## Drift warnings

`devloop doctor` and `devloop council check` print warnings, which never fail a check,
when the council may no longer fit the project:

- **A signal no role covers:** a dependency (in `pyproject.toml`, `requirements*.txt` or
  `package.json`, at the root or one folder down) or a file that calls for a library
  pack the council has no card for, such as `stripe` for payments or `*.tf` for
  infrastructure. Add the pack (`devloop council add <pack>`) or, if the owner decided
  against it, list it in `council.declined`. A pack's card keeps the pack's name
  (`payments.md`) when it is specialised, so the signal counts as covered.
- **A decision no role enforces:** a file in `docs/decisions/` that no card names under
  "Decisions enforced". Name it in a card if a review should check it.

- **A caller of `council.yml` without `edited`:** a workflow in `.github/workflows/` calls
  the shared workflow and does not name the `edited` event, so no run starts when a
  pull request's base changes. Add it to the `pull_request_target` types. Only where a
  tier needs the council (`council.require_status`). The check reads the text of the
  workflows at the project's root, with no YAML reader: it can miss a caller written
  in an unusual way, and it does not look above a project kept in a folder of its
  repository.
- **A merge gate told to wait for `Council review`:** `gate.statuses` names it, or takes it
  from `labels.wait_for`, while a tier in `council.require_status` needs the council. A
  maintainer posts the verdict and the gate counts only the workflow account's statuses,
  so that gate never passes such a pull request. Set `gate.statuses` without it and
  require `Council review` as its own check.

- **A caller of `base.yml` that leaves out an event:** the [Base check](base-check.md)
  is told by each event what a check ran against. List all seven types. Only a job that
  passes the `devloop` input counts, so a project's own `base.yml` is not judged; the
  check reads the workflow's text, as it does for `council.yml`.

A project without role cards gets only the last three of these.

## Building with the council

The roles also work before the code exists. For a tier-1 or tier-2 change, the
`council-build` skill writes a short brief, runs `devloop council plan --paths <the
paths the change will touch>` to see who it summons, and asks each reviewer for a design
in its own area: what must hold, what the reader sees, the decisions that bind it and
the tests that would prove it. The author folds those into one design, takes any choice
that is the owner's to the owner, and only then builds.

A design round is not a verdict. `council-review` still judges the finished change, with
reviewers that did not see the design discussion.

## Designing and proving a council

Run the `council-design` skill. It scans the project for signals, interviews the owner,
picks and specialises cards, groups them within `council.max_reviewers`, and records the
council as a decision record (`docs/decisions/NNNN-council.md`).

A new council is trusted only once it catches known defects: run it on past pull requests
before their fixes and measure recall (known defects found) and precision (findings that
are real). The owner sets the bar, for example 70% of replayed P0 and P1 defects.

## Keeping it current

`devloop doctor` fails when a card is invalid, a `summoned_by` glob matches no file, a
named decision file does not exist, or a tier has more reviewers than its budget.

Review the council each quarter. Add a role where accepted findings cluster in an area no
role covers; merge or retire a role with almost no unique accepted findings; and re-run
the proof after any change, in a PR that updates the council's decision record.
