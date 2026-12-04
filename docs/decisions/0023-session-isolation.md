# 0023: Session isolation for `devloop run`

Status: accepted, 2026-12-04. Answer 4, and the tier-1 half of invariant I13, are made project settings by [decision 0024](0024-loop-authority-is-configuration.md).

## Decision

On 4 December 2026 the owner was shown nine questions from the session-isolation design
(`.devloop/notes/design-session-isolation.md`, section 6), each with the designer's
recommendation, and answered: "all recommended for the isolation questions".

The options that answer accepts, as the questions put them:

1. **The first boundary on macOS:** a separate macOS user inside a Seatbelt profile.
2. **A one-time admin setup:** devloop may print, for the owner to run once with `sudo`,
   commands that:
   - create a hidden user and group, `_devloop`;
   - add a sudoers line that lets the owner's account run only the root-owned launcher
     as `_devloop`, with no password;
   - install the launcher, the profile and a pinned toolchain under `/usr/local`;
   - add `_devloop` to `cron.deny`.

   devloop never runs `sudo` itself.
3. **Network for build and review boxes:** the API only, through devloop's metering
   proxy. Packages come from the template venv built from the trusted lockfile. Judge
   and `env` boxes get PyPI.
4. **What isolation relaxes:** unattended sessions and judgments, with every merge
   queued for the owner's typed `yes`.
5. **The agent's login:** a separate long-lived token for devloop (`claude
   setup-token`). It is held only by devloop's API proxy, never in a box, and can be
   revoked on its own.
6. **CI runs the isolation tests:** yes, on macOS and Linux runners. They are scripted
   hostile sessions with no agent and no key, running devloop's own fixture commands
   through the judge path, never a project's acceptance commands.
7. **Disk:** the boxes and the template venvs go on their own APFS volume with a quota,
   for example 50 GB.
8. **Attended runs without isolation:** `run.isolation = "none"` (today's behaviour)
   stays available for attended runs. Unattended runs refuse it.
9. **The token the loop pushes with:** a fine-grained token with no `workflow` scope and
   no Actions write, instead of the owner's own `gh` token. A push that the protected-path
   check (I13) missed then cannot change a workflow. This changes answer 1 of decision 0017 for
   pushes.

## Why

The owner gave no reason with the answer. The question came from the design: without a
boundary, an agent session can write what git, a tool or the judge later reads or runs.
Several review rounds on the hook stack and on `devloop run` ended with that class
documented as a limit to be closed by isolation. Decision 0017 recorded "Attended now,
isolate next (Recommended)".

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading:

- Build isolation as the design's stack of pull requests. The changes that need none of
  these answers come first; each later pull request names the answer it carries out.
- Until the separate push token exists, the loop keeps pushing with the owner's token,
  and every merge stays attended (decision 0017). Isolation relaxes nothing until its
  invariants I1 to I13 hold and their tests pass (design section 4, and decision 0017's
  answer 4); answer 6 lets CI run those tests. The invariants are listed in
  [Session isolation: invariants](../isolation.md).
- devloop prints the admin commands and checks the result. It never runs `sudo` and
  never stores the agent token or the push token in a file inside the repository.
- Tier-2 and tier-3 merges stay attended: answer 4 relaxes sessions and judgments, not
  merges.

## Scope

It covers `devloop run` on the owner's macOS machine and the isolation tests in CI. A
Linux container backend is later work and needs its own decision. Revisit when the
repositories move to the `mmm-build` organisation and the merge queue is turned on.

## Date and source

4 December 2026, in the owner's working session, answering the nine questions above.
