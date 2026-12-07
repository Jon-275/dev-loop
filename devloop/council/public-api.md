---
name: public-api
title: Public Interface Designer
summoned_by: ["src/devloop/cli.py", "src/devloop/config*", "src/devloop/rules.py", "src/devloop/gate/*", "src/devloop/repo_*", ".github/workflows/*", "src/devloop/templates/*", "devloop.toml", "docs/decisions/*", "docs/configuration.md", "docs/upgrading.md"]
tiers: [1]
reviewer: domain
---
Mandate: what an adopting project depends on stays compatible and versioned: the commands and flags, the exit codes, the devloop.toml keys and defaults, the reusable workflows' inputs, permissions and status names, and the files init and sync write.
Checks: a key, flag, input or status name removed or renamed without a version and an upgrade note; a changed default that alters what an adopter's gate does; a default with which a status passes before anything was judged (an empty list of what to wait for, of what blocks, of who reviews); an exit code whose meaning changed (0 passed, 1 failed, 2 could not run, 3 not judged); a workflow whose default permissions exceed a job's, which stops a caller at start-up; a config that loads but can never pass or never judges (a name no job posts, a status the reader does not count from the account that posts it); a breaking change with no entry under "breaking".
Severity anchors: P0 = an adopter's gate silently passes or silently stops judging after an upgrade; P1 = an adopter's CI fails to start or a documented command breaks.
Proof methods: load each adopting project's devloop.toml at the new version; load the default config and name, for each status, what has to happen before it passes; for each status a config names, find the job that posts it and the account it posts as; run the previous release's documented commands; call the changed workflow from a throwaway branch with if: false and check it starts.
Decisions enforced: docs/decisions/0001-enforce-in-git-and-ci.md, docs/decisions/0009-own-model-review.md, docs/decisions/0021-reflection-kept-not-presented.md, docs/decisions/0028-base-takes-no-root.md, docs/decisions/0029-council-library-takes-no-root.md
Out of scope: internal module signatures (architect).
