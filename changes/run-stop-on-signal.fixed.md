- **`devloop run` records a stop by Ctrl-C, SIGTERM or a hangup.** At any step, or
  during a session, the run now writes `not judged: interrupted by <signal>` to the
  ledger and the note and exits 3. Before, Ctrl-C escaped with no stop written (exit
  130), and SIGTERM or a hangup killed the process with nothing written.
