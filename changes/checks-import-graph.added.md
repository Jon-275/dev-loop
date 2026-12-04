- **`[checks]` and the module import graph.** A new, optional `[checks]` table names
  where a project's packages and tests are, and `devloop.import_graph` reads every
  import (inside functions too, relative ones, a test's `conftest.py` and
  `pytest_plugins`, helpers beside a test, and modules a test names by a string) and
  marks each file that reaches code another way (a process, an import by name, a file
  read beside it or by a path into the source tree). What it cannot read is a doubt,
  such as a `pytest_plugins` bound any way but a literal assignment, or a star import
  of a package beside a test; with a test root at the top, every file gets a test's
  checks. Nothing uses it yet.
