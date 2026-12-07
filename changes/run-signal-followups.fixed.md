- **`devloop run`: no stop lands inside a git or `gh` start, and the exit codes for a
  signal are documented.** The loop's git and `gh` calls hold Ctrl-C, SIGTERM and a
  hangup only while the process starts, then raise them at once and kill and reap the
  call, so a stop never leaves a child running and unreaped, also when another stop
  comes during the kill. The handlers a hold sets are put back even when setting them
  fails partway, and a stop that comes while they are put back waits until all of them
  are; only a stop sent to another thread, landing between two of them, can still cut
  that short. The docs now say a stop that escapes the loop exits 130, 143 or 129.
