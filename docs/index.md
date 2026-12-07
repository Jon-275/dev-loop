# dev-loop

dev-loop gives every coding agent in a project the same rules and the same review loop.
The rules live in `AGENTS.md` and the skills; `devloop sync` copies them to where each
tool reads them, and git hooks and CI enforce them, so no agent can skip them. Install
it with `uv tool install git+https://github.com/Jon-275/dev-loop@v0.15.0`.

## Get started

- [Concepts](concepts.md): the ideas every other page relies on.
- [Adoption](adoption.md): set dev-loop up in a project, up to its first pull request.
- [Upgrading](upgrading.md): move a project to a new release.

## Configure

- [Configuration](configuration.md): every key of `devloop.toml`.
- [Permissions](permissions.md): what an agent may run, reach and write.
- [GitHub settings](github-settings.md): the repository settings dev-loop needs, and how to check them.

## Pull request checks

- [Model reviews](review.md): `devloop review`, in CI and locally.
- [Council](council.md): role cards and the `Council review` status.
- [Merge gate](gate.md): the one `Merge gate` status.
- [Base check](base-check.md): whether a head's checks ran against the current base.
- [Quick and full checks](checks.md): test selection on each push, every test once before merge.
- [Status checks](status-checks.md): rules for writing a status check of your own.

## The loop

- [Run](run.md): `devloop run` works through the task file to merged pull requests.
- [Isolation](isolation.md): the invariants that keep an agent session apart from you, and what is built so far.
- [Task file](tasks.md): `.devloop/tasks.json` and its acceptance commands.
- [Status](status.md): `devloop status`, one screen to start a session.
- [Notes](notes.md): hand-off notes between sessions.

## Reference

- [Skills](skills.md): the skills devloop ships and how to add your own.
- [Tool matrix](tool-matrix.md): where each coding tool reads rules and skills.
- [Security](security.md): what devloop trusts, and why.
- [Cost](cost.md): what a push costs in reviews and CI time.
- [Benchmark](benchmark.md): `devloop bench`, the local conformance benchmark.

## Decisions

The [decision records](decisions/0001-enforce-in-git-and-ci.md) say what was decided, why,
and how to apply it. Code and reviews follow them.
