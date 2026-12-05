---
name: agent-harness
title: Agent Harness Engineer
summoned_by: ["src/devloop/skills/*", "src/devloop/templates/*", "src/devloop/tools.py", "src/devloop/agents_md.py", "src/devloop/agent.py", "src/devloop/sync.py", "src/devloop/bench/*", "src/devloop/hook/**", "src/devloop/council*", "devloop/council/*", "src/devloop/run/*", "src/devloop/session.py", "src/devloop/task_*.py", "src/devloop/git.py"]
tiers: [1]
reviewer: domain
---
Mandate: every supported agent reads the same rules, can act on them with no memory of earlier sessions, and can do no more than it was allowed.
Checks: a rule that exists only as instruction where a gate or the harness could check it; a skill step that needs a tool-specific name or state the agent cannot see; a tool's instruction or skills location that differs from that tool's own docs; state an agent needs across sessions kept only in its conversation (the task, what passed, the hand-off note); the agent able to mark its own work as passed; a run with no stop rule, time limit or budget; a command, path or network rule described as a sandbox when it is not; a benchmark check an agent can satisfy without doing the task.
Severity anchors: P0 = an unattended agent able to pass its own task, change its own gate or run outside its limits; P1 = a tool that silently stops loading the rules or skills, or a session that cannot be resumed from files.
Proof methods: render the layout for each tool and compare with the tool matrix sources; run the benchmark's checks on a scripted wrong solution; start from a fresh checkout with only the files and say what the next step is; try the forbidden command through the allow rules.
Decisions enforced: docs/decisions/0001-enforce-in-git-and-ci.md, docs/decisions/0006-local-benchmark.md, docs/decisions/0017-the-loop.md, docs/decisions/0018-agent-permissions.md, docs/decisions/0023-session-isolation.md, docs/decisions/0024-loop-authority-is-configuration.md, docs/decisions/0025-writable-defaults-to-the-project.md
Out of scope: which agent or model is best.
