---
name: council-review
description: Review a pull request or branch as the project's council (the role cards in the council folder, grouped by reviewer), with every serious finding proven by a command that was run. Use before merging a tier-1 or tier-2 change, or for a check of only the commits added since an earlier review; not for writing the fix or designing the council (council-design).
---

# Council review

The council is how a project decides a change is safe to merge. Its value is evidence: a
finding the author can rerun, not an opinion. The roles come from the project's role
cards (`council.roles_dir` in `devloop.toml`, default `devloop/council/`), not from this
skill.

## Plan the review

1. Run `devloop council plan --base <base>`, where `<base>` is the pull request's base
   branch as fetched (`origin/<its base branch>`; the default is `origin/main`, and for
   a stacked pull request it is the parent branch). It prints the
   change's tier and each reviewer with the roles it runs. No roles means no council round.
   Run `git fetch` first: the tiers and role cards are the base's as your clone has it,
   and the `Rules:` line names the commit. A change that edits them is judged by the
   base's. If the command says the base is not a commit here, fetch it, and check the
   name is the pull request's base branch. If it says the base's rules are missing or invalid,
   stop and tell the owner: they are fixed on the base first. `--rules worktree` is a
   preview, never the plan a review follows.
   Then, before reviewing, start the report file (see Report) with `head` and `base`
   filled in: `base` is the commit on the plan's `Merge base:` line. Written now, it
   stays on disk for a later session; a report without it cannot be posted. Fill in `pr`
   now if the pull request exists, otherwise once it is opened.
2. Read each summoned role's card: its mandate, checks, severity anchors, proof methods,
   the decisions it enforces, what is out of scope and its known false positives. Read
   it at the commit the `Rules:` line names (`git show <commit>:<card path>`), not in
   the working tree, which may be older than the base or edited.
3. Read the decision files the cards name. A change that contradicts a decision is a
   finding, unless the PR records a new decision.
4. **Full review or delta.** A full review reads the whole change. A delta check reads only
   the commits since the review that judged it safe: name the commit it starts from, and re-run the
   earlier proofs so a fix has not broken what held.

## Run it

- One reviewer per pass: each reviewer reviews the change against all of its roles at
  once. Run the reviewers in parallel where your agent can start independent workers, one
  after another where it cannot; give each the diff, its cards and the evidence rules.
- **Prove every P0 and P1** with a command or script you ran, and record its output.
  Anything not run is labelled a hypothesis.
- **Stateful code:** probe the end state after sequences of operations and faults, under
  every id a record is known by. **Figures:** reproduce the number from its inputs.
- Keep probes out of the repository: in the notes folder (`REVIEW_NOTES_DIR`) or a
  scratch folder, and name them in the report.
- Drop a finding a card lists as a known false positive, unless this case differs; say why.

## Severity

- **P0:** wrong numbers or decisions in production without any error, or data loss.
- **P1:** a likely production failure, a compliance blocker, or a significant flaw in a
  reported figure.
- **P2:** robustness or maintainability. **P3:** polish.

A real problem outside the PR's concern is reported as out of scope, with the reason.

## Report

Start the report file with this frontmatter, which `devloop council report` judges for
the `Council review` status, then the verdict, **SAFE** or **not safe**, and the count per
severity:

```markdown
---
pr: 12
head: "<the full commit you reviewed: git rev-parse HEAD>"
tier: 1
reviewers: ["core", "security"]
verdict: "safe"
findings: {"P0": 0, "P1": 0, "P2": 2, "P3": 1}
base: "<the full commit on the Merge base line of devloop council plan>"
---
```

`verdict` is `"safe"` or `"not safe"`, and it is the verdict that counts: keep the prose
in step with it. `findings` gives a count for every severity, zero included; `reviewers`
lists every reviewer that ran. `base` is required: the merge base you read the change
against, the commit on the `Merge base:` line when you planned the review. A report
without it cannot be posted, and `devloop council report` answers pending. Take it only
from the plan you reviewed by, or from notes written then; never from a plan run after
the review, which may print another base. A report passes only for that exact head, so
after a new push run a delta check and write a new report. It passes only for that merge
base too.

If the status answers "the report judged against base…", the change's merge base is not
the one in the report:

- Why: the pull request was retargeted, or its base branch moved and was merged in,
  after your review; or you planned against another branch than the pull request's
  base, or before a fetch; or you ran `report` without the `--base` you planned with.
- Run `git fetch`, then `devloop council plan --base origin/<the pull request's base branch>`.
- Read every file in its `Files:` list that your review did not read (compare
  `git diff --name-only <old base>...HEAD` with `<new base>...HEAD`); run a full review
  if you cannot tell. The head may be the same commit while the files are not.
- Write a new report with the current `head` and the new `base`. Never edit or remove
  `base` to make a report pass.
- If `--post` still answers the same after that, the head may have more than one merge
  base with its base branch: merge the base branch in, then review again.

If a verdict you posted is pending again with "no council report" and the run shows
the notice "was not a council's verdict for this change", the status did not say it
judged this pull request, merge base and tier: an older devloop posted it, or the base
or the tier changed. When your report names `base` and `devloop council plan` still
prints that merge base and the tier you reviewed, post the same report again with the
current devloop. Otherwise, and whenever the report names no `base` and your notes do
not show which one you read, treat the base as changed and follow the list above. A
run notice that says the verdict "was posted from a report that named no `base`" means
the same: an older devloop posted it, and it no longer counts.

Run `devloop council report --base <the base you planned with> --report <file>` to see
the verdict, and add `--post --pr <N>` to post it as the `Council review` status. `--post` judges by the
default branch's rules at its tip on GitHub, from any checkout: if it says the tip is
not in this clone, run `git fetch` and post again. If it answers "reviewed as tier…"
or "not reviewed by…", the rules moved: run `devloop council plan` again after the
fetch, run the reviewers it adds and write a new report; never edit the frontmatter to
match. If the run's log says GitHub did not list every file, the rules did not move:
it names the reviewers to run, and `devloop council plan` will not add them; run
those, or split the pull request.

Where the project binds `Council review` to GitHub Actions (dev-loop does, decision 0035),
a status posted with your own token does not count: never `--post` there. Post the
report as a comment on the pull request and dispatch the project's verdict workflow on
the default branch (dev-loop's is `council-verdict.yml`; see "Posting the verdict from
CI" in the project's council docs):

```bash
id="$(gh api repos/OWNER/NAME/issues/<N>/comments -F body=@<file> --jq .id)"
sha="$(gh api "repos/OWNER/NAME/issues/comments/$id" --jq .body | tr -d '\r' | sha256sum | cut -d ' ' -f 1)"
head="$(gh pr view <N> --json headRefOid --jq .headRefOid)"
gh workflow run council-verdict.yml --ref main -f pr=<N> -f head="$head" -f comment="$id" -f sha256="$sha"
```

Watch the run (`gh run list --workflow council-verdict.yml`, `gh run watch`) and read
the status on the head: a failed run posted nothing and says why; a cancelled one was
replaced while it waited, so dispatch again. Then each
finding: location (`file:line`), proof (command and output), impact, expected fix; in
severity order. Then what was checked and held, so the next delta check knows what to
re-run. Write the full notes to `review-pr<number>.md` in the notes folder, where
`devloop lessons --notes <folder>` counts them. Label the author's replies to council
findings `accepted:` or `rejected:` like any review thread.

## When not to use

- Writing the fix: the council does not edit the code under review.
- A tier-3 change (docs, tests only): no council round.
- Designing a change before it is written: use `council-build`.
- Designing or changing the council itself: use `council-design`.
