- **The documentation says what is true today.** The README lists every caller
  `devloop init --callers` writes, with this repository's own copy of each, says devloop
  runs on Linux and macOS only, and points to `devloop <command> --help` for every flag;
  `pyproject.toml` has the matching operating system classifiers. The task file page
  says `files` is enforced by `devloop run`, not by `devloop tasks verify`, and the loop
  page says where session isolation stands and that a session can still reset the
  ledger and its budgets until it is built.
