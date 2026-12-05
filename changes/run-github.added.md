- **The coming `devloop run`'s side of GitHub**, through `gh` in the clone and naming
  its repository: the task's pull request (only from its own `run/<id>` branch, to the
  base, not from a fork), the gate's status at a head (only the workflow account's)
  and the council's (the workflow account's, or a council's verdict posted with
  `devloop council report --post` for this pull request, merge base and tier), a merge
  only at the judged head, and the review replies a session left, posted once and only
  to the threads it was given, each as its label then its text in a code block, so it
  links and mentions nothing. A reply a reviewer answered after a crash leaves its
  thread open; a reply that repeats an earlier round's is still posted. Not yet a
  command.
