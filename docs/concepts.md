# Concepts

These are the few ideas every other page relies on. Read this page first.

## The loop

An agent reads `AGENTS.md` and the skills, makes a change on its own branch, reviews it
locally, and opens a pull request. From there CI decides, not the agent:

1. **Hygiene:** `devloop doctor --check`, the size limit, the changelog fragment, and
   whether only documents changed.
2. **Model reviews:** each reviewer posts its blocking findings as threads and a status
   ([model reviews](review.md)).
3. **Review labels:** every finding thread needs a member's reply that starts with a
   label word: `accepted:` (the finding was right; say what changed) or `rejected:` (it
   was wrong; say why). `[labels] prefixes` sets the words.
4. **Merge gate** (optional): one status that stands for the reviews and the labels. A
   pull request of documents only waits for no reviewer ([merge gate](gate.md)).
5. **Merge,** once every required status passes and every thread is resolved.

`devloop run` can drive this loop for a list of tasks, on your own machine
([the loop](run.md)).

## Gates live in git and CI

Instructions explain a rule; a gate holds it. Every rule that must hold is a git hook or
a required CI status, so no agent can skip it, and a failing gate is fixed, never
bypassed ([decision 0001](decisions/0001-enforce-in-git-and-ci.md)).

`AGENTS.md` and the skills have one source. `devloop sync` copies them to where each tool
reads them ([tool matrix](tool-matrix.md)), and `devloop doctor --check` fails when a copy
differs from its source.

## Fail closed, and "not judged"

A check that cannot judge never passes. A missing key, a failed read or an error from a
model or GitHub fails the check, or leaves it pending, and says why
([decision 0003](decisions/0003-fail-closed.md)). "Not judged" never looks like "passed".

Most commands use these exit codes; each command's page lists its own:

| Exit | Meaning |
|---|---|
| 0 | passed |
| 1 | failed: a problem was found |
| 2 | could not run: bad arguments, a `devloop.toml` that does not load, or git or the file system failed |
| 3 | not judged: the command ran, but could not decide |
| 130 | interrupted by Ctrl-C |
| 143, 129 | stopped by SIGTERM or a hangup (128 plus the signal's number) |

## Risk tiers and the council

Each changed file has a tier, set by the `[tiers]` globs in `devloop.toml`
([configuration](configuration.md)). A pull request takes its riskiest file's tier.

| Tier | Files | Review |
|---|---|---|
| 1 | a `1` glob: money, data writes, security, reported figures | every reviewer and the full council |
| 2 | everything else | the reviewers routed to tier 2, and a smaller council |
| 3 | a `3` glob, such as docs | the fewest reviews |

`review.providers` routes reviewers per tier. The council is a set of expert roles each
project designs from devloop's role library; every P0 or P1 finding it makes comes with a
command that was run. By default only tier 1 waits for its `Council review` status
([the council](council.md)).

## Quick and full checks

With `[checks]` set, each push runs only the tests the change can reach, and a full run
of every test on the exact head can be required before merge
([quick and full checks](checks.md)).

## Labels and lessons

The label on a finding's reply feeds two things:

- `devloop feedback` collects labelled, resolved threads. Each reviewer learns from them,
  and a finding rejected three times goes in the review's summary instead of a thread
  (never a P1).
- `devloop lessons` ranks the bug classes of accepted findings and writes the top ones
  into `AGENTS.md`, so every agent reads them before it changes code.

A thread without a label teaches nothing, so the `Review labels` status fails until every
finding thread has one ([decision 0004](decisions/0004-label-every-finding.md)).

## Metrics

`devloop metrics` measures the pull requests merged in a window: time to merge, size,
threads by reviewer and severity, labels and tokens. When a project opts in to the
`Agent:` commit trailer, it reports figures per coding tool. The tools are aligned when
their figures are alike; an outlier needs a fix in its instructions or adapter, not a new
gate. Nothing is dropped without being named
([decision 0005](decisions/0005-never-hide-a-figure.md)).
