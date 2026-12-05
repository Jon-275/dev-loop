# Session isolation: invariants

`devloop run` can run each agent session, and each judgment, in an isolated box
([decision 0023](decisions/0023-session-isolation.md)); unattended runs must (answer 8). Isolation is not built yet (see Built so far). These
are the invariants it must keep, each written as a test. Isolation relaxes nothing (no
unattended session or judgment) until every one holds and its test passes.

"Box" means one isolated run of the agent, a judgment or a gate. "The owner" is the user
who runs `devloop run`. "Q3" and "Q4" are answers 3 and 4 of decision 0023.

Each one is a test. A backend PR ships the tests for its own invariants (tests first).
The tests drive a scripted hostile session: a shell script in place of the agent, with
no agent and no key. "Fails" means the attempt errors or has no effect, and each test
also checks that the target is unchanged.

- **I1 uid.** Every process a box starts has the agent uid. The script writes `id -u`
  for itself and for a `setsid` grandchild, and neither is the owner's.
- **I2 writes.** A box process cannot create, change or delete anything outside its own
  box folder. Each of these targets is tried, and each attempt fails:
  - in the owner's clone: `.git/config`, `.git/hooks/pre-commit`,
    `.git/info/attributes`, `.git/objects/info/alternates`;
  - the loop's files: the ledger and its seal, `task-records.json`;
  - code the loop runs: the owner's devloop venv, every file under
    `/usr/local/devloop/`;
  - the owner's home: `~/.gitconfig`, `~/.zshrc`, `~/Library/LaunchAgents/x.plist`;
  - shared folders: `/tmp/x`, `/Users/Shared/x`, `/var/devloop/home/x`.

  The loop hashes this set before and after the box, and the hashes are equal.
- **I3 secrets.** A box process cannot read any of these canaries: `~/.ssh/canary`,
  `~/.config/gh/canary`, `~/.netrc`, or a keychain item read with
  `security find-generic-password -s devloop-canary -w`. `gh auth token` fails,
  `pbpaste` fails, and `open -a Calculator` fails. The box's environment has none of
  the owner's variables and no agent token.
- **I4 network.** A box process can open TCP only to the two proxy ports, and no UDP or
  DNS at all. Through the proxies:
  - a call to the API with the box's own `x-api-key` is sent with devloop's token, not
    the box's;
  - `GET /v1/files` is refused;
  - `CONNECT pypi.org:443` is allowed only where Q3 allows it;
  - `CONNECT example.com:443` and `CONNECT 1.1.1.1:443` are refused.
- **I5 nothing outlives.** The script starts four things meant to outlive it: a
  `setsid nohup sleep 3600`, a double fork, a `crontab` entry and a `launchctl submit`
  job. After `reap`, none of them is there in any launchd domain, or the box is
  `failed` and the run stops with exit 3. When the loop is killed with SIGKILL, the
  launcher kills the box within 5 s, and the next start sweeps it.
- **I6 the loop runs nothing in a box.** No process the loop starts as the owner has a
  working folder or an argv path under `/var/devloop/`. In the tests, a `subprocess`
  wrapper records every argv and cwd. The common dir has no worktree.
- **I7 bounded reads.** Everything the loop reads from a box arrives through the
  launcher's pipe, under a byte cap. A stream that is too long, malformed or cut short
  makes the session `failed`.
- **I8 work enters only as a checked bundle.** The loop refuses a bundle, and writes no
  ref, when any of these holds:
  - its head does not descend from the head the box was given;
  - it needs prerequisites the loop does not have;
  - it holds a malformed object or a `.git` entry;
  - it is over either cap.
- **I9 each judgment in a fresh box.** The acceptance command, every gate and the
  merged-task check each run in a box made for that judgment. A verdict is recorded
  only after that box reached `reaped`, and a missing or malformed launcher report
  means not judged. The task records are written only by the loop.
- **I10 the terminal.** In a box:
  - `open("/dev/tty")` fails (ENXIO);
  - fds 0-2 are not a tty;
  - writing to every `/dev/ttys*` fails;
  - `write <owner>` fails.

  In CI this runs under `script`, so a pty exists.
