# Model reviews

`devloop review --provider NAME` reviews a pull request with a model and posts each
blocking finding as an inline thread. With conversation resolution required on the
default branch, a pull request merges only when every thread is resolved, so each
finding is fixed or answered.

## Reviewers

Built in: `gemini` and `anthropic`
(`claude-opus-5-5`, through the official SDK: install `dev-loop[anthropic]`). The name
`reflection` is reserved too: kept for projects that already use it (decision 0021), so a
reviewer of your own needs another name. Any other
OpenAI-compatible API is a table of its own. Its status is the name capitalised, plus
"review" (`Mine review`):

```toml
[review.reviewers.mine]
kind = "openai"
model = "my-model"
base_url = "https://llm.example.com/v1"
key = "MINE_API_KEY"
dimensions = { D1 = "Revenue alignment" }   # optional tags each finding must carry
summary = "summary: two or three sentences on what changed; do not say it is safe to merge."
```

A reviewer's lens, the opening of its prompt, is `<review.lenses_dir>/<name>.md` when
that file exists, and a general code-review lens otherwise.

## What blocks a merge

- `review.blocking_severities` (default P1 and P2) get threads. Other findings are listed
  in the summary only.
- `[tiers]` gives a pull request the tier of its riskiest file, and `review.providers`
  says which reviewers each tier gets. A reviewer that a tier does not route to passes,
  and its status says so. With no `review.providers`, every reviewer reviews every tier.
- `review.files` names the file types a reviewer reads. A pull request that changes none
  of them passes without a request. Workbook projects can include `*.bas` and
  `*.fragment` alongside their other source patterns to cover checked-in macro source.
  The configured list replaces the defaults. Verify generated workbook files through
  the project's artifact checks.

Nothing is hidden: the summary names every finding that got no thread and why (an
earlier thread, another reviewer's thread, review feedback, below the blocking
severities), every concern that is not a finding, and every file that was not reviewed.
An incomplete review fails its status.

## Anthropic

