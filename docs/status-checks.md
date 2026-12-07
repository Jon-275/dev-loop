# Writing a status check

A required commit status decides whether a pull request may merge. Read this page when
you write a workflow that posts one, or to see why devloop's own status checks behave as
they do. Each rule names the failure it prevents.

## devloop's status checks

| Status | Workflow and command | Page |
|---|---|---|
| `Merge gate` | `gate.yml`, `devloop gate` | [Merge gate](gate.md) |
| `<Name> review`, such as `Gemini review` | `review.yml`, `devloop review` | [Model reviews](review.md#in-ci) |
| `Review labels` | `labels.yml`, `devloop labels` | [Model reviews](review.md#labels-and-feedback) |
| `Council review` | `council.yml`, `devloop council report --post` (in dev-loop, `council-verdict.yml`) | [The council](council.md#the-council-review-status) |
| `Base check` | `base.yml`, `devloop base` | [Base check](base-check.md) |
| `Full checks` | `full-checks.yml` | [Quick and full checks](checks.md#the-full-run) |

The rules below hold for all six statuses.

## 1. A status belongs to a commit, so guard before any write

GitHub stores a status on a commit, not on a pull request. Two pull requests with the
same head commit share its statuses. Before the first write, check that:

- the pull request is open;
- it goes into the branch you protect;
- it is not a fork's pull request whose head commit is also the head of a branch in the
  repository.

**Without it:** anyone can point a fork's branch at the head of one of your branches and
open a pull request. A pass for that pull request lands on your commit. A verdict for a
closed pull request, or for one into a release branch, lands there the same way.

When devloop finds that no status is due, it writes none, says so in the log and exits
0. See [a status belongs to a commit](security.md#a-status-belongs-to-a-commit),
[`status_guard.py`][guard] and [`gate/reader.py`][reader].

## 2. One writer of pending, and only after the guards

One piece of code posts `pending`, and only after the guards of rule 1 pass.

**Without it:** a shell step that posts `pending` "to be safe" writes on the shared
commit before anything checked that a status is due. Two writers also race: a late
`pending` can land after the verdict and leave a finished check looking unfinished.

In `gate.yml` and `labels.yml` only devloop writes `pending` or a verdict. The shell posts
only a `failure` for a run that broke, which can never let a pull request pass.
`review.yml` chooses its shell as the one writer of its status, after the same guards.

## 3. "Could not check" is a failure

When a check cannot judge, it posts `failure` and the job fails. That covers a missing
token, an error from GitHub, a timeout and a reply in the wrong shape. Not judged is
never a pass ([decision 0003](decisions/0003-fail-closed.md)).

Three ways to get this wrong:

- **A pass.** The check reports "healthy" for a change nobody judged.
- **A stale pass left standing.** The run dies before it posts, and an earlier `success`
  stays on the commit. Add a last step that runs on failure and posts `failure` on the
  head.
- **A silent exit 0.** The job is green, no status is written, and the required status
  waits with nothing to look at.

A malformed reply is "could not check", not "nothing to do". A record with no `state` is
not a closed pull request. A list that is not a list is not an empty list. For example,
`gh api ... --jq length` prints nothing when the call fails, and a shell test that reads
an empty string as zero then says "no branch shares this head".

When a devloop status says it could not check or could not run:

1. Open the run the status links to and read the error.
2. Fix the cause if it is yours (a missing secret or permission, a broken setting).
3. Re-run the job. A passing fault on GitHub's side clears on a re-run.

A red job with no status means the run could not read the head commit or could not write
the status. Read the failed step, fix the cause if needed (such as a missing
`statuses: write`), then re-run it.

devloop's Python calls retry HTTP 429, 500, 502, 503 and 504, or a lost connection, within
a budget per run ([decision 0012](decisions/0012-github-budget.md)); the workflows' shell
calls retry every 5xx. Any other answer is final at once. A read that still fails is never taken for an empty
answer.

## 4. One run at a time for each pull request, and never cancel one

A check reads GitHub, then posts. Two runs at once can finish out of order, and the older
answer lands last. Put the job in a concurrency group keyed by the pull request, with
`cancel-in-progress: false`.

A group keeps only the newest waiting run. That suits a check that reads everything again
each time, like the gate. A check that learns something from each event must not lose
one: `base.yml` and `main-health.yml` add `queue: max`, which keeps up to 100 waiting
runs (GitHub documents it for github.com and Enterprise Cloud).

**Cancelling a run** leaves no answer, and a commit marked `pending` stays so.

Reading again after posting is not a substitute. `labels.yml` has no group, because every
reply starts a run; each run reads the threads again after it posts. That lowers the
chance of an old answer landing last, but does not rule it out.

## 5. Judge the head as it is now

Read the head commit from the API when the run starts work, not from the event. A run
that waited in a concurrency group may start after a push.

**Without it:** the run judges a commit that is no longer the head, and the new head gets
no status.

Report on the commit that was judged. In [`gate.yml`][gate], devloop writes the commit it
read to the step's outputs as soon as it knows it. The failure step uses that, and falls
back to the head the first step found.

## 6. Trusted code from the default branch, pinned; the pull request is data

A job whose token can write a status checks out the default branch and installs the tool
from a release the caller names. It reads the pull request through the API or as git
objects. It never installs, imports or runs anything from it, and shares no cache with it.

**Without it:** a pull request edits the check, or a script it calls, and passes itself.
An action pinned by tag, or a tool installed from a branch, can change under you.

See [trusted reviews](security.md#trusted-reviews-on-pull_request_target) and
[what is not pinned](security.md#what-is-not-pinned).

## 7. Decide from the changed files, read by commit

When the verdict depends on what the pull request changes, read the changed files by the
base and head commits. Sort them with an allow-list of documents and a deny-list of
control files, both from the default branch.

**Without it:**

- a check that reads the description passes any pull request that says "docs only";
- a check that reads the pull request's own settings passes one that adds `**` to the
  documents;
- a list read by pull request number can change between the read and the post;
- with an allow-list alone, `docs/conftest.py` is a document; with a deny-list alone,
  every file type nobody thought of is one.

A list that cannot be read whole counts as a control change. See
[two lanes](gate.md#two-lanes), [control files](gate.md#control-files) and
[a pull request does not choose its own rules](security.md#a-pull-request-does-not-choose-its-own-rules).

## 8. Count only signals from the account or app that should post them

A status counts when the expected account posted it. A check run counts under its name
and from the expected app's id. A reply counts from an owner, member or collaborator.

**Without it:** any workflow on a branch of the repository can post a status of any name,
any app can create a check run called `Security scan`, and any account can reply
`accepted:`. See [what the gate trusts](gate.md#what-it-trusts) and
[statuses any workflow can post](security.md#statuses-any-workflow-can-post).

## 9. Pin the whole job in a test

Write a test that compares the whole job with an expected value: every step, every `run`
line, the `env`, the permissions and the concurrency group.

**Without it:** a test that asserts only `permissions.statuses == "write"` still passes
when someone adds `|| true` to the install line. See
[`tests/test_gate_workflow.py`][gate-test] and
[`tests/test_status_guard_workflows.py`][guard-test].

## 10. Introduce a required status in three steps

1. **Report it.** Merge the workflow. The status appears on every pull request, and
   nothing requires it.
2. **Compare it.** On real pull requests, check it against what it replaces: one before
   and after its reviews pass, one of documents only, one from a fork, and one whose
   branch was updated from the base.
3. **Require it.** Only then add it to branch protection and remove what it replaces.

**Without it:** a status required on the day it ships blocks every open pull request the
first time it is wrong, including the one that fixes it. For the gate, see
[rolling it out](gate.md#rolling-it-out).

## 11. Facts about events and calls

- **A run started by an edit tests the old merge.** After a pull request's base changes,
  a `pull_request` run started by `edited` checks out the merge into the old base, and a
  re-run uses the first run's commit and ref. The [Base check](base-check.md) exists for
  this.
- **A job skipped by a condition reports success**, and satisfies a required check. Never
  skip a required job on some events to save a run.
- **`pull_request_target` runs the default branch's workflow**, whatever the pull
  request's base. A new trusted workflow does not run on the pull request that adds it. Require its status only after it has reported
  on a later pull request (rule 10).
- **A review or reply event on a fork's pull request carries a read-only token.** A job
  started by `pull_request_review` or `pull_request_review_comment` cannot write a status
  there. Skip the status job for forks on those events
  ([when the gate runs](gate.md#when-it-runs)).
- **A call to a shared workflow in another repository must grant its permissions.** If
  the called workflow asks for more than the calling job grants, GitHub does not start
  the calling workflow at all, and every job in it is lost. The pull request that adds
  the call does not show this. Before merging a new call, push a throwaway branch with a
  workflow that makes the same call with `if: false`: a skipped run has started; a
  start-up failure has not.

## 12. Check a gate's exit code, not its filtered output

A pipeline's exit code is its last command's:

```bash
pytest -q | tail -3      # exit code 0: tail succeeded, whatever pytest did
```

In a workflow, run the gate as its own step, or set `set -o pipefail`. By hand, run it
unfiltered, or print the code:

```bash
pytest -q; echo "exit=$?"
```

**Without it:** a failing gate reads as a pass. The same holds for `grep`:
`ruff check . | grep -c error` exits 1 when there are no errors and 0 when there are some.

[gate]: https://github.com/Jon-275/dev-loop/blob/main/.github/workflows/gate.yml
[guard]: https://github.com/Jon-275/dev-loop/blob/main/src/devloop/review/status_guard.py
[reader]: https://github.com/Jon-275/dev-loop/blob/main/src/devloop/gate/reader.py
[gate-test]: https://github.com/Jon-275/dev-loop/blob/main/tests/test_gate_workflow.py
[guard-test]: https://github.com/Jon-275/dev-loop/blob/main/tests/test_status_guard_workflows.py
