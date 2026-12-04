- **`devloop upgrade`.** With the new release installed, it renders every caller
  `devloop init --callers` wrote again at the release's commit, moves only the refs in
  any other workflow that names devloop, sets `framework.version`
  to its minor version (changing only that line), runs sync, and prints the sections of
  `docs/upgrading.md` between the old version and the new, which it does not check (exit
  3). It refuses before any write a workflow it may not move, naming each, and a run
  stopped part-way is finished by running it again. `--dry-run` writes nothing
  ([upgrading](docs/upgrading.md#devloop-upgrade)).
