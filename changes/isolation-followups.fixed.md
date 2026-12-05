- **A box's import and git reads keep their promises.** When an import's ref transaction
  fails, times out, or is killed after it commits, the import ref is read back: if it
  names the head, the import stands and its record is kept; if not, the bundle is
  refused, and a refusal still writes no ref. Only if that read, or keeping the record,
  fails does it raise `Unsettled`, and the next call, in the same process too, records
  the bundle. Plain's git reads its output against a deadline, so a process that left
  git's group (`setsid`) and holds the output no longer outlasts the time limit, and a
  git that closed its output is let exit before its group is killed.
