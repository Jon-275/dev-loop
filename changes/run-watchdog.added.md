- **A watchdog for agent sessions.** `devloop.session` can stop a session whose log has
  had no new byte for a set time: its whole process group is killed and the session is
  recorded `stalled`, never as passed. The benchmark sets no silence limit and is
  unchanged. With it come the coming `devloop run`'s session starter (tokens weighted as
  the owner chose) and its judge, which runs in a fresh checkout of the head with
  `PYTHONSAFEPATH=1`.
