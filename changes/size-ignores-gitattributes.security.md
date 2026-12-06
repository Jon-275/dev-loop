- **A pull request's `.gitattributes` and binary files no longer hide its size.**
  `devloop size` read attributes from the checkout, so a pull request that added
  `* -diff` or `* binary` counted 0 lines and passed any limit; one NUL byte near a
  file's start did the same. Attributes now come from the empty tree, so no
  `.gitattributes` changes the count, and a file git calls binary has its lines counted
  as text and is named, with its lines
  ([decision 0031](docs/decisions/0031-size-counts-every-file.md)). A submodule counts
  even when `.gitmodules` says `ignore = all`, a colored-diff or `diff.relative` setting in git config
  hides no lines, and a project in a repository subfolder counts its binary files and
  marked blocks in full. A text file kept out of the count with
  `-diff`, and a real binary such as an image, now count: list them in `pr.exclude`.
  `devloop size` needs git 2.41 or later; an older git leaves the size not judged.
