- **The coming `devloop run`'s side of git.** The trusted base fetched from `origin` (an
  address a setting rewrites is refused), a worktree and a `run/<id>` branch per task, a
  pushed commit that is never forced and sends only that branch (no tags, submodules or
  signing, whatever the owner's settings), a catch-up merge whatever `merge.ff` says, the
  design check, what a head changes (both sides of a move, new files, submodule
  pointers), git run with hooks, `core.fsmonitor` and the attributes file off and the
  owner's settings held in memory from the start, and a fingerprint of every git settings
  file, hook, attributes file, graft and alternate. Not yet a command.
