- **The `reflection` reviewer is no longer offered in the documents.** It still works
  for a project that names it (decision 0021); the examples now use `gemini`,
  `anthropic` or a reviewer of your own.
  `reflection` stays a reserved name, and resolves as before. `devloop doctor` warns
  when `[review.reviewers.reflection]` sets a key of its own and no `base_url`: that
  key goes to Reflection's built-in endpoint.
