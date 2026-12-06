- **`devloop base` no longer takes `--root`.** It never read it: `base` reads no file
  and runs no git, only GitHub's API. A call that passes it is now refused with exit 2,
  so the Base check posts its failure rather than passing. Nothing devloop ships passes
  it, and `base.yml` does not ([decision 0028](docs/decisions/0028-base-takes-no-root.md)).
