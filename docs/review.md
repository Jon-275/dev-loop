# Model reviews

`devloop review --provider NAME` reviews a pull request with a model and posts each
blocking finding as an inline thread. With conversation resolution required on the
default branch, a pull request merges only when every thread is resolved, so each
finding is fixed or answered.

## Reviewers

Built in: `gemini`, and `anthropic` (`claude-opus-5-5` through the official SDK; install
`dev-loop[anthropic]`). The name `reflection` is reserved
([decision 0021](decisions/0021-reflection-kept-not-presented.md)). Any other
OpenAI-compatible API is a table of its own:

```toml
[review.reviewers.mine]
kind = "openai"
model = "my-model"
base_url = "https://llm.example.com/v1"
key = "MINE_API_KEY"
dimensions = { D1 = "Revenue alignment" }   # optional tags each finding must carry
summary = "summary: two or three sentences on what changed; do not say it is safe to merge."
```

A reviewer's status is its name capitalised plus "review": `Gemini review`,
`Mine review`. Its lens, the opening of its prompt, is `<review.lenses_dir>/<name>.md`
when that file exists, and a general code-review lens otherwise.

For `anthropic`, install devloop with its extra in the caller, for example
`devloop: "dev-loop[anthropic] @ git+https://github.com/Jon-275/dev-loop@<tag>"`. The
extra's packages are not pinned ([what is not pinned](security.md#what-is-not-pinned)).
Set `model` in `[review.reviewers.anthropic]` to use another Claude model.

## What blocks a merge

- Findings at `review.blocking_severities` (P1 and P2 by default) get threads. Others are
  listed in the summary only.
- `[tiers]` gives a pull request the tier of its riskiest file, and `review.providers`
  says which reviewers each tier gets. With no `review.providers`, every reviewer reviews
  every tier.
- `review.files` names the file types a reviewer reads, and replaces the defaults. A pull
  request that changes none of them passes without a request.

Nothing is hidden: the summary names every finding that got no thread and why, every
concern that is not a finding, and every file that was not reviewed.

After a completed review, only the pull request's changes since then are reviewed, and a
push that only merges the base branch is not reviewed again.

## In CI

