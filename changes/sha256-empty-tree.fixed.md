- **Reviews work in SHA-256 repositories.** `devloop review` read attributes from the SHA-1
  empty tree and checked tree ids as 40 digits, so in a SHA-256 clone every diff and
  incremental review failed. The empty tree now comes from one resolver, keyed by the
  repository's object format; an unknown format stops the size check, review and council
  with the reason.
