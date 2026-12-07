# Cost model

What a pull request costs in CI minutes, model tokens and GitHub API requests, and the
settings that lower it. Read it when you choose reviewers or see a bill rise.

## What a push costs

Every push to a pull request runs CI and every routed reviewer again:

- **CI:** the caller's code checks plus `pr-hygiene.yml`.
- **Each model reviewer:** one model call, more for a pull request split into parts. The
  input is the lens, the rules, the feedback examples, the diff and up to 15 changed
  files. `devloop metrics` reports the tokens each reviewer used.
- **The council,** for tier 1 and 2: one pass per summoned reviewer, run by the author's
  agent.

So the number of pushes multiplies everything, and large pull requests cost most: more
rounds, each reading more.

### Waiting or running?

`devloop ci-time [--runs N] [--workflow ci.yml] [--repo owner/name]` reads the newest
completed workflow runs (read only, with `GITHUB_TOKEN`) and shows, per job, how long it
waited and how long it ran. Its last line says which case you are in:

- **Mostly waiting** (for a runner or a concurrency group): fewer, larger jobs save most.
- **Mostly running:** running fewer tests per push saves most ([checks](checks.md)).

Skipped jobs, jobs without times and runs that could not be read are counted and named.
A report with a run not read, or no job measured, exits 3. Only each run's latest
attempt is read.

## The levers

| Lever | Setting | Effect |
|---|---|---|
| One push per review round | `address-review` skill | the fewest reviewer runs |
| Small pull requests | `pr.max_lines` | fewer rounds, less text per review |
| Route reviewers by tier | `review.providers` | fewer reviewers on low-risk changes |
| High effort only where it matters | `review.high_effort` | cheaper ordinary reviews |
| A cap on reviews | `review.max_rounds` | no more model calls after the cap until a maintainer asks |
| Incremental reviews | always on | after a review, only the changes since are reviewed |
| Skip code checks on docs | `devloop changes` | a docs-only pull request runs only the tests that read docs |
| Review locally first | `review-locally` skill | findings fixed before a billed round |
| Council budget | `council.max_reviewers` | caps council passes per tier |

The weekly `devloop metrics` report shows what each reviewer finds for its tokens: route
a reviewer with few unique accepted findings away from low tiers first.

## No spend budget

devloop knows no prices and does not add up spend. Set a spend cap on each reviewer's
API key at the provider: that is the control for total spend.

`review.max_rounds` caps how many reviews one reviewer posts on one pull request
([a cap on reviews](review.md#a-cap-on-reviews)). It does not cap:

- the size of a review;
- the number of pull requests or reviewers;
- runs that fail before the summary is posted (a model error, say): they are not
  counted, though the provider may bill them, and a re-run is billed again;
- reviews a maintainer asks for with the `review-again` label.

## GitHub API reads per run

`devloop labels` and `devloop gate` read GitHub each time they run, and every reply on a
review thread starts both. The workflow token may make 1,000 REST requests per
repository per hour; GraphQL has its own limit. Tests pin these counts, so a change that
adds a request fails a test.

One evaluation of a typical pull request (from a branch of the repository, under 100
threads and 100 statuses), with nothing failing:

| Run | REST reads | GraphQL reads | Status writes | Requests |
|---|---|---|---|---|
| `devloop labels` | 3 | 2 | 2 | 7 |
| `devloop gate`, light lane, one check | 10 | 0 | 2 | 12 |
| `devloop gate`, strict lane, two statuses and one check | 10 | 0 | 2 | 12 |

What changes the counts:

- each further page of 100 threads: 1 GraphQL read per pass;
- each name in `labels.wait_for_checks`: 2 reads for `devloop labels`;
- each check in `gate.checks`: 2 of the gate's reads (with none, 8 reads);
- `gate.base_check`: 2 reads (the default branch's tip, once per pass), besides the base
  job's own check in `gate.checks`. Calling the gate as the base caller's last job, as
  [the gate's docs](gate.md) recommend, adds one gate evaluation (about 12 requests) on
  each of its seven events, `edited` included, which a fork's author can send at will.
  The gate's concurrency (one run going, only the newest waiting) bounds a burst;
- a fork's pull request: 1 read (the status guard);
- a verdict that changed while it was posted: 1 write;
- `gate.yml` reads the head once before devloop starts: 1 REST read;
- retries: a read or status post that fails in passing is retried, at most 4 times in a
  `devloop labels`, `devloop gate` or council run (plus one for the "could not check"
  status), and at most 6 in `devloop review`.

**A busy pull request.** One reply can start two runs (the comment event and the review
event). Each run is 5 + 12 + 1 = 18 REST requests, so a reply costs 36 REST requests and
4 GraphQL reads, and 20 replies in an hour use 720 of the 1,000. Answer a round's
threads together as one review. `gate.yml` runs one evaluation per pull request at a
time and keeps only the newest waiting run, so a burst costs less than the sum.
