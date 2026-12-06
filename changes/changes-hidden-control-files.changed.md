- **Without `[checks]`, a control file is never a document.** `devloop changes` counted a
  change to `.coveragerc`, `.pre-commit-config.yaml`, `.GitHub/workflows/x.yml` (only
  `.github/` in lower case was code), `AGENTS.md`, `CLAUDE.md` or `pyproject.toml` as
  documentation when a `docs.files` glob matched it, and wrote `code=false`, so the code
  checks were skipped. It now follows the merge gate's built-in control-file rules, as
  test selection does, and writes `code=true`. This changes the output for every project
  without `[checks]`: with the default `docs.files` (`*.md`), a pull request that changes
  only `AGENTS.md`, `CLAUDE.md`, a `SKILL.md`, a Markdown file under `devloop/` (council
  role cards, lenses) or a Markdown file in a hidden folder now runs every check.
