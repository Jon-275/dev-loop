# 0031: The size counts every file's lines, whatever its attributes or content

Status: accepted, 2026-12-06.

## Decision

On 6 December 2026 the owner answered three questions about how `devloop size` counts a
pull request whose files git calls binary.

1. Asked:

   > Should binary files also count their lines?

   The owner answered:

   > Count them (Recommended)

   The option they picked said: "Recount every binary file with git diff --text, so the
   hole closes; real images and other binaries then add lines to the size (use
   pr.exclude for them)."

2. Asked to approve the change to a reported figure (text files marked `-diff` in
   `.gitattributes` now count), the owner answered:

   > Approve (Recommended)

3. Asked to accept the git floor for `--attr-source`, the owner answered:

   > Accept 2.40 (Recommended)

   The question named git 2.40. The council then proved the floor `--attr-source`
   actually needs is 2.41: git 2.40.4 refuses it ("unknown option"), and git's
   release notes for 2.41.0 announce it. devloop says 2.41.

So: no `.gitattributes` changes a pull request's size; a file git calls binary, real
or made so by one NUL byte, has its lines counted as text; and `devloop size` needs git
2.41 or later.

## Why

The owner gave no reason with the answers. The reasons put to the owner:

- A pull request that added `* -diff` to its own `.gitattributes` counted 0 lines and
  passed any limit. One NUL byte near the start of a file did the same. Both are wrong
  passes the pull request chooses for itself.
- Naming a binary file in the output keeps the figure visible
  (lesson 10: never hide a finding or a figure) but still lets the pull request pass; counting its lines
  closes the hole.
- `pr.exclude` already leaves out files a project does not want counted, read from the
  base and named in the output, so a real image or lock file has a reviewed way out.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- Every `git diff` that `devloop size` runs reads attributes from the empty tree
  (`--attr-source`), so no `.gitattributes` in the pull request, the base or the
  working tree applies. The machine's own attributes (`$GIT_DIR/info/attributes`,
  `core.attributesFile`) still do; no pull request can set them.
- A counted file that numstat calls binary is diffed again with `--text` and its added
  and deleted lines counted (a line ends at a line feed). It is listed under "Binary
  files, their lines counted as text" with its lines. A file in `pr.exclude` is left out
  and named, as before, and is not recounted.
- A binary file inside `pr.exclude_blocks` counts in full, never split.
- A git older than 2.41 refuses `--attr-source`: the size is not judged (CI exit 3,
  `--base` exit 2), and the line says git 2.41 or later is needed.

## Scope

It covers how `devloop size` counts lines. It does not change which files are excluded,
how test lines are halved ([decision 0019](0019-tests-count-half.md)) or the limit.

A file git cannot diff within its time limit leaves the size not judged
([decision 0030](0030-size-fails-closed-on-git.md)); its lines are never estimated.

## Date and source

6 December 2026, the owner's answers in the remediation session, on
[decision 0030](0030-size-fails-closed-on-git.md)'s pull request.