The `anthropic` reviewer needs the SDK, so install devloop with its extra, for example
`devloop: "dev-loop[anthropic] @ git+https://github.com/Jon-275/dev-loop@<tag>"` in
`review.yml`'s caller. The extra's packages are not pinned: the newest SDK and what it
needs are installed in the job that holds the key
([what is not pinned](security.md#what-is-not-pinned)). Requests stream, ask for JSON in the review schema at the run's
effort, and use the API's server-side fallback (`fallbacks: "default"`): a request the
model declines is re-run on a fallback model in the same call. Set `model` in
`[review.reviewers.anthropic]` to use another Claude model.

## In CI

Call [`review.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/review.yml) from a workflow on
`pull_request_target`, one job per reviewer; its header shows the job. The workflow
installs devloop and reads `devloop.toml`, the lenses and `review.feedback` from the base
branch's checkout. It reads the pull request only through Git, so the pull request's own
code never runs while the key is present.

The shared workflows' own GitHub calls (reading the head, writing a status, removing the
approval label) are tried up to three times: again after 2 seconds, then 4, on HTTP 429,
a 5xx or a lost connection. Any other answer, such as 403, 404 or 422, is final at once.
A call that still fails after the third try fails its step as before.

`devloop review`'s own GitHub calls are separate, and follow these rules:

- The token is sent only to `https://api.github.com/`, and no redirect is followed.
  The gate, the labels check and the council status send through the same code, so
  this holds for them too. They retry by the same rule (a read up to three times; of
  their writes only the commit status, which is safe to send twice; CI's council
  status reads the head again before it repeats a post), within one limit
  per run ([decision 0012](decisions/0012-github-budget.md)). The gate, the labels
  check, the council status, the base check and the settings check each make at most
  4 retries and spend at most 120 seconds on GitHub's failures (the waits, and the
  time each failed attempt took; the last may run over). Once an attempt that fails would not fit, the run stops
  asking: each read left is an error, never an empty answer. A further retry and 75
  seconds are kept for the status that says the run could not check. `devloop
  feedback` and `devloop metrics` have the review's limit, below. Each retry is a line
  in the log, and so is a retry not made.
- A read (a listing, or a GraphQL query) that fails in passing is tried up to three
  times: again after 15 seconds, then 30, on HTTP 429, 500, 502, 503 or 504, or a lost
  connection. One run makes at most 6 such retries, and starts one only while its wait
  and a 30-second attempt still fit in 180 seconds; the model's time budget leaves
  that much free. A read is not sent at all once a 30-second attempt would not fit.
  Each retry is a line in the job log, and so is a retry not made
  because the run's retries are used up.
- Any other answer (a refusal such as 403, 404 or 422, a redirect, a URL outside the
  API) is final at once, and a read that still fails after its retries fails the
  check: a listing that could not be read is never taken for an empty one.
- The review itself is never sent again blind: GitHub may have made it before a reply
  was lost. Each post starts with a hidden marker of its own. After a 429, 500, 502,
  503 or 504, or a lost reply, `devloop review` waits (15 seconds, then 30, inside the
  same 180 seconds), lists the pull request's reviews, and sends the post again only if
  the workflow account has no review that starts with that marker on this commit. If
  the listing fails too, the check fails and nothing is sent again. The job log says
  whether the review was found or sent again.
- A review with more than 50 inline comments is several posts. The one with the summary is
  sent last, so a summary on the pull request means every finding of that review is
  there, and a review that stopped part-way has no summary and is not counted as a
  round.
- A post that is refused, that keeps failing, or that GitHub does not confirm with the
  review it made, fails the check, and a re-run asks the model again. When the failure
  leaves it unknown whether GitHub made the review (the retries ran out, or the listing
  failed), the error says so: if it was made, it counts as a round although the check
  failed.
- A review that could not be posted is not lost. The reviewer's status says "Not
  posted" (GitHub did not take it) or "Not confirmed" (GitHub may hold it), and the
  run's summary page holds what would have been posted: the summary and each inline
  comment, as built for the pull request, never the model's raw reply. They are shown
  as text, not rendered. What does not fit there is counted and named. On a public
  repository the run page is public, as the review would have been
  ([decision 0008](decisions/0008-unposted-review-on-the-run-page.md)). "Not
  confirmed" also covers an answer of success that is not the review GitHub made.
- This rests on two things about GitHub that devloop cannot check: that a review and
  its comments are made together or not at all, and that a review just made shows in
  the listing. If the listing were late, the post would be sent twice: the same
  findings in two threads, one round counted twice against `review.max_rounds`, and
  that run's tokens counted twice by `devloop metrics`, with nothing to flag it; never
  a finding missing.

After a completed review, only the pull request's own changes since then are reviewed,
and a push that only merges the base branch is not reviewed again.

### Outside pull requests

A review spends the project's key and sends the pull request's text to the reviewer.
It is sent only to the reviewer's `base_url`: a redirect is not followed, and fails the
request with its status (`HTTP 307 redirect not followed`). For Gemini and
OpenAI-compatible reviewers, an answer over 4 MiB fails the request
(`AnswerTooLarge`, not retried), never a partial or empty review, and only the first
64 KiB of an error's body is read. By default both are kept for
people the project trusts (`gate: members`). A pull request from anyone else waits until
a maintainer has looked at it and added a label.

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
| Anyone else | The status is pending, "Waiting for a maintainer to add the ai-review-approved label". Adding the label reviews the head it was added to, once |

Three things to know:

- **Approval covers one head.** A push after the label is a new head and waits again.
  `unapprove.yml` removes the label on every push, so a maintainer can add it again.
  Look at the new commits first.
- **Trigger on `labeled`.** Without it the label starts nothing. Adding any other label
  changes nothing: it is not reviewed again and no status is touched. If the calling
  workflow cancels older runs of the same pull request, leave such label events out of
  that group, or adding a label can cancel a review in progress.
- **Who counts as a member** is GitHub's `author_association` on the pull request. A
  member of an organisation whose membership is private is not reported as one, and
  waits like anyone else.

**What an approved outside pull request may cost** is bounded by
`review.outside_max_chars` (150,000 characters of diff and file contents by default).
Over it, nothing is sent and the status says so; review it by hand, ask for a smaller
pull request, or raise the limit.

The decision is made in a job that holds no key and reads only what GitHub sets on the
event. `approval_label` and `trusted_bots` rename the label and the trusted logins; pass
the same `approval_label` to `unapprove.yml`.

### A cap on reviews

Every push re-runs every reviewer. `review.max_rounds` caps how many reviews one reviewer
gives one pull request. The default is `0`: no cap, and nothing changes.

```toml
[review]
max_rounds = 5
```

- **What counts as a round.** One review the workflow account (`github-actions[bot]`)
  posted on the pull request with that reviewer's summary. A run that posted no review
  does not count: not routed, nothing new to review, or a run that failed.
- **At the cap** the next run sends nothing to the model. The reviewer's status is
  `failure` and reads "Not reviewed: cap of 5 reviews reached (5 done); a maintainer can
  add the review-again label". It is never a pass and never a silent skip: the head was
  not reviewed.
- **One more review.** A maintainer adds the `review-again` label. That `labeled` event
  reviews the head once, past the cap. For another, remove the label and add it again.
  Adding a label needs triage rights, so an author from outside cannot do it.
- **Outside pull requests** stay behind the approval gate. There the `review-again`
  label alone starts nothing. Add it, then add the approval label: the approved review
  passes the cap while `review-again` is on the pull request.
- **The count cannot be reset by the author.** It is per pull request, not per head, so
  a force push changes nothing. Only the workflow account's reviews count, so text an
  author writes neither adds a round nor removes one. An author cannot delete or edit
  the workflow account's reviews. A new pull request starts at zero; for an outside
  author it waits for approval like any other.

Rename the label with `review.yml`'s `again_label` input. The caller must trigger on
`labeled`, as it does for the approval label.

**To review everyone at once**, pass `gate: everyone`. That suits a private project
whose authors are all trusted. On a public project it lets any account spend the key.
Any other `gate` value, an empty one included, fails the run and reviews nothing.

### Secrets are not sent

Before the first request, the diff and the file contents a review is about to send are
checked for likely secrets: a provider's own key format (AWS, GitHub, Google, Slack,
Anthropic, OpenAI, Stripe) or a private-key header. If one is found nothing is sent to
any reviewer, the check fails, and the run names the file, the line and the kind of key,
never the text. Remove the key, and rotate it if it is real: it is already in the pull
request's history. A file whose test values only look like keys goes in
`review.secret_allow`; `secret_scan = false` turns the check off.

The patterns are exact formats, so a secret with no recognisable shape (a password, a
random token) is not caught. This is a last check, not a replacement for secret scanning
on the repository.

## Locally

```bash
GEMINI_API_KEY=... devloop review --provider gemini --local --base origin/main
```

It prints the summary and each finding and posts nothing.

When the review ran to a result and asked the model, it records that in the clone's git
folder (`.git/devloop/local-reviews/<commit>/<reviewer>`, shared by every worktree,
never committed): the reviewer, the base, the time and the number of finding threads,
never the key, the diff or a finding's text. A review that failed, was refused, was
partial or sent nothing to the model (not routed, or no reviewed file changed) records
nothing, and says so.

The pre-push guard (`devloop pr-open`) reads the records for a branch that has no pull
request yet. It looks only at the branch's own commits, those no other remote branch
holds (up to 50), so a review of a branch already merged never counts for a new one.
With no record for any of them, it warns; with a record for an earlier one, it notes how
many commits ago. A branch with no commits of its own (all already on another remote
branch) gets nothing. It never refuses the push,
calls no model and reads no key. The record is a note that a review ran, not proof:
anyone can write the file.

## Token usage

A review that sent a request to the model, or tried to, says near the end of its
summary how many requests it made and how many input and output tokens they used. A
review that sent none says nothing.

Under that sentence is a hidden marker for scripts, which `devloop metrics` reads:

```text
<!-- model-usage: requests=2 input=10 output=5 unreported=1 failed=4 run=77 -->
```

- `unreported` is the number of requests whose usage the provider did not report, and
  `failed` the number of attempts that failed. The marker always has both; the sentence
  mentions each only when it is not zero.
- `run` is the GitHub Actions run id. It is left out when the review did not run in
  Actions.
- The marker is not the last line of the summary: the review's summary marker comes
  after it.

## Replaying a source project's reviews

`scripts/replay.py` runs one pull request of a source project (one whose own reviewer
scripts devloop's review was ported from) through that project's reviewers and
devloop's, with nothing posted. The prompts must be identical byte for byte; the
findings are matched by severity, file and line within five. With `--fake` it compares
prompts only and calls no model. In CI, run the "Replay a source project's pull request"
workflow by hand. Its `repository` input (owner/name) is required, with no default; it
needs the `REPLAY_READ_TOKEN` secret, a token that can read that repository, and it
reports counts and prompt hashes only, since this repository's logs are public.

## Labels and feedback

Reply to every finding thread in one line that starts with a label word
(`labels.prefixes`, by default `accepted:` when the finding was right and `rejected:` when
it was wrong), then resolve it. Only a labelled reply from a repository owner, member or
collaborator counts.

- The `Review labels run` job is green whenever the check ran and posted the `Review labels` status,
  pass or fail; a red job means the check itself could not run and should be re-run.
- `devloop labels` posts the "Review labels" status: it fails while any finding thread,
  resolved or not, has no labelled reply, and stays pending until every review in
  `labels.wait_for` (statuses) and `labels.wait_for_checks` (check runs) has finished.
  Call [`labels.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/labels.yml) after the review jobs and on
  review replies.
- `devloop feedback` collects the labelled threads of recently merged pull requests into
  `review.feedback`. The reviewers learn from it: recent decisions become prompt
  examples, and a finding rejected three times is suppressed (listed in the summary, never
  a thread; a P1 never).
- A feedback store or patterns file that does not exist, or whose folder does not exist,
  adds nothing. One that exists but cannot be used (unreadable, a link to nothing, not
  UTF-8, not JSON, nested too deeply, not a JSON object, or a list key of the wrong type)
  is named, with the reason, in the log and under **Feedback not applied** in the
  summary, and the review runs without it
  ([decision 0026](decisions/0026-unread-feedback-runs-and-names-it.md)). Without the
  store its suppressions and labelled examples are not applied, so a finding they would
  hold back is posted; without the patterns file the review runs without its known
  failure patterns. Entries inside a list are not checked one by one: an entry that is
  not an object is skipped, and an object whose fields have the wrong type is still
  used: a wrong-typed title, rule or url is turned into text, and a wrong-typed severity,
  dimension or path falls back to `?`, `unknown` or `unknown file` (a known gap, out of
  scope of decision 0026).

## Metrics

`devloop metrics --days 7` measures the review loop over the pull requests merged in the
window: time to merge, size against `pr.max_lines`, finding threads by reviewer and
severity, labels and precision, model tokens, and every figure **per authoring tool**. A
pull request's tool comes from its commits' `Agent: <tool>/<model>` trailers, which the
`commit-msg` hook adds when `agents.commit_attribution` is `true` and `DEVLOOP_AGENT`
is set. Install the optional hook with `devloop agent --install`. Call
[`metrics.yml`](https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/metrics.yml) from a weekly workflow.
