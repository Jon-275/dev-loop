- **`.pytest.ini` and `.pytest.toml` run every test.** pytest reads its settings from
  both, but they were missing from the control file names, so a change to one alone
  could be counted as a document when a `docs.files` glob matched it, and run only the
  document tests.
  Both are now control files by name, like `pytest.ini` and `pytest.toml`.
