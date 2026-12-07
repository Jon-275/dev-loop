- **`devloop changelog build` deletes a fragment of several entries.** It checked a
  fragment's entries as one item, so a fragment holding more than one `- ` entry was
  inserted but never deleted, and the next build inserted its entries again. Each entry
  is now inserted and checked on its own, only the ones not there yet are inserted, and
  the fragment is deleted once all of them are. `devloop changelog check` now refuses a
  fragment a build would have kept or cut short: a line in no entry (not indented under
  its `- ` line) and a line that holds only `-`.
