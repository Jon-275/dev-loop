- **A council report can carry its proof in a form `devloop council report` checks.**
  A fenced block per finding, `` ```proof P1 open F1 ``, holds the command that was run
  and its output. With `--require-proof`, a report that counts a P0 or P1 with no such
  block, or whose blocks say a finding is open that the counts leave out, is refused:
  exit 2, not judged, nothing posted. devloop checks that the proof is there, well
  formed and counted; it does not run the command. Without the flag the verdict
  and the exit code are unchanged, and `devloop council report` prints one new line,
  `Proof: not checked…`, before the verdict line: read the verdict from the last line.
  With the flag, a report that counts no P0 or P1, holds no proof fence and has no odd
  line break gives the same verdict; one that quotes a proof fence or holds a form feed
  is refused.
