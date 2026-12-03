# 0012: One budget for GitHub's failures in every run

Status: accepted, 2026-12-02.

## Decision

Every devloop command that calls GitHub has one budget per run for GitHub's failures,
and `devloop size` comes under the same host rule as every other command.

The owner was asked five questions (the design of one GitHub client, 29 November 2026)
and answered them on 2 December 2026: "use operations numbers, drop github enterprise
support, keep the 4 python retry, yes, re-read, add a 300 second limit". In the order
of the questions:

1. **Budget for the short jobs** (the gate, the labels check, the council status, the
   settings check): 4 retries and 120 seconds for reads, and a reserve of 1 retry and
   75 seconds for the closing status. That is 195 seconds inside the 300-second step.
   The feedback loop and the metrics keep 6 retries and 180 seconds.
2. **`devloop size`** no longer sends its token to a host `GITHUB_API_URL` names, and
   no longer follows redirects. Support for GitHub Enterprise Server is dropped.
3. **What Python retries** stays as it is: HTTP 500, 502, 503 and 504, and what it
   retries today besides (HTTP 429 and a lost connection). It is not widened to every
   5xx, which the workflows' shell retries.
4. **The council re-reads.** Asked "Should the council re-read after a repeated status
   post, as labels and the gate do?", the owner answered "yes, re-read".
5. **The settings check's doctor step** has a 300-second step limit.

## Why

The owner gave no reasons with the answers. The questions came from the design, which
found by running the code: each call had its own retries and no limit on time, so
twelve gate reads with GitHub down could wait 1,620 seconds in a 300-second step, and
the runner would stop the job before it could say that it could not check; `devloop
size` was the one command that sent a token to a host other than
`https://api.github.com/` and followed redirects; and a status post repeated after a
lost reply could put the council's pending over a verdict posted in between.

## How to apply

The decision is the section above. What follows is how the code keeps it: the author's
choices, checked by the council, which can change without a new decision.

- The numbers are defined once, with the client (`JOB_RETRIES`, `JOB_SECONDS`,
  `CLOSING_RETRIES`, `CLOSING_SECONDS`, `MAX_RETRIES`, `RETRY_SECONDS`), and a test
  reads each workflow's step limit, so neither changes without the other.
- A command makes its budget once and passes it to every call
  (`feedback.request(..., budget=)`); no call can make its own.
- A budget is charged for every wait and for every attempt that failed in passing.
  Once it cannot afford one more failed attempt, a read is not sent: it is an error
  like any failed read, never "empty" and never a pass (decision 0003).
- The reserve pays for the failure status of a run that could not check, and for the
  read that decides whether to post it. It always sends a call's first attempt.
- Each retry, and each retry not made, is a line on standard error with counts and
  seconds only.
- The council's CI posts are not sent again blind: after a failure that may have
  passed, the run reads the head's status and sends the post again only when the head
  shows neither it nor a council's verdict it would keep; a failed read sends only
  "could not check", from the reserve, never the post again. This is the author's reading of "re-read": a read before the repeat, so CI
  never becomes the author of a verdict. It leaves a window: a verdict posted after
  that read and before the repeat lands is still overwritten, and must be posted
  again. Asked whether this reading was acceptable, with that window stated, the owner
  answered "Accept read-before" (2 December 2026). A maintainer's report is still sent
  again blind.
- `devloop status`, added after the questions were asked, has its own numbers
  (`STATUS_RETRIES`, `STATUS_SECONDS`). Asked whether status, run at a session's start,
  should have a shorter budget than the short jobs' 4 retries and 120 seconds, the owner
  answered "1 retry, 45 s" (3 December 2026). To make both numbers hold together, the
  author gave status reads a 14-second timeout per socket operation (`STATUS_TIMEOUT`,
  sent by `status_http`): a budget keeps room for one failed attempt after each wait, so
  with the client's 30 seconds the retry would fit only after an attempt that took no
  time at all, and with 15 seconds never after an attempt that timed out, since a real
  timeout runs a little past its limit. With 14, a first attempt of up to 16 seconds is
  retried. That timeout is the implementation, not the owner's answer.
- The base check, added after the questions were asked, is built with the short jobs'
  numbers, and so is the one label read `devloop size` makes. Neither was the owner's
  answer: both are open to them.

## Scope

Every devloop command that calls GitHub from Python. The shared workflows' shell calls
(`gh api`, tried again after 2 and 4 seconds) keep their own rule. Not bounded: a
request that succeeds slowly, and a connection that trickles past its timeout. The
300-second step limit assumes each failed attempt ends within about 1.5 times the
30-second timeout, which applies to each socket operation, not to the whole request.

## Date and source

2 December 2026. The owner's answer, quoted above, to the five questions at the end of
the design for one GitHub client; relayed to the builder by the session that put the
questions.
