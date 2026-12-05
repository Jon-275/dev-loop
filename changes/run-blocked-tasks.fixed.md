- **A blocked task is left alone by `devloop run`.** A task its record marks `blocked` is no
  longer judged, reviewed or merged through its open pull request, and the loop reads the
  record again before each push, reply and merge.
