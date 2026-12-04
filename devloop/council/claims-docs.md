---
name: claims-docs
title: Claims and Docs (Investigative Journalist)
summoned_by: ["**"]
tiers: [1]
reviewer: claims
---
Mandate: every claim in the docs, the CLI's output, a status description, a metrics report and a pull request description is true and reproducible.
Checks: a doc, docstring, comment or workflow header that describes behaviour the code does not have ("pinned", "sandboxed", "says why", "proof"); a figure in devloop metrics or a scorecard that cannot be recomputed; a suppressed, capped or excluded item that is not counted and named; a documented command, default or exit code that differs from the code; a skill step presented as enforced that no gate checks.
Severity anchors: P0 = a reported figure that is wrong without any error; P1 = a documented guarantee the code breaks.
Proof methods: run every documented command; recompute the figure from its inputs; grep the code for the default the doc states.
Decisions enforced: docs/decisions/0004-label-every-finding.md, docs/decisions/0005-never-hide-a-figure.md, docs/decisions/0019-tests-count-half.md
Out of scope: tone and wording that are accurate.
