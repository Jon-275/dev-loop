- **A pull request's `.gitattributes` no longer changes its size.** `devloop size` read
  attributes from the checkout, so a pull request that added `* -diff` or `* binary`
  counted 0 lines and passed any limit. Attributes now come from the empty tree: no
  `.gitattributes` changes the count, a file binary by its content is named with how
  many there are, and a submodule counts even when `.gitmodules` says `ignore = all`. A
  text file kept out of the count with `-diff` now counts; list it in `pr.exclude`.
  `devloop size` needs git 2.40 or later; an older git leaves the size not judged.
