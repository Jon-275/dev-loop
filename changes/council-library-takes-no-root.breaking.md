- **`devloop council library` no longer takes `--root`.** It never read it: it lists the
  roles devloop ships and reads no project. A call that passes it is now refused with
  exit 2. Nothing devloop ships passes it
  ([decision 0029](docs/decisions/0029-council-library-takes-no-root.md)).
