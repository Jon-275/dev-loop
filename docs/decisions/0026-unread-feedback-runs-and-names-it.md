# 0026: A review whose feedback cannot be read runs and names the file

Status: accepted, 2026-12-05.

## Decision

On 5 December 2026 the owner was asked "When review feedback can't be read, run and name
the file, or stop with exit 2?", and answered:

> Run and name it.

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
- A file that does not exist adds nothing and is not named: "no feedback yet" is the
  true state.
- A file that exists but cannot be read, is not UTF-8, is not JSON, is nested too deeply
  or is not a JSON object is named, with the reason, on stderr and in a "Feedback not
  applied" paragraph of the posted summary. The review runs without it.
- The reason is the error's kind and position, never the file's bytes, and it never
  reaches the model's prompt.
- The review's pass or fail still depends only on its findings. Read with
  [decision 0003](0003-fail-closed.md): the review can still judge the diff, and the
  feedback it ran without is named.

## Scope

It covers reading review feedback in `devloop review`
(`src/devloop/review/threads.py`). It does not cover `devloop feedback` or
`devloop lessons`, which write those files and still stop on a store they cannot read,
nor an entry of the wrong shape inside a store that was read.

## Date and source

5 December 2026, the owner's answer in the maintainer's session, while the fix for
unread feedback (`fix/unread-feedback`, the council design's part B) was being built.
