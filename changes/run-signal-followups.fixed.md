- **`devloop run`: no stop lands inside a git or `gh` start, and the exit codes for a
  signal are documented.** The loop's git and `gh` calls hold Ctrl-C, SIGTERM and a
  hangup only while the process starts, then raise them at once and kill and reap the
  call, so a stop never leaves a child running and unreaped, also when another stop
  comes during the kill. The handlers a hold sets are all put back, even when setting
  them fails partway or a stop comes while they are put back (also one sent to
  another thread), and the stop is then raised. The docs now say a stop that
  escapes the loop exits 130, 143 or 129.
