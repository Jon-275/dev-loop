- **`devloop changelog build` deletes a fragment of several entries.** It checked a
  fragment's entries as one item, so a fragment holding more than one `- ` entry was
  inserted but never deleted, and the next build inserted its entries again. Each entry
  is now inserted and checked on its own, only the ones not there yet are inserted, and
  the fragment is deleted once all of them are. A continuation line that is not indented
  is indented, so it stays with its entry.
  `devloop changelog check` now refuses a line that holds only `-`, an entry with no
  text, which a build would otherwise have dropped.
