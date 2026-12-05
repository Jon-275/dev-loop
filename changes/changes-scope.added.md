- **`devloop changes` says which tests a push needs.** With `[checks]`, it writes
  `scope` (`docs`, `selected` or `full`), `reason` and the counts, writes the selected
  test files with `--selection FILE`, and lists every selected and deselected file in
  the job summary. A partial run says coverage and the time budget are not judged. The
  rules come from the base; any other event, or rules not from the base, runs
  everything. `--local --base REV` previews the working tree. See
  [quick and full checks](docs/checks.md).
