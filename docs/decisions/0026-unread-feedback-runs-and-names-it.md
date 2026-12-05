# 0026: A review whose feedback cannot be read runs and names the file

Status: accepted, 2026-12-05.

## Decision

On 5 December 2026 the owner was asked "When review feedback can't be read, run and name
the file, or stop with exit 2?", and answered:

> Run and name it

## Why

The owner gave no reason with the answer. The two options, as they were put to the
owner:

- Run and name the file: stopping would block every review, including the review of the
  pull request that fixes the file, since both files are read from the base branch; and
  missing suppressions only show more findings, never fewer.
- Stop with exit 2 ("bad setup"), naming the file.

## How to apply

The decision is the section above. What follows is how the code keeps it, the author's
reading, which can change without a new decision:

- It covers the feedback store (`review.feedback`) and the patterns file
  (`review.lessons`) that `devloop review` reads from the trusted checkout.
- A file that does not exist, or whose folder does not exist, adds nothing and is not
  named: "no feedback yet" is the true state.
- A file that exists but cannot be read, a link to a file that does not exist, and a
  file that is not UTF-8, starts with a byte-order mark, is not JSON, holds a number too
  long to read, is nested too deeply, is not a JSON object, or whose `records`,
  `suppressed` or `classes` is not a list, is named, with the reason, on stderr and in a
  "Feedback not applied" paragraph of the posted summary. The review runs without it.
- Each named file says what the review lost: an unread store means its suppressions and
  labelled examples are not applied, so a finding they would hold back is posted; an unread lessons file means
  the review runs without its known failure patterns.
- The reason is the error's kind and position, never the file's bytes, and it never
  reaches the model's prompt.
- The review's pass or fail still depends only on its findings. Read with
  [decision 0003](0003-fail-closed.md): the review can still judge the diff, and the
  feedback it ran without is named.
- It does not cover `devloop feedback` or `devloop lessons`, which write those files and
  still stop on a store they cannot read.
- Known and out of scope: entries inside a list that was read are not checked one by
  one. An entry that is not a JSON object is skipped without a word. An object entry
  whose fields have the wrong type is used as it is: a field is turned into text, so a
  `title` or `rule` that is a list or an object appears in the prompt as that text, and
  a `rejections` of `true` passes as a count and is shown as "rejected True times".

## Scope

It covers reading review feedback in `devloop review`
(`src/devloop/review/threads.py`). Revisit it if review feedback ever adds findings or
changes a verdict rather than only holding findings back and steering the prompt, or if
the files stop coming only from the base branch.

## Date and source

5 December 2026, the owner's answer in the maintainer's session, while the fix for
unread feedback (`fix/unread-feedback`, the council design's part B) was being built.
