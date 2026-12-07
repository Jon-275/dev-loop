# GitHub settings

The repository settings a project that uses devloop needs. A rule in a document is not a
gate; the setting is. Set these when you adopt devloop, then check them with
`devloop doctor --repo` ([below](#check-the-settings)).

Branch rules live under **Settings → Rules → Rulesets** or **Settings → Branches**
(classic protection). Either works; do not set one rule in both with different values.
In the API fields below, `R` is `repos/OWNER/NAME` and `B` is the default branch.

## Required status checks

Require these on the default branch only:

- your code checks and the drift check ([adoption](adoption.md#4-branch-protection));
- `Merge gate`, in place of each `<Name> review` and `Review labels`
  ([merge gate](gate.md#rolling-it-out)). If you set `gate.context`, require that name;
- `Council review`, if the project has a council
  ([the council](council.md#the-council-review-status)).

Bind each check to the app that posts it (GitHub Actions for devloop's), never "any
source". A council's verdict posted with `devloop council report --post` and your own
token is not from GitHub Actions: bind `Council review` only once verdicts are posted
from a workflow ([posting the verdict from CI](council.md#posting-the-verdict-from-ci)). List the same names in `github.required_checks` so `devloop doctor --repo`
checks them.

## A ruleset for the default branch

One active branch ruleset, targeting the default branch, with an empty bypass list:

| Rule (API type) | Setting |
|---|---|
| Restrict deletions (`deletion`) | on |
| Block force pushes (`non_fast_forward`) | on |
| Require a pull request before merging (`pull_request`) | 0 approvals, conversation resolution required (`required_review_thread_resolution`) |
| Require status checks to pass (`required_status_checks`) | the checks above, each with its app (`integration_id`) |

## Allow `pull_request_target` for devloop's callers

In a public repository, GitHub starts a `pull_request_target` workflow only when an
Actions policy of the repository allows it. devloop's review, council and base callers
(`.github/workflows/devloop-reviews.yml`, `devloop-council.yml`, `devloop-base.yml`, or
your own names) run on that event.

Add an active repository Actions policy with a `restrict_action_events` rule whose
`allowed_events` include `pull_request_target`, and whose `conditions.workflow_path`
includes those caller files and no others. A private repository needs no policy. The
`pull_request_target_allowed` line of `devloop doctor --repo` judges it
([below](#check-the-settings)).

## The baseline

| Setting | Value | Why | Where it is set (API field) |
|---|---|---|---|
| A pull request before merging | Required, with zero required approvals. | The checks and reviews run on pull requests. An author cannot approve their own pull request ([left out on purpose](#left-out-on-purpose)). | Branch rule (`GET R/branches/B/protection`: `required_pull_request_reviews` is present; ruleset rule `pull_request`) |
| Required status checks | Few, each reported on every pull request. | A required check that never arrives blocks the merge; a skipped one can count as a pass. | Branch rule (`required_status_checks.checks[].context`) |
| Source of each required check | The app that posts it. | Otherwise any app or token that can write a status can post the name. | The same list (`required_status_checks.checks[].app_id`; ruleset `integration_id`) |
| Review status | `Merge gate` alone, on the default branch only. | One name to require; a docs-only pull request waits for no reviewer. | The same list |
| Rules apply to administrators | On | A rule the owner can skip is not a gate. | Branch rule (`enforce_admins.enabled`; ruleset: empty `bypass_actors`) |
| Force pushes to the default branch | Blocked | A force push can remove reviewed commits and their statuses. | Branch rule (`allow_force_pushes.enabled`; ruleset rule `non_fast_forward`) |
| Deletion of the default branch | Blocked | Deleting the branch removes its protection. | Branch rule (`allow_deletions.enabled`; ruleset rule `deletion`) |
| Conversations resolved before merge | On | `Review labels` checks every thread has a labelled reply; this checks each is closed. | Branch rule (`required_conversation_resolution.enabled`; ruleset `pull_request` rule, `required_review_thread_resolution`) |
| Default workflow token | Read-only | A workflow without a `permissions` block can change nothing. | Settings → Actions → General (`GET R/actions/permissions/workflow`: `default_workflow_permissions` is `read`) |
| Actions pinned to a commit | Required | A tag can be moved to other code; a commit cannot. | Settings → Actions → General (`GET R/actions/permissions`: `sha_pinning_required`) |
| `pull_request_target` policy | Allowed for devloop's callers only (public repositories). | GitHub does not start those workflows otherwise. | Repository Actions policy (`GET R/actions/policies`: a `restrict_action_events` rule) |
| Fork pull requests and secrets | No reviewer key until a maintainer approves; a new push withdraws approval. | The review job holds API keys and a token that writes statuses. | The caller: `review.yml` with `gate: members` and `unapprove.yml` ([outside pull requests](review.md#outside-pull-requests)). No setting shows it. |
| Workflow runs from outside contributors | Need approval, for all of them. | A fork's run uses your runners and can post to the pull request. | Settings → Actions → General (`GET R/actions/permissions/fork-pr-contributor-approval`: `approval_policy` is `all_external_contributors`) |
| Secret scanning | On | A committed key is reported. | Settings → Advanced Security (`GET R`: `security_and_analysis.secret_scanning.status`) |
| Push protection | On | A push holding a known kind of key is refused. devloop sends changed files to the reviewers' vendors ([security model](security.md#what-each-model-vendor-receives)). | Settings → Advanced Security (`GET R`: `security_and_analysis.secret_scanning_push_protection.status`) |
| Dependabot alerts | On | A known vulnerable dependency is reported. | Settings → Advanced Security (`GET R/vulnerability-alerts` answers 204) |
| `CODEOWNERS` | Lists `.github/`, `devloop.toml` and code that posts a status or holds a key; says whether review is required or advice. | A pull request can add a workflow that posts a required status ([security model](security.md#statuses-any-workflow-can-post)). | `.github/CODEOWNERS`, and "Require review from Code Owners" (`require_code_owner_reviews`; ruleset `require_code_owner_review`) |
| `SECURITY.md` and private vulnerability reporting | Both present | A reporter needs a private way in. | `SECURITY.md`, and Settings → Advanced Security (`GET R/private-vulnerability-reporting`: `enabled`) |
| Merge method | Merge commits only | After a merge commit, the next pull request in a stack needs no rebase. | Settings → General (`GET R`: `allow_merge_commit` true, `allow_squash_merge` and `allow_rebase_merge` false) |
| Delete the branch on merge | On | Merged branches do not pile up. In a stack, move the next pull request's base first. | Settings → General (`GET R`: `delete_branch_on_merge`) |
| Reviewer API keys | One per reviewer, with a spend cap at the provider. | The cap limits what a mistake or a leak can cost ([cost model](cost.md)). | The provider's console |

## Check the settings

`devloop doctor --repo OWNER/NAME` reads the live settings (every call is a GET) and
compares them with `[github]` in `devloop.toml`
([configuration](configuration.md#github)), whose defaults are the baseline above.

```bash
GITHUB_TOKEN=... devloop doctor --repo OWNER/NAME          # one line per setting
GITHUB_TOKEN=... devloop doctor --repo OWNER/NAME --json   # the same, as records
GITHUB_TOKEN=... devloop doctor --repo OWNER/NAME --informational pull_request_target_allowed
```

Each line is `ok`, `differs` (with the expected and found values), `not judged` (with
the reason, such as a token without admin rights) or `skipped` (the key is `"skip"`).

| Exit | Meaning |
|---|---|
| 0 | Every setting was judged ok. |
| 1 | A setting differs. |
| 2 | The command could not start: no token, or an invalid `devloop.toml`. |
| 3 | None differs, but one was not judged. "Not judged" is never healthy. |

A branch rule counts when classic protection or an active ruleset on the default branch
makes it; both are read. `enforce_admins` is ok only when every source that supplies an
expected rule holds administrators to it. When the sources disagree on code-owner
review, a `code_owner_review_sources` line says so.

These keys are judged: `required_checks`, `required_checks_bound`, `require_pull_request`,
`enforce_admins`, `allow_force_pushes`, `allow_deletions`, `conversation_resolution`,
`code_owner_review`, `default_token_read_only`, `sha_pinning_required`,
`fork_pr_approval`, `secret_scanning`, `push_protection`,
`private_vulnerability_reporting`, `delete_branch_on_merge` and `merge_methods`. Until
`required_checks` lists the project's checks, its line is `not judged` and shows the
checks found.

One more line, `pull_request_target_allowed`, has no key. It names each workflow of the
local checkout whose `on:` names `pull_request_target`:

- `ok` when an active repository policy allows each one, when there is none, or when the
  repository is not public;
- `differs` naming each one no policy allows;
- `not judged` when a policy, the visibility or a workflow cannot be read, or when
  policies covering one have other rule kinds or disagree.

Only the repository's own policies are read; an organisation's can still block the
event. GitHub shows the policies only to a token with Administration **write**.
`--informational pull_request_target_allowed` keeps that line's "not judged" out of the
exit code; a `differs` still counts.

### Check them every week

`settings-check.yml` runs the command on a schedule. When a setting differs or was not
judged, it opens or updates one issue, "Repository settings differ from devloop.toml",
and closes it after a clean run. The workflow's own token cannot read admin settings:
pass the optional secret `token`, a fine-grained token with read access to
Administration, to judge them. The weekly workflow passes `--informational
pull_request_target_allowed`.

### Check by hand

The command cannot see these:

- **Every required check arrives on every pull request.** Read the workflows.
- **`Merge gate` is the one review status.** That is your choice of names.
- **Every `uses:` names a full commit.** The command reads the setting, not the files.
- **Fork pull requests cannot reach secrets.** It is in the caller workflow.
- **Dependabot alerts.** The API answers 404 both when off and when hidden.
- **`CODEOWNERS` and `SECURITY.md`.** Read the files.
- **The spend cap on each reviewer key.** It is at the provider.

## Left out on purpose

Common advice the baseline leaves out for a project with one maintainer. A team should
reconsider the first.

- **Required approvals.** An author cannot approve their own pull request, so with one
  maintainer every pull request would block. The required statuses and resolved
  conversations are the gate.
- **Signed commits.** A signature shows which key made a commit, not that the change is
  right, and every clone and agent would need a key.
- **Linear history.** It forbids merge commits, which stacked pull requests need.
