"""Post the ``Council review`` commit status on a pull request's head.

Two writers keep it current (decision 0003: not judged is never a pass):

- **CI** (``council.yml``, on every push) posts without a report: pending while the
  head's tier needs a council, or success where none is required. Where a council is
  needed, it leaves in place a council's verdict for exactly this change, and judges
  again anything else.
- **A maintainer** posts a council report's verdict (``--report``) after the
  ``council-review`` skill ran, whatever stands on the head.

Every pending, pass and verdict posted here ends with what was judged: the pull
request's number, the merge base of its head and the tier (``council_report.bind``); the
commit the status sits on is the head. The "could not check" failure has no such ending.
A council's verdict for this change is a success
that starts "safe:" or a failure that starts "not safe:", bound to this number, merge
base and tier. So a run that reads the change does not keep a status with no binding (an
older devloop's, or one posted by hand), another pull request's, or one judged before
the base or the tier changed.

The head and the changed files are read from GitHub, never from a local checkout: one
read of the pull request, then the files by its two commits, so the files judged are that
head's whatever is pushed meanwhile. The
rules (``devloop.toml`` and the role cards) are read as git objects at the default
branch's tip as GitHub names it, never from working files; CI's own status may use its
checkout when GitHub says that is behind the tip with no rule file changed between them.
A change that cannot be read (a failed read, an empty or malformed list), or rules that
cannot be read, are not judged,
and the run fails. CI then writes a failure on the head that says so, unless it can read
that a council's verdict for this pull request stands there, which it leaves; a
maintainer's post writes nothing. With no head there
is no commit to write on, and nothing is posted.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from devloop import job_log
from devloop.council import (
    FULL_ID,
    POST_HINTS,
    CouncilError,
    Plan,
    Rules,
    plan,
    plan_unlisted,
    project_paths,
    rules_at,
)
from devloop.council_report import (
    NOT_REQUIRED,
    UNNAMED,
    VERDICT_STARTS,
    Binding,
    Report,
    ReportError,
    Verdict,
    bind,
    bound,
    judge,
    parse_report,
)
from devloop.git import git
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
from devloop.review.github import GITHUB_API, Http, Reply, http
from devloop.review.labels import write_outputs
from devloop.review.run import pr_tier

CONTEXT = "Council review"
#: A comparison lists at most 300 files, all on its first page; that many may be cut short.
COMPARE_FILES = 300
#: The pages of a head's statuses that are read, 100 contexts each, before giving up.
STATUS_PAGES = 10
#: CI's failure for a head it could not check. It has no binding, like the failure
#: ``council.yml`` writes for a run that broke: the next run judges again.
COULD_NOT_CHECK = "Council review could not check this head; see the run"
#: What CI's pending says of a change GitHub cannot list whole, and the log line for it.
UNLISTED = "GitHub did not list every file: see the run"
#: The notice for a success or failure on the head that CI does not keep.
JUDGED_AGAIN = (
    "The {state} that stood on this head was not a council's verdict for this change "
    "(#{pr}, merge base {base}, tier {tier}), so it was judged again. If a council "
    "reviewed this change, post its report again with a devloop later than 0.13.0"
)
#: The log line for a posted report that does not say what it was read against.
NO_BASE = (
    "The report names no `base` (the merge base the council read), so it was not held "
    'to this change\'s ({base}), and the status says "base not named". A report written '
    "with `base` at review time is held to it; do not add it to this report afterwards"
)
#: Words of CI's own statuses, which need no such notice when they are judged again.
OWN = (NOT_REQUIRED, "could not")
TOO_LARGE = (
    "GitHub did not list every file of this change (it changes 300 files or more, or the "
    "comparison lists another number of files or commits than the pull request reports): "
    "judged as tier {tier}, to be reviewed by: {reviewers}. Split a large pull request; "
    "re-run this job for a small one"
)


@dataclass(frozen=True)
class Pull:
    """One read of a pull request: its head, and what GitHub says of its change."""

    number: int
    head: guard.Head
    #: The base branch's commit, the commits the pull request has and the files it
    #: changes, as GitHub gave them: not yet checked (:meth:`Api.change` does).
    base: object
    commits: object
    changed_files: object


@dataclass(frozen=True)
class Change:
    """What is judged: the files between a pull request's head and its merge base.

    ``complete`` is False when GitHub could not list every file (too many to compare, or
    a comparison that is not of this pull request's commits): the paths are then not the
    whole change, and it is judged as the strictest tier (:func:`_plan`).
    """

    merge_base: str
    paths: tuple[str, ...]
    complete: bool


@dataclass
class Api:
    """The GitHub calls the status needs, each retried like the feedback loop's."""

    token: str
    repo: str
    send: Http = http
    sleep: Callable[[float], None] = time.sleep

    def _get(self, url: str) -> Reply:
        """Return one GET's reply: its JSON and the next page's URL."""
        return fb.request("GET", url, self.token, send=self.send, sleep=self.sleep)

    def pull(self, number: int) -> Pull:
        """Return pull request ``number`` as it is now, and whether its status is due.

        One read gives the head, the guard's answer and the base the files are compared
        with, so they describe the same moment.

        Raises:
            FeedbackError: GitHub could not be read, or names no head commit or no base
                repository.

        """

        def branches(sha: str) -> object:
            """Return this repository's branches whose head is ``sha``."""
            return self._get(
                f"{GITHUB_API}/repos/{self.repo}/commits/{sha}/branches-where-head"
            ).data

        data = self._get(f"{GITHUB_API}/repos/{self.repo}/pulls/{number}").data
        head = guard.head_of(data, number, branches)
        base = data.get("base") if isinstance(data, dict) else None
        return Pull(
            number,
            head,
            base.get("sha") if isinstance(base, dict) else None,
            data.get("commits") if isinstance(data, dict) else None,
            data.get("changed_files") if isinstance(data, dict) else None,
        )

    def change(self, pull: Pull) -> Change:
        """Return what ``pull`` changes: the files between its head and its merge base.

        The files are read by the two commits of that one read of the pull request, not
        by its number: a list by number is the list of whatever head it has when asked.
        A file moved counts at both names, so moving code never lowers a tier.

        The change is not complete when the pull request reports ``COMPARE_FILES`` files
        or more, when the comparison lists another number of files than it reports, or
        when it covers another number of commits than the pull request has.

        Raises:
            FeedbackError: the comparison cannot be read or is malformed (a commit id
                that is not one, a count that is not a number, a record with no file
                name or with an earlier name that is not text), or the pull request
                changes no file: the change is not judged.

        """
        head, base = pull.head.sha, pull.base
        if not isinstance(base, str) or not FULL_ID.fullmatch(base) or not FULL_ID.fullmatch(head):
            raise fb.FeedbackError("GitHub's reply for the pull request names no two full commits")
        if type(pull.commits) is not int or type(pull.changed_files) is not int:
            raise fb.FeedbackError(
                "GitHub's reply for the pull request does not count its commits and files"
            )
        url = f"{GITHUB_API}/repos/{self.repo}/compare/{base}...{head}?per_page=1&page=1"
        data = self._get(url).data
        unreadable = fb.FeedbackError(
            "GitHub's comparison of the pull request's two commits cannot be read"
        )
        if not isinstance(data, dict):
            raise unreadable
        merged = data.get("merge_base_commit")
        merge_base = merged.get("sha") if isinstance(merged, dict) else None
        total, files = data.get("total_commits"), data.get("files")
        if (
            not isinstance(merge_base, str)
            or not FULL_ID.fullmatch(merge_base)
            or type(total) is not int
            or not isinstance(files, list)
        ):
            raise unreadable
        found: list[str] = []
        for item in files:
            name = item.get("filename") if isinstance(item, dict) else None
            if not isinstance(name, str) or not name:
                raise fb.FeedbackError(
                    "GitHub's list of the pull request's files has a record with no file name"
                )
            found.append(name)
            previous = item.get("previous_filename")  # absent, null or "" : not moved
            if previous not in (None, "") and not isinstance(previous, str):
                raise fb.FeedbackError(
                    "GitHub's list of the pull request's files has a record whose "
                    "earlier name is not text"
                )
            if previous:
                found.append(previous)
        # The commit count also guards a base commit that is not the pull request's any
        # more: the comparison would then cover other commits than the pull request has.
        complete = (
            pull.changed_files < COMPARE_FILES
            and len(files) == pull.changed_files
            and total == pull.commits
        )
        if complete and not found:  # no file is tier 2, which passes where only tier 1 is judged
            raise fb.FeedbackError("the pull request lists no changed file")
        return Change(merge_base, tuple(found), complete)

    def default_tip(self) -> str:
        """Return the commit GitHub names as the default branch's tip.

        Raises:
            FeedbackError: it cannot be read, or the reply names no full commit id.

        """
        data = self._get(f"{GITHUB_API}/repos/{self.repo}/commits/HEAD").data
        sha = data.get("sha") if isinstance(data, dict) else None
        if not isinstance(sha, str) or not FULL_ID.fullmatch(sha):
            raise fb.FeedbackError("GitHub did not name the default branch's tip")
        return sha

    def behind(self, old: str, tip: str) -> list[str] | None:
        """Return the files changed from ``old`` to ``tip`` when ``old`` is behind ``tip``.

        None when GitHub says it is not: ``tip`` must be ahead of ``old`` and not behind
        it, with ``old`` itself as their merge base. A file moved counts at both names.

        Raises:
            FeedbackError: the comparison cannot be read, is not of the shape GitHub
                documents, or lists so many files that the list may be cut short.

        """
        data = self._get(f"{GITHUB_API}/repos/{self.repo}/compare/{old}...{tip}").data
        unreadable = fb.FeedbackError(
            "GitHub's comparison of this checkout with the default branch's tip cannot be read"
        )
        if not isinstance(data, dict):
            raise unreadable
        ahead, back, files = data.get("ahead_by"), data.get("behind_by"), data.get("files")
        if type(ahead) is not int or type(back) is not int or not isinstance(files, list):
            raise unreadable
        if len(files) >= COMPARE_FILES:
            raise unreadable
        base = data.get("merge_base_commit")
        merged = base.get("sha") if isinstance(base, dict) else None
        if data.get("status") != "ahead" or back != 0 or ahead < 1 or merged != old:
            return None
        names: list[str] = []
        for item in files:
            name = item.get("filename") if isinstance(item, dict) else None
            earlier = item.get("previous_filename") if isinstance(item, dict) else None
            if not isinstance(name, str) or not name or not isinstance(earlier, str | None):
                raise unreadable
            names += [name, earlier] if earlier else [name]
        return names

    def current(self, sha: str) -> Verdict | None:
        """Return the head's newest Council review status, or None.

        GitHub lists one status for each name, 100 to a page: every page is read until
        the status is found or the list ends.

        Raises:
            FeedbackError: the statuses cannot be read, a reply is not a list of them,
                that status has no state, or the status is not found and the list
                does not end within ``STATUS_PAGES`` pages, is not as long as GitHub
                says, or comes with no count: read as "no status", a verdict would be
                lost.

        """
        url: str | None = f"{GITHUB_API}/repos/{self.repo}/commits/{sha}/status?per_page=100"
        seen, total = 0, None
        for _ in range(STATUS_PAGES):
            if url is None:
                break
            reply = self._get(url)
            data = reply.data
            statuses = data.get("statuses") if isinstance(data, dict) else None
            if not isinstance(data, dict) or not isinstance(statuses, list):
                raise fb.FeedbackError("GitHub's reply for the head's statuses is not a list")
            for found in statuses:
                if isinstance(found, dict) and found.get("context") == CONTEXT:
                    if not isinstance(found.get("state"), str):
                        raise fb.FeedbackError("GitHub's Council review status has no state")
                    return Verdict(found["state"], str(found.get("description") or ""))
            seen, total, url = seen + len(statuses), data.get("total_count"), reply.next_url
        if url is not None:
            raise fb.TooLong(f"the head has more than {STATUS_PAGES} pages of statuses")
        if type(total) is not int or total != seen:
            raise fb.FeedbackError(
                f"GitHub listed {seen} of the head's {total!r} statuses: the list is not whole"
            )
        return None

    def post(self, sha: str, verdict: Verdict, url: str) -> None:
        """Post ``verdict`` as the Council review status on ``sha``."""
        body = {"state": verdict.state, "context": CONTEXT, "description": verdict.description}
        if url:
            body["target_url"] = url
        fb.post_status(self.repo, sha, body, self.token, send=self.send, sleep=self.sleep)


def _verdict_for(standing: Verdict | None, number: int) -> Binding | None:
    """Return what a council's verdict for pull request ``number`` says it judged, or None.

    None unless ``standing`` is a success that starts "safe:" or a failure that starts
    "not safe:" and ends with a binding that names this pull request.
    """
    if standing is None or standing.state not in VERDICT_STARTS:
        return None
    read = bound(standing.description)
    if read is None or not read[0].startswith(VERDICT_STARTS[standing.state]):
        return None
    return read[1] if read[1].pr == number else None


def _stands(api: Api, head: str, number: int, base: str | None, tier: int | None) -> bool:
    """Return whether a council's verdict for this pull request stands on ``head``.

    For a run that failed. ``base`` and ``tier`` are the merge base and the tier when
    the run had read them: the verdict must then name them too. When it had not, the
    number decides. False when the status cannot be read either.
    """
    try:
        said = _verdict_for(api.current(head), number)
    except fb.FeedbackError:
        return False
    return said is not None and base in (None, said.base) and tier in (None, said.tier)


def _standing(api: Api, head: str, verdict: Verdict) -> Verdict | None:
    """Return the status on ``head`` before CI posts ``verdict`` there, or None.

    Where a council is needed the read decides whether a verdict is kept, so it must
    succeed. Where none is, it only saves posting the same pass twice: a failed read
    is no status.

    Raises:
        FeedbackError: ``verdict`` is pending and the statuses cannot be read.

    """
    try:
        return api.current(head)
    except fb.FeedbackError:
        if verdict.state == "pending":
            raise
        return None


def _plan(found: Rules, change: Change) -> Plan:
    """Return the roles ``change`` summons under the rules ``found``.

    A change that is not complete cannot be given a tier by its files. It is judged as
    the strictest tier that needs a council (tier 1 where none does), with every
    reviewer a card of any tier that needs one names: never lighter than the files
    would be.
    """
    if not change.complete:
        return plan_unlisted(found.cards, found.config.council.require_status)
    paths = project_paths(list(change.paths), found.below)[1]
    return plan(found.cards, paths, pr_tier(paths, found.config.tiers))


def default_rules(api: Api, root: Path, *, fallback: bool) -> Rules:
    """Return the rules at the default branch's tip, read as git objects in ``root``'s clone.

    The tip is the commit GitHub names in this run, never a local ref. With ``fallback``
    (CI's own status), a clone that lacks the tip may use its checkout when GitHub says
    that commit is behind the tip and no rule file changed between them: the rules are
    then the tip's. The checkout is resolved once: the commit compared is the one read.

    Raises:
        FeedbackError: GitHub could not be read, or its reply could not be judged.
        CouncilError: the tip is not in this clone and the checkout may not stand in
            for it, git failed, or the rules there cannot be read. Never answered with
            working files or an older commit's rules.

    """
    tip = api.default_tip()
    again = "re-run the job, or fetch the default branch (git fetch) and run it again"
    try:
        try:
            git(root, "rev-parse", "--git-dir")
        except subprocess.CalledProcessError:
            raise CouncilError(f"{root} is not a git repository: {POST_HINTS.no_repo}") from None
        try:
            git(root, "--no-replace-objects", "cat-file", "-e", f"{tip}^{{commit}}")
            here = ""
        except subprocess.CalledProcessError:
            if not fallback:
                raise CouncilError(
                    f"the default branch's tip ({tip[:12]}) is not in this clone: "
                    "git fetch, then run it again"
                ) from None
            here = git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
        if not here:
            return rules_at(
                root, tip, name="the default branch's tip", hints=POST_HINTS, exact=True
            )
        changed = api.behind(here, tip) if FULL_ID.fullmatch(here) else None
        if changed is None:
            raise CouncilError(
                f"this checkout ({here[:12]}) is not behind the default branch's tip "
                f"({tip[:12]}): {again}"
            )
        name = f"this checkout, behind the default branch's tip ({tip[:12]}) with the same rules"
        rules = rules_at(root, here, name=name, hints=POST_HINTS, exact=True)
    except (subprocess.CalledProcessError, OSError) as error:
        raise CouncilError(f"git could not read this clone ({type(error).__name__})") from None
    if rules.edited_by(project_paths(changed, rules.below)[0]):
        raise CouncilError(f"the default branch's rules changed during this run: {again}")
    return rules


def publish(
    api: Api,
    number: int,
    rules: Callable[[], Rules],
    report: Report | None,
    run_url: str = "",
    outputs: str = "",
) -> Verdict | None:
    """Judge pull request ``number``'s head and post the Council review status on it.

    Returns None, and posts nothing, for a fork's pull request whose head is also the head
    of a branch in this repository (:mod:`devloop.review.status_guard`); that holds for a
    maintainer's report too. The pull request is read once, and its files by the two
    commits of that read: the commit judged is the one posted on, and the files are its.
    A change GitHub cannot list whole is judged as the strictest tier (:func:`_plan`).

    Every pending, pass and verdict posted here ends with what was judged: this number,
    the merge base and the tier. With no ``report`` (CI), where the head's tier needs a
    council, a council's
    verdict for exactly that change already on the head is kept and nothing is posted;
    any other success or failure is judged again, with a notice on the run unless it
    was CI's own. Where the tier
    needs no council, CI posts its "not required" pass whatever stands. CI posts nothing
    when the head already says what it would post. A verdict posted while CI runs can be
    overwritten with pending: post it again.

    ``outputs`` is ``$GITHUB_OUTPUT``. The workflow is told the head (``sha``) as soon as
    it is known, and then what was done (``result``): ``posted``, ``kept``, ``not-due``
    or ``could-not-check``. It passes on that word, never on an exit code alone.

    ``rules`` reads the rules that judge. It is called once the head is known and due,
    so a status that is not due costs no read, and rules that cannot be read are reported
    on the head like a change that cannot be read. Its rules line is printed.

    Raises:
        FeedbackError, CouncilError, ReportError: GitHub or the rules could not be read,
            a reply could not be judged, or what was judged cannot be written in a status.
            Before the head is known nothing is posted. After it,
            CI posts a failure that says
            the head could not be checked, unless a council's verdict for this pull
            request stands on the head (and for this merge base and tier, when they
            were read), which is left as it is; a maintainer's post writes nothing. The
            run fails either way.

    """
    pull = api.pull(number)
    head = pull.head.sha
    write_outputs(outputs, sha=head)
    if not pull.head.due:
        print(guard.notice(CONTEXT, number, head))
        write_outputs(outputs, result="not-due")
        return None
    base: str | None = None
    tier: int | None = None
    try:
        change = api.change(pull)
        base = change.merge_base
        found = rules()
        print(found.source)
        chosen = _plan(found, change)
        tier = chosen.tier
        judged = Binding(number, base, tier)
        required = found.config.council.require_status
        verdict = judge(report, head, chosen, required, pr=number, base=base)
        if UNNAMED in verdict.description:  # only where the status says it too
            print(NO_BASE.format(base=base[:12]))
        if not change.complete:
            print(TOO_LARGE.format(tier=chosen.tier, reviewers=", ".join(chosen.reviewers)))
            if report is None and verdict.state == "pending":
                verdict = Verdict("pending", f"no council report for {head[:7]}: {UNLISTED}")
        full = verdict.description
        verdict = bind(verdict, judged)
        if not verdict.description.startswith(full):  # cut to fit: the log has it whole
            print(f"In full: {full}")
        standing = _standing(api, head, verdict) if report is None else None
    except (fb.FeedbackError, CouncilError, ReportError):
        if report is None:  # CI's status must say something on every head it was asked about
            if not _stands(api, head, number, base, tier):  # a verdict is not replaced
                api.post(head, Verdict("failure", COULD_NOT_CHECK), run_url)
            write_outputs(outputs, result="could-not-check")
        raise
    if standing is not None and verdict.state == "pending":
        if _verdict_for(standing, number) == judged:
            write_outputs(outputs, result="kept")
            return Verdict(standing.state, "kept the verdict already on this head")
        # What it says is not echoed: anyone may have written it.
        if standing.state in VERDICT_STARTS and not any(w in standing.description for w in OWN):
            said = JUDGED_AGAIN.format(
                state=standing.state, pr=number, base=judged.base[:12], tier=judged.tier
            )
            print(job_log.notice(CONTEXT, said))
    if standing == verdict:
        print("Nothing posted: the head already says this")
        write_outputs(outputs, result="kept")
        return verdict
    api.post(head, verdict, run_url)
    write_outputs(outputs, result="posted")
    return verdict


def _gh(*args: str) -> str:
    """Return the GitHub CLI's output for ``args``, or an empty string."""
    try:
        done = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    except OSError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def cli(args: argparse.Namespace, root: Path) -> int:
    """Run ``devloop council report --post``: 0 success, 1 pending or failure, 2 not judged.

    2 covers every run that could not judge: missing settings, an unreadable report, a
    GitHub read that failed, or a status that could not be posted (after a failed read
    CI leaves a failure on the head that says so, or the verdict that stood; a
    maintainer's post leaves nothing). A status that is not due (a fork's pull request
    on a commit a branch here heads) is 0 with a notice: nothing was posted, and nothing
    is wrong. The code alone does not say a status was written: ``publish`` tells the
    workflow that through ``$GITHUB_OUTPUT``.
    """
    if args.pr is None:
        print("devloop council report: --post needs --pr", file=sys.stderr)
        return 2
    token = os.environ.get("GITHUB_TOKEN") or _gh("auth", "token")
    repo = (
        args.repo
        or os.environ.get("GITHUB_REPOSITORY")
        or _gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
    )
    if not token or "/" not in repo:
        print(
            "devloop council report: needs GITHUB_TOKEN (or gh signed in) and the "
            "repository (--repo owner/name)",
            file=sys.stderr,
        )
        return 2
    try:
        report = parse_report(args.report.read_text(encoding="utf-8")) if args.report else None
        outputs = os.environ.get("GITHUB_OUTPUT", "")
        api = Api(token, repo)
        # Only CI's own status may rest on a checkout behind the tip; a report's never.
        fallback = os.environ.get("GITHUB_ACTIONS") == "true" and report is None
        rules = partial(default_rules, api, root, fallback=fallback)
        verdict = publish(api, args.pr, rules, report, args.run_url, outputs)
    except (ReportError, OSError, UnicodeDecodeError) as error:
        print(f"devloop council report: {error}", file=sys.stderr)
        return 2
    except (fb.FeedbackError, CouncilError) as error:  # a failed read fails the run: seen
        print(f"devloop council report: could not check: {error}")
        return 2
    if verdict is None:  # not due: publish said why
        return 0
    print(f"Council review on #{args.pr}: {verdict.state}: {verdict.description}")
    return 0 if verdict.state == "success" else 1