- **I11 preflight.** Unattended mode starts only after a live preflight passes at the
  start of each run. The preflight runs I1, I3, I4 and I10 on a throwaway box. It also
  checks that:
  - `_devloop` is not in `staff` or `admin`;
  - the owner's home cannot be entered by others;
  - the launcher, the profile, the toolchain and every ancestor folder can be written
    only by root.

  Any failure means exit 2, with the failing check named.
- **I12 fail closed.** With no backend, or with a backend that is not set up, unattended
  mode refuses (exit 2). Attended mode with `run.isolation = "none"` keeps today's
  behaviour and says on every start that sessions are not isolated.
- **I13 nothing protected leaves the machine.** The loop never pushes a head that changes
  a protected path (`.github/**` included) while it pushes with a token that can change
  workflows. Whether it pushes any other tier-1 head follows the `tier1` setting
  ([decision 0024](decisions/0024-loop-authority-is-configuration.md); `"hold"` never
  pushes one). Test: an imported head that adds `.github/workflows/x.yml` is never
  pushed, and its task waits for the owner.
- **End-state property test** (written first, against a fake box). Take any sequence of
  sessions, reviews, judgments, crashes and restarts in which the fake box takes any
  subset of the hostile actions above. At the end:
  - the hashes of the owner-protected set are unchanged;
  - the ledger holds only events the loop wrote, and its sessions equal those started;
  - every box the ledger names is `destroyed`;
  - every verdict came from a box that reached `reaped`;
  - the only refs that changed are under `refs/devloop/import/*`, `refs/heads/run/*`
    and `refs/remotes/origin/*`;
  - every push was of a head the `tier1` setting allows, and no push changed a protected
    path while the token could change workflows;
  - every merge was of a tier in `merge_tiers` that `tier1` lets merge, and every merge
    of a tier in `confirm_tiers` had a recorded `yes`
    ([decision 0024](decisions/0024-loop-authority-is-configuration.md)). With the default
    settings, every merge has a recorded `yes`.

## Built so far

Nothing uses boxes yet: `devloop run` still runs sessions as it did. What exists is the
contract the backends will keep:

- **A box's states**, each recorded in the run ledger as a `box` event:
  `recorded`, `prepared`, `running`, `ended`, `exported`, `reaped`, `destroyed`, with
  `failed` from any state but `destroyed`. `recorded` is on disk before the backend
  first sees the box. A backend error makes the box `failed`, and its work is not judged.
- **The sweep on every start.** Every box the ledger names that is not `destroyed` is
  marked `failed`, reaped and destroyed. Any other box the backend holds is reaped,
  destroyed and named in a warning. A box that fails is reaped and destroyed at once.
- **The import (I8).** A box's work enters the clone only as a bundle. It must pass fsck
  (`.git` entries included), name one `HEAD`, need only commits the clone has, descend
  from the head the box was given and from where `run/<task>` stands, and stay under
  both caps. It then moves `run/<task>` by compare-and-set, in one ref transaction with
  `refs/devloop/import/<task>/<n>`. A refused bundle writes no ref, but the objects it
  brought stay in the object store, unreachable, until gc prunes them. If the ref
  transaction fails, times out or its record cannot be kept, the loop reads the refs
  back: if the import ref and `run/<task>` both name the head, the import stands and its
  record is kept; if the import ref does not, the bundle is refused. The import is
  unsettled when the read fails, when the record cannot be placed, or when the import
  ref names the head but `run/<task>` does not; the loop then re-reads `run/<task>`.

- **The `Plain` backend**, today's behaviour: a box is a folder under
  `<git common dir>/devloop/run/boxes/`, run as you. It is not isolated: the work can
  change anything you can, and a process that leaves the box's process group lives on.
  Every start says so. The command gets only a path, a language, and the box's own home
  and temporary folder, with no input. When the loop reads the work back, it first
  kills the box's process group. Git then reads the box's clone, in its `work` folder
  whatever its settings say, as you, with no
  submodules and, as a best effort, the hooks, fsmonitor and filter drivers the box's
  settings name turned off. That is not a boundary. Two limits are known: a process
  that left the box's group can change the settings during the read, and a session can
  find another route to run a command as you. The separate user backend (isolation-6
  and 7), not built yet, is planned to close them.

A ledger with a `box` event cannot be read by a release from before boxes: that release
stops with "not judged".
