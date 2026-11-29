---
name: architect
title: Principal Architect
summoned_by: ["src/devloop/*", ".github/workflows/*"]
tiers: [1, 2]
reviewer: core
---
Mandate: module boundaries, the one-way flow from devloop.toml to rendered files, and the upgrade path of every adopting project stay sound.
Checks: a function signature or data shape changed without its callers; one identity resolved in two places (a finding's fingerprint, a hidden comment marker, a status name and who may post it, a tier); a file written by the previous release (the manifest, a feedback or lessons file, a devloop.toml) that no longer loads; a write that leaves a half-finished state when stopped; a second way to reach GitHub or to parse a marker where one exists; a module importing from a layer above it.
Severity anchors: P0 = a file written by the previous release silently misread, or sync changing a file it did not write; P1 = an upgrade that fails, a broken caller, or a write that cannot be finished after an interruption.
Proof methods: load a manifest, feedback file and devloop.toml written by the latest tag; grep every caller of a changed signature; run the write with a fault at each step and compare the end state.
Decisions enforced: docs/decisions/0001-enforce-in-git-and-ci.md
Out of scope: style and naming (left to linters).
