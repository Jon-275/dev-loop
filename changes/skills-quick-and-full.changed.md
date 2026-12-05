- **The `testing-and-ci` and `address-review` skills know quick and full checks.** A
  green quick run is not the suite; the gate starts the full run, so never push to start
  one; a red `Full checks` is a failing gate, fixed with one push; never trust a status
  by its name; and `devloop ci-time` says whether to fold jobs or select tests.
