- **Test selection by the module import graph.** With `[checks]`, the selector picks
  the tests whose imports reach a changed module, and a changed test file selects the
  tests that import it. Any doubt runs everything: a new, removed or renamed module, a
  control or lock file, a workflow, an unknown path, a file that cannot be parsed, a
  changed module no test imports, or a file pytest would collect that `checks.tests`
  misses. Tests that reach code past their imports, or import no module of the project,
  always run, each named with the reason. Without `[checks]`, nothing changes.
