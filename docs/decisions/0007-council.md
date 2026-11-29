# 0007: dev-loop has its own council, and uses it on itself

Status: accepted, 2026-11-29.

## Decision

dev-loop designs and reviews its own changes with a council of ten roles in
`devloop/council/`, in five reviewers:

| Reviewer | Roles | Why it is here |
|---|---|---|
| core | architect, test-quality | Always present. Stateful writes (sync, statuses, the feedback file) and fixes that need a test that fails without them |
| security | security | Always present. Workflows that hold model keys and write statuses on `pull_request_target` |
| operations | operability | Always present. Decision 0003: a failed or unjudged check is never reported as passed |
| claims | claims-docs, editor | Always present. Decisions 0004 and 0005, and docs that every adopter follows |
| domain | llm-apps | The model reviewers: prompts, providers, injection, spend |
| domain | public-api | Adopters depend on the commands, exit codes, `devloop.toml` keys and defaults, and workflow inputs |
| domain | agent-harness (new card) | Skills, the `AGENTS.md` template, tool adapters and the benchmark: what an agent is told and allowed |
| domain | ci-workflows (new card) | The reusable workflows: triggers, permissions, pins, statuses that must always report |

Tier 1 (`[tiers]` in `devloop.toml`) is what decides whether a change may merge, what
holds a key, what every adopter reads or calls, and what an agent is told or allowed:
the workflows, `review/`, `gate/`, the council's code and cards, `sync.py`, `config.py`,
`cli.py`, the tool adapters, the benchmark, the templates, the skills and the decisions.
Tier 1 summons all five reviewers and needs the `Council review` status
(`council.require_status = [1]`). Tier 2, the rest of the code, summons core and security.

The council design step is part of how dev-loop improves itself: a tier-1 or tier-2
change is designed with its summoned reviewers before it is written (`council-build`)
and reviewed by them before merge (`council-review`).

## Why

The owner named four failures that cost the most: a gate that passes a bad change, an
adopter that breaks on upgrade, a leaked key or forged status, and model spend with no
cap. Each role's severity anchors are written in those terms.

dev-loop shipped the council to other projects and had none itself: no role cards and no
tier-1 paths, so `devloop council plan` summoned nobody and the design step was skipped
on its own changes. An audit on 2026-11-29 then found fourteen defects in `main`, most
of the kinds these roles check.

## Proof

Before adoption the drafted council reviewed `main` at `242f1e6` without being told what
the audit had found, one pass per reviewer, and was scored against the audit's fourteen
defects. The bar was 70%.

- Found, 10 of 14 (71%): review stuck past 100 statuses; a council or gate verdict not
  re-judged when the base changes; an interrupted sync; the injection rule living only
  in the lens; an unpinned build backend in key-holding jobs; no retry on GitHub calls
  after the model was paid; the `docs.files` default; a benchmark run lost to one raising
  check; the benchmark's no-network claim; exit codes that break their contract.
- Missed, 4: a status that says "Reviewed" when nothing was reviewed; the empty
  `labels.wait_for` default as a defect of its own; two reviewers racing to post the same
  finding; a gate told to wait for a status it can never count. The operability,
  public-api and architect cards were sharpened for these after the replay. The sharpened
  cards have not been replayed.
- The council also reported about thirty findings the audit did not have. They are not
  yet confirmed, so precision is not measured; each is to be reproduced with a failing
  test before it is fixed, and the result recorded at the first quarterly review.

## How to apply

- Run `devloop council plan --paths <files>` before writing a change. If it summons
  reviewers, run `council-build` first, and `council-review` before merge.
- A change that summons nobody when it should (a new module, a new kind of risk) is a gap
  in the council: add the path to `[tiers]` or to a card's `summoned_by` in the same pull
  request, and say so.
- Review the council each quarter, as the `council-design` skill says: precision per role
  from labelled findings, a role for any area where accepted findings cluster, and the
  replay again after any change to a card.

## Scope

dev-loop itself. A project that adopts dev-loop designs its own council
([the council](../council.md)).
