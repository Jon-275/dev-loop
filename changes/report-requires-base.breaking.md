- **A council report must name `base`.** `devloop council report --post` refuses a report
  with no `base` (exit 2) before it reads the pull request, and posts nothing. Locally such
  a report is pending, and so is any report judged with `--paths`. A `Council review` an
  older devloop posted from a report with no `base` ("base not named") is judged again,
  so a review read against one base never stands for another
  ([decision 0034](docs/decisions/0034-report-requires-base.md)). The `council-review`
  skill writes `base` into the report right after planning. See the upgrade note.
