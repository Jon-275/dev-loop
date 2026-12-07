"""The ``Base check`` commit status: a head's checks stand only for a base they ran against.

Most checks on a pull request depend on its base: the tests run on the merge into it, and
the file list, the size, the review's diff and the merge gate's lane are those between
the head and the merge base. When the base changes and the head does not, none of them
can be run again against the new base (a run started by the edit tests the old merge),
so this status says whether they still count.

A check on a pull request ran against one of two commits. The checks that read the pull
request's files (the model review, the council's status, the merge gate) read them from
the merge base with the base commit GitHub records, ``base.sha``. The checks that run
on the merge (the tests, the size count) ran on a merge into the base branch's tip of
that moment. As seen on dev-loop, ``base.sha`` is the branch's tip when the pull request
is opened or given another base branch; it did not move when the branch grew, nor on a
push that did not contain the branch's newer tip (#155, #78); it moved to that tip on a
push whose head had merged it in (#115, #97). So the two can differ, and both count.

The head's record (:mod:`devloop.base_record`) is the newest base that every check on it
was judged against. :func:`judge` is told the event that started it:

- On an event that runs some check (opened, synchronize, reopened, ready_for_review,
  labeled, unlabeled), checks ran against the event's ``base.sha`` and against the tip
  of the event's base branch. The tip is read when the job runs: at or after the one
  the tests merged into, unless the branch was moved back in between. Each is settled
  into the record: the record moves forward to it when it can, stays when it already
  contains it, and otherwise is marked :data:`MIXED`: checks on this head ran against
  bases that cannot stand for one another, and only a new head clears it.
- On opened and synchronize, a head with no record starts from those two.
- Where a base cannot be settled yet (there is no record, or a read failed), it is kept
  as a mark on the commit and a later run settles it. When the event's branch itself
  could not be read, the mark names a digest of the event's base commit and branch
  (:func:`devloop.base_record.digest`), and only a run that knows both settles it.
- An event's branch that is gone (a stacked pull request's parent, merged and deleted
  while the event's job waited) stands for the tip it had when it was deleted, when
  GitHub's activity log shows one life of it that only moved forward
  (:meth:`devloop.base_record.Api.last_tip`); otherwise it is a base nothing contains.
  A failed read of the log, or a log that does not show the deletion yet, fails the run
  and leaves a mark with a digest of its own (``digest(..., gone=True)``), which only a
  run of that event settles, from the log: never from a branch of that name made again.
- The event counts only for the head it names: a late run for an earlier head leaves
  its marks on that head and adds nothing to this one.
- On every event the status is then judged against the tip of the pull request's base
  branch as it is now: a success only when that tip contains the record and no file
  the pull request changes was changed between the two merge bases. Then the record
  moves forward to that tip.

Not covered: a base branch moved back, between an event and the first run that reads
that branch's tip (the event's own job, or a later one when that job failed), to a
commit that still contains ``base.sha`` but not the tip the tests merged into. It needs
a force-push to the base branch, which an author has when the base is their own branch.

Not judged is never a pass (decision 0003). With no record the status is pending. A
read that fails posts a failure where a commit is known to write on, and no post erases
a record or a mark, which are found under whatever was posted since. Where the pull
request cannot be read, that failure goes on the event's own head with no fork guard
applied, since nothing is known of the pull request: a failure, never a pass. A run that
fails may still have posted nothing (the post itself can fail), so when :func:`judge`
raises the workflow writes :func:`fallback`: for an event on which a check ran, the mark again, on
the event's own head (a bare failure would forget it; on another head it would be
false); otherwise the failure that names only the pull request, on the head the run
named or the event's.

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
from devloop.base_record import COMMIT, CONTEXT, NONE, Api, Record, digest, write
from devloop.git import ref_ok
from devloop.github_client import GITHUB_API
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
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
MIXED = "checks ran against bases that cannot stand for one another: update the branch"
COULD_NOT = "Base check could not check this head; see the run"
#: A failure that carries a mark: a check ran, and its base is still to be settled.
UNSETTLED = "could not settle a base this head's checks ran against: re-run the job"
#: Pending: nothing says what this head's checks ran against.
NO_RECORD = "no record of the base this head's checks ran against: push to it"


def unrecorded(text: str, number: int) -> str:
    """Return ``text`` for pull request ``number`` where there is no base to record.

    It ends with a ``none`` mark (:mod:`devloop.base_record`), so the merge gate reads it
    for this pull request alone: another pull request's on the same head neither passes
    nor fails this one (decision 0032).
    """
    return write(text, Record(number, NONE, "none"))


def fallback(number: int, event: str, base: str, ref: str) -> str:
    """Return what a workflow posts, as a failure, when the command itself posted nothing.

    The mark of the event (its base commit and base branch, as a digest) where a check
    ran on that event, so a later run that knows them reads the branch and settles it;
    "could not check", for this pull request, otherwise.
    """
    if event not in JUDGED:
        return unrecorded(COULD_NOT, number)
    return write(UNSETTLED, Record(number, digest(base, ref), "at"))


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
    api: Api,
    number: int,
    event: str,
    head: str,
    base: str,
    ref: str,
    run_url: str = "",
    outputs: str = "",
) -> tuple[str, str, str]:
    """Judge pull request ``number`` after ``event`` and post its Base check status.

    ``head``, ``base`` and ``ref`` are the event's: the commit its checks ran on, the
    base commit GitHub recorded then, and the base branch's name. What the event's
    checks ran against is two commits: ``base`` (the checks that read files) and the
    tip of ``ref`` (the checks that run on the merge), read now: it is at or after the
    tip they used unless the branch was moved back in between. The base the pull
    request has now is the tip of its base branch, read in the same run.
    A failed read or post, the verdict's included, leaves the reserve's failure.
    """
    if event not in EVENTS:
        raise fb.FeedbackError(f"{event!r} is not an event the base check knows")
    own = event in JUDGED
    unread: fb.FeedbackError | None = None
    tips: dict[str, str | None] = {}

    def tip_of(name: str) -> str | None:
        """Return branch ``name``'s tip, read once in this run."""
        if name not in tips:
            tips[name] = api.tip(name)
        return tips[name]

    lasts: dict[str, str | None | fb.FeedbackError] = {}  # a failed read too: read once a run
    logged = False  # a run of this event read its branch as gone: ask only the log

    def ran() -> list[str]:
        """Return the commits this event's checks ran against.

        For a branch that is gone, its last tip when GitHub's log proves it
        (:meth:`devloop.base_record.Api.last_tip`), else NONE: a base nothing contains.
        Once a run of this event read the branch as gone (``logged``), only the log
        answers: a branch of that name made again since is another branch.
        """
        end = None if logged else tip_of(ref)
        if end is None:
            # Only for what this event's checks ran against, even when the pull request's
            # own base is this branch: the base it is judged at is never taken from the log.
            if ref not in lasts:
                try:
                    lasts[ref] = api.last_tip(ref, base)
                except fb.FeedbackError as error:
                    lasts[ref] = error
            found = lasts[ref]
            if isinstance(found, fb.FeedbackError):
                raise found
            end = found
        return [base, NONE if end is None else end]

    def remember(sha: str, known: tuple[Record, ...] = (), *, last: bool = False) -> None:
        """Post, as failures on ``sha``, the marks of this event that are not there yet.

        ``last`` says the run could not check: the marks are then paid from the reserve.
        """
        try:
            new = [Record(number, fact, "ran") for fact in dict.fromkeys(ran())]
        except fb.FeedbackError:  # the tip is not known: a later run that knows the branch reads it
            new = [Record(number, digest(base, ref, gone=ref in lasts), "at")]
        for one in new:
            if one not in known:
                (api.closing() if last else api).post(
                    sha, "failure", write(UNSETTLED, one), run_url
                )

    try:
        pull = api.pull(number)
    except fb.FeedbackError:
        if own:
            remember(head, last=True)
        raise
    now, current = pull.base, pull.head.sha
    write_outputs(outputs, sha=current)
    if not pull.head.due:
        print(guard.notice(CONTEXT, number, current))
        return "not-due", "", ""
    if head != current:  # another head's event: it says nothing about this one
        url = f"{GITHUB_API}/repos/{api.repo}/commits/{head}/branches-where-head"
        try:
            free = own and api._get(url).data == []
        except fb.FeedbackError as error:
            free, unread = False, error  # judge this head, then fail: the fallback marks it
        if free:
            remember(head)
        own = False
    marks: tuple[Record, ...] = ()
    try:
        if not isinstance(now, str) or not COMMIT.fullmatch(now):
            raise fb.FeedbackError("GitHub's reply for the pull request names no base commit")
        here = pull.base_ref
        if not isinstance(here, str):
            raise fb.FeedbackError("GitHub's reply for the pull request names no base branch")
        top, found, marks = api.standing(current, number)
        live = tip_of(here)  # the base the pull request has now
        if live is None:
            raise fb.FeedbackError("the pull request's base branch is not there")
        facts: list[str] = []
        waiting: list[Record] = []  # events known only by digest that this run cannot name
        for left in marks:
            if left.kind == "ran":
                facts.append(left.tip)
            elif own and left.tip == digest(base, ref):
                continue  # this event's own, from a run that failed: settled below
            elif own and left.tip == digest(base, ref, gone=True):
                logged = True  # this event's own, read as gone: settled below from the log
            elif left.tip == digest(now, here):  # an event at the base as it still is
                facts += [now, live]
            else:
                waiting.append(left)
        mine = ran() if own else []
        facts += mine
        tip = found.tip if found is not None else mine[0] if event in PUSHED and mine else None
        if tip is None or waiting:
            new = [Record(number, fact, "ran") for fact in dict.fromkeys(mine)]
            new = [one for one in new if one not in marks]
            text, state = (NO_RECORD, "pending") if tip is None else (UNSETTLED, "failure")
            for one in new[:-1]:
                api.post(current, state, write(text, one), run_url)
            last = new[-1] if new else waiting[-1] if tip is not None else None
            said = write(text, last) if last else unrecorded(text, number)
        else:
            for fact in dict.fromkeys(facts):
                tip = NONE if NONE in (fact, tip) else _settle(api, current, tip, fact)
            why = MIXED if tip == NONE else _forward(api, current, tip, live)
            state = "failure" if why else "success"
            said = write(why or CONTAINED, Record(number, tip if why else live))
        ours = top is not None and top.creator == BOT_LOGIN
        same = ours and top is not None and (top.state, top.description) == (state, said)
        done = "kept" if same else "posted"
        if done == "posted":  # the last call that can fail before the verdict stands
            api.post(current, state, said, run_url)
    except fb.FeedbackError:
        if own:
            remember(current, marks, last=True)
        else:
            api.closing().post(current, "failure", unrecorded(COULD_NOT, number), run_url)
        raise
    if unread is not None:  # after the verdict: it stands, and the workflow marks the event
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
    if not ref_ok(args.base_ref):
        print("devloop base: --base-ref is the event's base branch", file=sys.stderr)
        return 2
    api = Api(token, repo)
    try:
        done, state, said = judge(
            api, args.pr, args.event, args.head, args.base, args.base_ref, args.run_url, outputs
        )
    except fb.FeedbackError as error:
        write_outputs(outputs, result="could-not-check")
        print(job_log.error(CONTEXT, f"could not check: {error}"))
        return 2
    write_outputs(outputs, result=done)
    print(f"Base check on #{args.pr}: {done}" + (f": {state}: {said}" if state else ""))
    return 0
