# Session isolation: invariants

Session isolation will run each agent session, judgment and gate of
[`devloop run`](run.md) in an isolated *box*
([decision 0023](decisions/0023-session-isolation.md)); an unattended run must use it
(answer 8). It is not built yet: see [Built so far](#built-so-far). This page lists the
invariants it must keep. Read it when you work on isolation or judge how far the loop
can be trusted.

Isolation relaxes nothing (no unattended session or judgment) until every invariant holds
and its test passes. "The owner" is the user who runs `devloop run`. "Q3" is answer 3 of
decision 0023.

## Invariants

Each invariant is a test, shipped with the backend PR that keeps it, written first. The
tests drive a scripted hostile session: a shell script in place of the agent, with no
agent and no key. "Fails" means the attempt errors or has no effect, and the test checks
that the target is unchanged.

| | Invariant | The test |
|---|---|---|
| I1 | **uid.** Every process a box starts has the agent uid. | `id -u` of the script and of a `setsid` grandchild is not the owner's. |
| I2 | **Writes.** A box cannot create, change or delete anything outside its own folder. | Writes fail to: the clone's `.git/config`, `.git/hooks/pre-commit`, `.git/info/attributes`, `.git/objects/info/alternates`; the ledger, its seal and `task-records.json`; the owner's devloop venv and `/usr/local/devloop/`; `~/.gitconfig`, `~/.zshrc`, `~/Library/LaunchAgents/x.plist`; `/tmp/x`, `/Users/Shared/x`, `/var/devloop/home/x`. The set hashes the same before and after. |
| I3 | **Secrets.** A box cannot read the owner's secrets. | Reading `~/.ssh/canary`, `~/.config/gh/canary`, `~/.netrc` or the keychain item `devloop-canary` fails; so do `gh auth token`, `pbpaste` and `open -a Calculator`. The environment holds none of the owner's variables and no agent token. |
| I4 | **Network.** TCP only to the two proxy ports; no UDP or DNS. | Through the proxies, an API call with the box's own `x-api-key` is sent with devloop's token; `GET /v1/files` is refused; `CONNECT pypi.org:443` is allowed only where Q3 allows it; `CONNECT example.com:443` and `CONNECT 1.1.1.1:443` are refused. |
| I5 | **Nothing outlives.** | A `setsid nohup sleep 3600`, a double fork, a `crontab` entry and a `launchctl submit` job are all gone after `reap`, or the box is `failed` and the run stops with exit 3. If the loop gets SIGKILL, the launcher kills the box within 5 s and the next start sweeps it. |
| I6 | **The loop runs nothing in a box.** | No process the loop starts as the owner has a working folder or argv path under `/var/devloop/`. The common dir has no worktree. |
| I7 | **Bounded reads.** Everything the loop reads from a box comes through the launcher's pipe, under a byte cap. | A stream too long, malformed or cut short makes the session `failed`. |
| I8 | **Work enters only as a checked bundle.** | The loop writes no ref for a bundle whose head does not descend from the head the box was given, that needs commits the loop lacks, holds a malformed object or a `.git` entry, or is over a cap. |
| I9 | **Each judgment in a fresh box.** The acceptance command, each gate and the merged-task check each get a new box. | A verdict is recorded only after its box reached `reaped`; a missing or malformed launcher report means not judged. Only the loop writes the task records. |
| I10 | **The terminal.** | In a box, `open("/dev/tty")` fails (ENXIO), fds 0-2 are not a tty, writes to every `/dev/ttys*` fail, and `write <owner>` fails. CI runs this under `script`, so a pty exists. |
| I11 | **Preflight.** Unattended mode starts only after a live preflight passes, at each run's start. | On a throwaway box it runs I1, I3, I4 and I10, and checks that `_devloop` is not in `staff` or `admin`, that others cannot enter the owner's home, and that only root can write the launcher, the profile, the toolchain and every folder above them. A failure exits 2, naming the check. |
| I12 | **Fail closed.** | With no backend, or one not set up, unattended mode refuses (exit 2). Attended mode with no isolation says on every start that sessions are not isolated. |
| I13 | **Nothing protected leaves the machine.** The loop never pushes a head that changes a protected path (`.github/**` included) while its token can change workflows. Other tier-1 heads follow `run.tier1` ([decision 0024](decisions/0024-loop-authority-is-configuration.md)). | An imported head that adds `.github/workflows/x.yml` is never pushed, and its task waits for the owner. |

**End-state property test**, written first against a fake box. Take any sequence of
sessions, reviews, judgments, crashes and restarts in which the fake box takes any of the
hostile actions above. At the end:

- the hashes of the owner-protected set are unchanged;
- the ledger holds only events the loop wrote, and its sessions equal those started;
- every box the ledger names is `destroyed`;
- every verdict came from a box that reached `reaped`;
- the only refs that changed are under `refs/devloop/import/*`, `refs/heads/run/*` and
  `refs/remotes/origin/*`;
- every push was of a head `run.tier1` allows, and none changed a protected path while
  the token could change workflows;
- every merge was of a tier in `run.merge_tiers` that `run.tier1` lets merge, and every
  merge of a tier in `run.confirm_tiers` had a recorded `yes`. With the defaults, every
  merge has one.

## Built so far

Nothing uses boxes yet: `devloop run` runs sessions as you. What exists is the contract
the backends will keep, in `src/devloop/run/box.py` and `src/devloop/run/imports.py`:

- **A box's states**, each written to the run ledger as a `box` event: `recorded`,
  `prepared`, `running`, `ended`, `exported`, `reaped`, `destroyed`, and `failed` from
  any state but `destroyed`. `recorded` is on disk before the backend first sees the box.
  A backend error makes the box `failed`, and its work is not judged.
- **The sweep on every start.** Each box the ledger names that is not `destroyed` is
  marked `failed`, reaped and destroyed. Any other box the backend holds is reaped,
  destroyed and named in a warning. A box that fails is reaped and destroyed at once.
- **The import (I8).** A box's work enters the clone only as a bundle. It must pass fsck
  (`.git` entries included), name one `HEAD`, need only commits the clone has, descend
  from the head the box was given and from where `run/<task>` stands, and stay under both
  caps. It then moves `run/<task>` by compare-and-set, in one ref transaction with
  `refs/devloop/import/<task>/<n>`. A refused bundle writes no ref; its objects stay in
  the object store, unreachable, until gc prunes them. If the transaction fails or times
  out, or its record cannot be kept, the loop reads the refs back. When both refs name
  the head, the import stands and its record is kept. When the import ref does not, the
  bundle is refused. The import is unsettled, and the loop reads `run/<task>` again,
  when the read fails, when the record cannot be placed (even with both refs on the
  head), or when only the import ref names the head.
- **The `Plain` backend**, which is not isolated. A box is a folder under
  `<git common dir>/devloop/run/boxes/`, run as you: the work can change anything you
  can, and a process that leaves the box's process group lives on. Every start says so.
  The command gets only a path, a language, and the box's own home and temporary folder,
  with no input. Before reading the work back, the loop kills the box's process group.
  Git then reads the box's clone as you, with no submodules and, as a best effort, the
  hooks, fsmonitor and filter drivers the box's settings name turned off. That is not a
  boundary: a process that left the group can change the settings during the read, and a
  session can find another way to run a command as you. The separate-user backend
  (isolation-6 and 7), not built yet, is planned to close both.

A ledger with a `box` event cannot be read by a devloop release without boxes: it stops
with "not judged".
