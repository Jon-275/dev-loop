"""The ``Base check`` commit status: a head's checks stand only for a base they ran against.

Most checks on a pull request depend on its base: the tests run on the merge into it, and
the file list, the size, the review's diff and the merge gate's lane are those between
the head and the merge base. When the base changes and the head does not, none of them
can be run again against the new base (a run started by the edit tests the old merge),
so this status says whether they still count.

The base is the commit GitHub records for the pull request (``base.sha``). As seen on
dev-loop: it is the base branch's tip when the pull request is opened or given another
base branch; it did not move when that branch grew, nor on a push that did not contain
the branch's newer tip (#155, #78); it moved to that tip on a push whose head had
merged it in (#115, #97). The model review, the council's status and the merge gate
read their files from the merge base with it.

**A known gap.** The tests run on a merge into the branch's tip of that moment, which
can be ahead of ``base.sha``. The record below is ``base.sha``, so after a push made
while the base branch had grown it is behind what the tests ran on, and a later base
that contains the record but not that tip passes. The record must become the tip the
tests merged into before this status is required.

The head's record (:mod:`devloop.base_record`) is the newest base that every check
which reads its files from ``base.sha`` was judged against. :func:`judge` is told the
event that started it:

- On an event that starts every check on a head (opened, synchronize), a head with no
  record gets the event's base.
- On an event that runs some check (those and reopened, ready_for_review, labeled,
  unlabeled), a check ran against the event's base. The record moves forward to it when
  it can, stays when it already contains it, and otherwise is marked :data:`MIXED`:
  checks on this head ran against bases that cannot stand for one another, and only a
  new head clears it. Where that cannot be settled yet (there is no record, or a read
  failed), the base is kept as a mark on the commit and the next run settles it. The
  event counts only for the head it names: a late run for an earlier head leaves its
  mark on that head and adds nothing to this one.
- On every event the status is then judged: a success only when the pull request's base
  contains the record and no file the pull request changes was changed between the two
  merge bases. Then the record moves forward to that base.

Not judged is never a pass (decision 0003). With no record the status is pending. A
read that fails posts a failure where a commit is known to write on, and no post erases
a record or a mark, which are found under whatever was posted since. Where the pull
request cannot be read, that failure goes on the event's own head with no fork guard
applied, since nothing is known of the pull request: a failure, never a pass. A run that
fails may still have posted nothing (the post itself can fail), so when :func:`judge`
raises the workflow writes :func:`fallback`: for an event on which a check ran, the mark again, on
the event's own head (a bare failure would forget it; on another head it would be
false); otherwise the bare failure, on the head the run named or the event's.

GitHub keeps at most 1,000 statuses of one name on a commit. Past that no post is
taken, and what stands there is stale, so whatever gates on this status must also fail
when the job that posts it did not succeed.

The newest ``Base check`` on a commit is the last pull request's to post there. Two pull
requests on one head each keep their own record, but a reader of the bare commit status
sees whichever posted last: read it for one pull request through
:meth:`devloop.base_record.Api.standing`.

Runs for one pull request must not overlap: a status has no compare-and-set, so a run
that read before another's post would write over it.
"""

from __future__ import annotations

import argparse
import os
import sys

from devloop import job_log
from devloop.base_record import COMMIT, CONTEXT, NONE, Api, Record, write
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
from devloop.review.github import GITHUB_API
from devloop.review.labels import write_outputs
from devloop.review.model import BOT_LOGIN

#: Events that start every base-dependent check on the head they name.
PUSHED = ("opened", "synchronize")
#: Events on which some check runs against the event's base.
JUDGED = (*PUSHED, "reopened", "ready_for_review", "labeled", "unlabeled")
#: Every event the command takes. On ``edited`` no check runs.
EVENTS = (*JUDGED, "edited")
CONTAINED = "this head's checks ran against a base the current base contains"
MOVED = "the base no longer contains the one this head was checked against: push"
CHANGED = "the new base changed files this pull request changes: update the branch"
TOO_MANY = "too many files to compare the old base with the new: update the branch"
MIXED = "checks on this head ran against bases that cannot stand for one another: push"
COULD_NOT = "Base check could not check this head; see the run"
#: A failure that carries a mark: a check ran, and its base is still to be settled.
UNSETTLED = "could not settle a base this head's checks ran against: re-run the job"
#: Pending: nothing says what this head's checks ran against.
NO_RECORD = "no record of the base this head's checks ran against: push to it"


def fallback(number: int, event: str, base: str) -> str:
    """Return what a workflow posts, as a failure, when the command itself posted nothing.

    The mark of the event's base where a check ran on that event, so the next run still
    settles it; the bare "could not check" otherwise.
    """
    if event not in JUDGED:
        return COULD_NOT
    return write(UNSETTLED, Record(number, base, "ran"))


def _forward(api: Api, head: str, old: str, new: str) -> str:
    """Return an empty string when checks judged at ``old`` stand at ``new``, or why not.

    They stand when ``new`` contains ``old`` and no file between ``new``'s merge base
    and the head was changed between the two merge bases. A file's diff depends only on
    its content at the merge base and at the head, so the same merge base is the same
    diff whatever else the base gained.
    """
    if old == new:
        return ""
    if api.compare(new, old).ahead != 0:
        return MOVED
    was, now = api.compare(old, head), api.compare(new, head)
    if was.merge_base == now.merge_base:
        return ""
    between = api.compare(was.merge_base, now.merge_base)
    if between.files is None or now.files is None:
        return TOO_MANY
    return CHANGED if set(between.files) & set(now.files) else ""


