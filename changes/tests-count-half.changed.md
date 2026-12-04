- **Test lines count half toward the size limit.** `devloop size` counts lines in
  `pr.test_paths` (new, default `["tests/*"]`) at half: the figure judged against
  `pr.max_lines` is the other lines plus half the test lines, rounded up once. This
  changes how a reported figure is computed, which the owner approved (decision 0019).
  Every run prints both parts, the patterns and the raw total, and marks test files in
  the largest-files list. `devloop metrics` still counts the raw lines and now says so.
  Set `test_paths = []` to count every line in full.
