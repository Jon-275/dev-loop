- **The `reflection` reviewer is no longer offered in the documents.** It still works
  for a project that names it (decision 0021); the examples now use `gemini`,
  `anthropic` or a reviewer of your own.
  `reflection` stays a reserved name: a `[review.reviewers.reflection]` that sets a key
  of its own needs its own `base_url`, so that key never goes to the built-in host.