def _settle(api: Api, head: str, tip: str, ran: str) -> str:
    """Return the record after a check ran against ``ran`` on a head recorded at ``tip``.

    ``ran`` when the record can move forward to it, ``tip`` when it already contains
    ``ran``, and :data:`NONE` when neither follows the other.
    """
    if tip == NONE or not _forward(api, head, tip, ran):
        return tip if tip == NONE else ran
    return tip if not _forward(api, head, ran, tip) else NONE


def judge(
    api: Api, number: int, event: str, head: str, base: str, run_url: str = "", outputs: str = ""
) -> tuple[str, str, str]:
    """Judge pull request ``number`` after ``event`` and post its Base check status.

    ``head`` and ``base`` are the event's: the commits its checks ran on and against.
    Returns what was done (``posted``; ``kept`` when the head already says it;
    ``not-due`` for a fork's pull request on a commit a branch here heads), then the
    state and the text. ``outputs`` is ``$GITHUB_OUTPUT``: the workflow is told the head
    (``sha``) as soon as it is known.

    Raises:
        FeedbackError: GitHub could not be read. A failure is posted first. When a
            check of this event ran, that failure carries a mark of the base it ran
            against, on the event's own head if the pull request could not be read, so
            the next run settles it and a re-run is not needed to keep it. With no such
            check and no pull request there is no commit to write on: nothing is posted.

    """
    if event not in EVENTS:
        raise fb.FeedbackError(f"{event!r} is not an event the base check knows")
    ran = base if event in JUDGED else None
    unread: fb.FeedbackError | None = None
    mark = Record(number, ran, "ran") if ran is not None else None
    try:
        pull = api.pull(number)
    except fb.FeedbackError:
        if mark is not None:
            api.post(head, "failure", fallback(number, event, base), run_url)
        raise
    now, current = pull.base, pull.head.sha
    write_outputs(outputs, sha=current)
    if not pull.head.due:
        print(guard.notice(CONTEXT, number, current))
        return "not-due", "", ""
    if head != current:  # another head's event: it says nothing about this one
        # What ran there is kept there, should that head come back: unless a branch here
        # heads that commit (or that cannot be read), whose own status it would cover.
        url = f"{GITHUB_API}/repos/{api.repo}/commits/{head}/branches-where-head"
        try:
            free = mark is not None and api._get(url).data == []
        except fb.FeedbackError as error:
            free, unread = False, error  # judge this head, then fail: the fallback marks it
        if free:
            api.post(head, "failure", fallback(number, event, base), run_url)
        ran = mark = None
    try:
        if not isinstance(now, str) or not COMMIT.fullmatch(now):
            raise fb.FeedbackError("GitHub's reply for the pull request names no base commit")
        top, found, marks = api.standing(current, number)
        if any(other.kind != "ran" for other in marks):  # never passed over: decision 0003
            raise fb.FeedbackError("a mark on this head is one this version cannot settle")
        tip = found.tip if found is not None else ran if event in PUSHED else None
        if tip is None:  # nothing says what the other checks ran against; remember this one
            fresh = mark is not None and mark not in marks
            state, said = "pending", write(NO_RECORD, mark) if fresh and mark else NO_RECORD
        else:
            known = [other.tip for other in marks]
            for fact in dict.fromkeys((*known, *((ran,) if ran is not None else ()))):
                tip = _settle(api, current, tip, fact)
            why = MIXED if tip == NONE else _forward(api, current, tip, now)
            state = "failure" if why else "success"
            said = write(why or CONTAINED, Record(number, tip if why else now))
    except fb.FeedbackError:
        api.post(current, "failure", write(UNSETTLED, mark) if mark else COULD_NOT, run_url)
        raise
    ours = top is not None and top.creator == BOT_LOGIN
    done = "kept" if ours and top and (top.state, top.description) == (state, said) else "posted"
    if done == "posted":
        api.post(current, state, said, run_url)
    if unread is not None:
        raise unread
    return done, state, said


def cli(args: argparse.Namespace) -> int:
    """Run ``devloop base``: 0 when it said what it did, 2 when it could not judge.

    The code does not say what the status is: a failure that was posted is 0. The
    workflow reads ``result`` from ``$GITHUB_OUTPUT`` (``posted``, ``kept``, ``not-due``
    or ``could-not-check``) and ``sha``, the head, which is written only once it is known.
    ``could-not-check`` does not say a failure was written: on any exit but 0 the
    workflow posts :func:`fallback` as a failure. A mark goes on the event's head,
    always; the bare text goes on ``sha``, or on the event's head when there is none.
    """
    token = os.environ.get("GITHUB_TOKEN", "")
    repo = args.repo or os.environ.get("GITHUB_REPOSITORY", "")
    outputs = os.environ.get("GITHUB_OUTPUT", "")
    if not token or "/" not in repo:
        print("devloop base: needs GITHUB_TOKEN and the repository (--repo)", file=sys.stderr)
        return 2
    if not COMMIT.fullmatch(args.head) or not COMMIT.fullmatch(args.base):
        print("devloop base: --head and --base are the event's full commits", file=sys.stderr)
        return 2
    try:
        done, state, said = judge(
            Api(token, repo), args.pr, args.event, args.head, args.base, args.run_url, outputs
        )
    except fb.FeedbackError as error:
        write_outputs(outputs, result="could-not-check")
        print(job_log.error(CONTEXT, f"could not check: {error}"))
        return 2
    write_outputs(outputs, result=done)
    print(f"Base check on #{args.pr}: {done}" + (f": {state}: {said}" if state else ""))
    return 0