Call [`review.yml`][review] from a workflow on `pull_request_target`, one job per
reviewer (the full caller is under [outside pull requests](#outside-pull-requests)).
`devloop`, `devloop.toml`, the lenses and `review.feedback` come from the default branch. The
pull request is read only through git, so its code never runs while the key is present.
Because the job holds a secret, its `devloop` input must be a release pin
(`dev-loop==X.Y.Z --hash=sha256:<64 hex digits>`), a URL requirement (`git+https://...`)
or `.`.

These are the texts of the `<Name> review` status:

| State | Text | What to do |
|---|---|---|
| pending | `Reviewing this commit` | wait |
| pending | `Waiting for a maintainer to add the ai-review-approved label` | a maintainer reads the change and adds the label ([outside pull requests](#outside-pull-requests)) |
| success | `Reviewed; resolve any finding threads before merge` | fix or answer each thread |
| success | `Reviewed changes since <commit> (incremental); resolve any threads` | the same |
| success | `No reviewed changes since <commit>; nothing new to review` | nothing |
| success | `No new changes since <commit>; merge of the base branch only` | nothing |
| success | `Not routed: tier <n> pull requests get no <name> review` | nothing |
| success | `Not reviewed: no reviewed file types changed` | nothing |
| failure | `Incomplete: <n> of <m> changed files not reviewed; see the comment` | the posted review names the files; re-run, or split the pull request |
| failure | `Not reviewed: cap of <n> reviews reached (<n> done); a maintainer can add the review-again label` | see [a cap on reviews](#a-cap-on-reviews) |
| failure | `Not sent: <n> likely secret(s) in <m> file(s); see the run` | see [secrets are not sent](#secrets-are-not-sent) |
| failure | `Not sent: <n> characters, over the outside limit of <limit>` | review it by hand, ask for a smaller pull request, or raise `review.outside_max_chars` |
| failure | `Not posted: GitHub did not take the review; see the run` | the run's summary page holds the review; re-run |
| failure | `Not confirmed: the review may have been posted; see the run` | check the pull request; a re-run may post it twice |
| failure | `The review could not run; open the run for the reason` | read the run's error, such as a missing API key; fix it and re-run ([could not check](status-checks.md#3-could-not-check-is-a-failure)) |

`devloop review` exits 0 when it passed (the texts marked success), 1 when the check
fails, and 2 when it cannot start, such as for an unknown reviewer or a bad
`devloop.toml`.

A review that could not be posted is not lost: the run's summary page holds the summary
and each inline comment as text, never the model's raw reply. On a public repository the
run page is public, as the review would have been
([decision 0008](decisions/0008-unposted-review-on-the-run-page.md)).

`devloop review` never sends a review twice blind. Each post carries a hidden marker.
After a lost reply it lists the pull request's reviews and posts again only if none has
that marker. A review of more than 50 inline comments goes in several posts, the summary
last, so a summary on the pull request means every finding of that review is there. The
token is sent only to `https://api.github.com/`, and no redirect is followed. Retries
follow [decision 0012](decisions/0012-github-budget.md).

### Outside pull requests

A review spends the project's key and sends the pull request's text to the reviewer, only
to the reviewer's `base_url` (a redirect fails the request). By default both are kept for
people the project trusts (`gate: members`):

```yaml
on:
  pull_request_target:
    types: [opened, synchronize, reopened, ready_for_review, labeled]

jobs:
  unapprove:
    uses: Jon-275/dev-loop/.github/workflows/unapprove.yml@<tag>
    permissions: { contents: read, pull-requests: write }

  gemini:
    uses: Jon-275/dev-loop/.github/workflows/review.yml@<tag>
    permissions: { contents: read, pull-requests: write, statuses: write }
    with:
      provider: gemini
      devloop: "git+https://github.com/Jon-275/dev-loop@<tag>"
    secrets: { api_key: "${{ secrets.GEMINI_API_KEY }}" }
```

| Author | What happens |
|---|---|
| The owner, a member or a collaborator | Reviewed on every push |
| A login in `trusted_bots` (default `dependabot[bot]`) | The same |
| Anyone else | Pending until a maintainer adds the `ai-review-approved` label, which reviews that head once |

- **Approval covers one head.** `unapprove.yml` removes the label on every push, and the
  new head waits again. Look at the new commits before adding it again.
- **Trigger on `labeled`.** Without it the label starts nothing. Any other label changes
  nothing.
- **Who counts as a member** is GitHub's `author_association`. A member whose
  organisation membership is private waits like anyone else.
- **Cost.** An approved outside pull request sends at most `review.outside_max_chars`
  characters (150,000 by default).
- `approval_label` and `trusted_bots` are inputs of `review.yml`; pass the same
  `approval_label` to `unapprove.yml`.
- `gate: everyone` reviews every pull request at once, for a private project whose
  authors are all trusted. Any other `gate` value fails the run.

The decision is made in a job that holds no key and reads only what GitHub sets on the
event.

### A cap on reviews

Every push re-runs every reviewer. `review.max_rounds` caps how many reviews one reviewer
gives one pull request. The default, `0`, is no cap.

```toml
[review]
max_rounds = 5
```

- **A round** is one review the workflow account posted with that reviewer's summary. A
  run that posted none does not count.
- **At the cap** the next run sends nothing and the status fails. It is never a pass: the
  head was not reviewed.
- **One more review:** a maintainer adds the `review-again` label (rename it with the
  `again_label` input). For another, remove the label and add it again. On an outside
  pull request, add it, then add the approval label.
- **The author cannot reset the count.** It is per pull request, not per head, and counts
  only the workflow account's reviews.

### Secrets are not sent

Before the first request, devloop checks what it is about to send for likely secrets: a
provider's key format (AWS, GitHub, Google, Slack, Anthropic, OpenAI, Stripe) or a
private-key header. If it finds one, nothing is sent, the status fails, and the run names
the file, the line and the kind of key, never the text.

Remove the key, and rotate it if it is real: it is already in the pull request's history.
A file whose test values only look like keys goes in `review.secret_allow`;
`review.secret_scan = false` turns the check off. A secret with no recognisable shape is
not caught, so keep secret scanning on the repository too.

## Locally

```bash
GEMINI_API_KEY=... devloop review --provider gemini --local --base origin/main
```

It prints the summary and each finding and posts nothing.

A local review that ran to a result records that in the clone's git folder
(`.git/devloop/local-reviews/<commit>/<reviewer>`, never committed): the reviewer, the
base, the time and the number of findings. The pre-push guard (`devloop pr-open`) reads
these records for a branch with no pull request yet, and warns when none of the branch's
own commits has one. It never refuses the push. The record is a note, not proof.

## Token usage

A review that sent a request says near the end of its summary how many requests it made
and how many tokens they used. A hidden marker under it is for `devloop metrics`:

```text
<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=77 -->
```

`unreported` counts requests whose usage the provider did not report, `failed` counts
attempts that failed, and `run` is the Actions run id.

## Replaying a source project's reviews

`scripts/replay.py` runs one pull request of a source project through that project's
reviewers and devloop's, with nothing posted, and compares prompts and findings. `--fake`
compares prompts only. In CI, run the "Replay a source project's pull request" workflow by
hand, with its `repository` input and the `REPLAY_READ_TOKEN` secret.

## Labels and feedback

Reply to every finding thread in one line that starts with a label word
(`labels.prefixes`: by default `accepted:` when the finding was right and `rejected:` when
it was wrong), then resolve it. Only a reply from an owner, member or collaborator counts.

Call [`labels.yml`][labels] after the review jobs and on review replies. `devloop labels`
posts the `Review labels` status:

| State | Text | What to do |
|---|---|---|
| pending | `Checking the review threads for labels` | wait |
| pending | `Waiting for <review>` or `<review> did not finish` | wait for the reviews in `labels.wait_for` and `labels.wait_for_checks` |
| success | `No review findings on this pull request` | nothing |
| success | `All <n> finding thread(s) have a accepted: or rejected: reply` | nothing |
| failure | `<n> of <m> finding thread(s) need a accepted: or rejected: reply` | reply to each thread the run's log names, resolved or not |
| failure | `Could not read the review threads; re-run the check` | re-run the job |
| failure | `Too many review threads or comments to read; see the run for the limit` | see the run |
| failure | `The labels check could not run; re-run it` | posted by the workflow when the run broke: re-run the job |

`devloop labels` exits 0 when it completed the check, 1 when GitHub could not be read, and
2 when it cannot start. So the `Review labels run` job is green even when threads need
replies, and red after a failed read, even though that read posted its failure status.

`devloop feedback` collects the labelled threads of recently merged pull requests into
`review.feedback`. Recent decisions become prompt examples, and a finding rejected three
times is suppressed (listed in the summary, never a thread; never a P1). A feedback store
or patterns file that exists but cannot be used is named under **Feedback not applied**
in the summary, and the review runs without it
([decision 0026](decisions/0026-unread-feedback-runs-and-names-it.md)).

## Metrics

`devloop metrics --days 7` measures the review loop over the pull requests merged in the
window: time to merge, size against `pr.max_lines`, finding threads by reviewer and
severity, labels and precision, model tokens, and every figure per authoring tool. A
pull request's tool comes from its commits' `Agent: <tool>/<model>` trailers, which the
`commit-msg` hook adds when `agents.commit_attribution` is `true` and `DEVLOOP_AGENT` is
set. Install the hook with `devloop agent --install`. Call [`metrics.yml`][metrics] from a
weekly workflow.

[review]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/review.yml
[labels]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/labels.yml
[metrics]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/metrics.yml
