# 0034: A council report must name the base it judged against

Status: accepted, 2026-12-07.

## Decision

On 7 December 2026 the owner was asked:

> Should a council report be refused when it names no `base` (the commit it judged against)? Today `base` is optional in the report.

The owner answered:

> Require it (Recommended)

The option said: a report without `base` can't be posted; it closes the
stale-report-on-base-change route; breaking for hand-written reports, so it ships with an
upgrade note.

## Why

The owner gave no reason beyond the option. The reasons put to the owner: the files a
council reads are those between the head and its merge base, so a report that names no
base could be posted after a retarget and stand for files nobody read
([decision 0010](0010-council-verdict-identity.md)). Not judged is never a pass
([decision 0003](0003-fail-closed.md)).

## How to apply

The decision is the sections above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- `devloop council report --post` refuses a report with no `base` (exit 2) before it
  reads the pull request, and posts nothing, whatever the change's tier. The check is
  `council_report.require_base`; `council_status.cli` calls it right after reading the
  report, and `publish` calls it again before its first read.
- The refusal says where `base` comes from: the `Merge base:` line of the plan the
  review followed, or notes written then. It says not to take it from a plan run after
  the review, since the base may have changed.
- An old report without `base` still parses, so it gets that reason, not a parse error.
  `devloop council report` without `--post` answers pending for it (exit 1), never
  success or failure.
- `--paths` compares no merge base, so no report is held to its base there: the answer
  is pending, never success or failure. A tier that needs no council is still "not
  required" locally.
- A `Council review` that devloop 0.15 or earlier posted from a report with no base
  ("safe: base not named, …" or "not safe: base not named, …") is no council's verdict
  now. CI judges that head again (pending where a council is needed) and says why on the
  run. `devloop run` reads it the same way.
- The `council-review` skill writes `head` and `base` into the report right after
  planning, so `base` is on disk before the review starts, and `pr` once the pull
  request exists.

Not covered:

- devloop cannot tell a `base` written at review time from one added afterwards. A base
  taken from a plan run after a retarget passes for the new base.
- Statuses posted by a devloop installed from a commit between the binding (f61dfa88)
  and the "base not named" words (5062c3e3) carry no such words, so they are kept. Both
  commits shipped together in 0.14.0; only a commit pin between them is affected.
- An old "base not named" success stays on a head until CI runs there again. The upgrade
  note says to re-run the council job on open pull requests.

## Scope

Every project that uses devloop's council report. The cost falls on hand-written reports
and on open pull requests whose `Council review` an older devloop posted from a report
with no base: they need a report that names `base`, posted again.

## Date and source

7 December 2026, the owner's answer in the dev-loop session.
