- **Test selection runs every test when a hidden file or folder changes.** With
  `[checks]`, a change to `.coveragerc`, `.flake8`, `.pre-commit-config.yaml`,
  `.vscode/settings.json` or anything else under a name that starts with a dot could be
  counted as a document when a `docs.files` glob matched it, and run only the document
  tests, although the merge gate calls it a control file. Selection now asks the gate's
  rule, so every file the gate's built-in rules call a control file runs everything. This
  changes which paths run
  everything for every project with `[checks]`: pushes that change a hidden file now run
  the whole suite. Without `[checks]`, `devloop changes` answers as before.
