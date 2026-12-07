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
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from devloop import job_log
from devloop.council import (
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
    read_report,
    require_base,
)
from devloop.git import FULL_ID, git
from devloop.github_client import GITHUB_API
from devloop.pull_reader import COMPARE_FILES, Change, PullReader
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
from devloop.review.labels import write_outputs
from devloop.review.run import pr_tier

CONTEXT = "Council review"
#: Seconds one gh lookup may take: ``gh auth token`` can wait on a keyring prompt.
GH_TIMEOUT = 30.0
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
#: The notice for a verdict an older devloop posted from a report that named no base.
JUDGED_AGAIN_UNNAMED = (
    "The {state} that stood on this head was posted from a report that named no `base`, "
    "so it is no council's verdict for this change (decision 0034) and was judged again. "
    "Write a report that names the merge base the council read (council-review skill, "
    "Report) and post it"
)
#: Words of CI's own statuses, which need no such notice when they are judged again.
OWN = (NOT_REQUIRED, "could not")
TOO_LARGE = (
    "GitHub did not list every file of this change (it changes 300 files or more, or the "
    "comparison lists another number of files or commits than the pull request reports): "
    "judged as tier {tier}, to be reviewed by: {reviewers}. Split a large pull request; "
    "re-run this job for a small one"
)


@dataclass
class Api(PullReader):
    """The GitHub calls the council's status needs, on top of the shared reads."""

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

        Raises:
            FeedbackError: as :meth:`PullReader.status`: read as "no status", a verdict
                would be lost.

        """
        found = self.status(sha, CONTEXT)
        return Verdict(found.state, found.description) if found is not None else None

    def post(
        self, sha: str, verdict: Verdict, url: str, keep: Callable[[Verdict], bool] | None = None
    ) -> str:
        """Post ``verdict`` as the Council review status on ``sha``; return what was done.

        With ``keep`` (CI's posts), a post whose reply was lost is not sent again blind:
        the head's status is read first (decision 0012). It is not sent again when the
        head shows it (``posted``) or a verdict ``keep`` says stands (``kept``). Without
        ``keep`` (a maintainer's report) it is sent again, so the verdict ends on top.

        Raises:
            FeedbackError: the post failed, or the head could not be read before sending
                it again; nothing more is sent.

        """
        body = {"state": verdict.state, "context": CONTEXT, "description": verdict.description}
        if url:
            body["target_url"] = url

        def look() -> str | None:
            """Return what the head shows instead of this post, or None to send it again."""
            now = self.current(sha)
            if now == verdict:
                return "posted"
            return "kept" if keep is not None and now is not None and keep(now) else None

        return fb.post_status(
            self.repo,
            sha,
            body,
            self.token,
            send=self.send,
            budget=self.budget.work,
            look=None if keep is None else look,
        )


def _verdict_for(standing: Verdict | None, number: int) -> Binding | None:
    """Return what a council's verdict for pull request ``number`` says it judged, or None.

    None unless ``standing`` is a success that starts "safe:" or a failure that starts
    "not safe:" and ends with a binding that names this pull request. One an older devloop
    posted from a report that named no base ("safe: base not named, ...") is None too: such
    a report cannot be posted now (decision 0034), so its status is judged again.
    """
    if standing is None or standing.state not in VERDICT_STARTS:
        return None
    read = bound(standing.description)
    start = VERDICT_STARTS[standing.state]
    if read is None or not read[0].startswith(start) or read[0].startswith(start + UNNAMED):
        return None
    return read[1] if read[1].pr == number else None


def _stands(
    api: Api, head: str, number: int, base: str | None, tier: int | None, ours: Verdict | None
) -> bool:
    """Return whether a council's verdict for this pull request stands on ``head``.

    For a run that failed. ``base`` and ``tier`` are the merge base and the tier when
    the run had read them: the verdict must then name them too. When it had not, the
    number decides. ``ours``, the verdict the run was posting, stands when the head shows
    it: the post landed. False when the status cannot be read either.
    """
    try:
        now = api.current(head)
    except fb.FeedbackError:
        return False
    return (now is not None and now == ours) or covers(now, number, base, tier)


def covers(standing: Verdict | None, number: int, base: str | None, tier: int | None) -> bool:
    """Return whether ``standing`` is a council's verdict for this change (:func:`_stands`).

    ``devloop run`` reads a verdict another account posted with it too.
    """
    said = _verdict_for(standing, number)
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
    when the head already says what it would post. CI's post is not sent again blind:
    after a lost reply it reads the head first, and keeps a verdict it would have kept
    (:meth:`Api.post`). A verdict posted while CI runs can still be overwritten with
    pending: post it again.

    ``outputs`` is ``$GITHUB_OUTPUT``. The workflow is told the head (``sha``) as soon as
    it is known, and then what was done (``result``): ``posted``, ``kept``, ``not-due``
    or ``could-not-check``. It passes on that word, never on an exit code alone.

    ``rules`` reads the rules that judge. It is called once the head is known and due,
    so a status that is not due costs no read, and rules that cannot be read are reported
    on the head like a change that cannot be read. Its rules line is printed.

    A ``report`` that names no ``base`` is refused before anything is read or posted,
    whatever the tier (decision 0034).

    Raises:
        FeedbackError, CouncilError, ReportError: the report names no base, GitHub or the
            rules could not be read,
            a reply could not be judged, or what was judged cannot be written in a status.
            Before the head is known nothing is posted. After it,
            CI posts a failure that says
            the head could not be checked, unless a council's verdict for this pull
            request stands on the head (and for this merge base and tier, when they
            were read), which is left as it is; a maintainer's post writes nothing. The
            run fails either way.

    """
    if report is not None:  # before anything is read: it cannot be posted (decision 0034)
        require_base(report)
    pull = api.pull(number)
    head = pull.head.sha
    write_outputs(outputs, sha=head)
    if not pull.head.due:
        print(guard.notice(CONTEXT, number, head))
        write_outputs(outputs, result="not-due")
        return None
    base: str | None = None
    tier: int | None = None

    def could_not_check(ours: Verdict | None = None) -> None:
        """Post, from the reserve, that CI could not check, unless a verdict stands."""
        if report is None:  # CI's status must say something on every head it was asked about
            last = api.closing()  # the reserve: tried even when the work used up its time
            if not _stands(last, head, number, base, tier, ours):  # a verdict is not replaced
                covered = partial(covers, number=number, base=base, tier=tier)
                last.post(head, Verdict("failure", COULD_NOT_CHECK), run_url, keep=covered)
            write_outputs(outputs, result="could-not-check")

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
        could_not_check()
        raise
    if standing is not None and verdict.state == "pending":
        if _verdict_for(standing, number) == judged:
            write_outputs(outputs, result="kept")
            return Verdict(standing.state, "kept the verdict already on this head")
        # What it says is not echoed: anyone may have written it.
        if standing.state in VERDICT_STARTS and not any(w in standing.description for w in OWN):
            start = VERDICT_STARTS[standing.state] + UNNAMED
            if standing.description.startswith(start):
                said = JUDGED_AGAIN_UNNAMED.format(state=standing.state)
            else:
                said = JUDGED_AGAIN.format(
                    state=standing.state, pr=number, base=judged.base[:12], tier=judged.tier
                )
            print(job_log.notice(CONTEXT, said))
    if standing == verdict:
        print("Nothing posted: the head already says this")
        write_outputs(outputs, result="kept")
        return verdict
    if report is not None:  # a maintainer's post is sent again blind: it ends on top
        api.post(head, verdict, run_url)
        write_outputs(outputs, result="posted")
        return verdict
    kept: list[Verdict] = []

    def keep(now: Verdict) -> bool:
        """Return whether ``now``, read before a repeat, is a verdict CI keeps (as above)."""
        stands = verdict.state == "pending" and _verdict_for(now, number) == judged
        if stands:
            kept.append(now)
        return stands

    try:  # a post that fails, or whose reply is lost, is reported too
        done = api.post(head, verdict, run_url, keep=keep)
    except fb.FeedbackError:
        could_not_check(verdict)
        raise
    write_outputs(outputs, result=done)
    if kept:
        return Verdict(kept[0].state, "kept the verdict already on this head")
    return verdict


class GhUnanswered(Exception):
    """A gh lookup did not answer within ``GH_TIMEOUT``."""


def _gh(*args: str) -> str:
    """Return the GitHub CLI's output for ``args``; empty when gh is missing or failed.

    Empty means "no token" or "no repository", which the caller reports with its remedy
    (exit 2). A lookup that does not end in time is ``GhUnanswered``, named by its first
    two words only: what it printed (part of a token) is never shown.
    """
    try:
        done = subprocess.run(
            ["gh", *args], capture_output=True, text=True, check=False, timeout=GH_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        raise GhUnanswered(
            f"gh {' '.join(args[:2])} did not answer within {GH_TIMEOUT:g}s"
        ) from None
    except OSError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def cli(args: argparse.Namespace, root: Path) -> int:
    """Run ``devloop council report --post``: 0 success, 1 pending or failure, 2 not judged.

    2 covers every run that could not judge: missing settings, an unreadable report or
    one that names no ``base`` (refused before GitHub is asked anything), a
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
    try:  # first: a report that cannot be posted is refused before GitHub is asked anything
        proof = "required" if getattr(args, "require_proof", False) else None
        report = read_report(args.report, proof) if args.report else None  # the one posted
        if report is not None:
            require_base(report)
    except (ReportError, OSError, UnicodeDecodeError) as error:
        print(f"devloop council report: {error}", file=sys.stderr)
        return 2
    try:
        token = os.environ.get("GITHUB_TOKEN") or _gh("auth", "token")
        repo = (
            args.repo
            or os.environ.get("GITHUB_REPOSITORY")
            or _gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner")
        )
    except GhUnanswered as error:
        print(f"devloop council report: {error}", file=sys.stderr)
        return 2
    if not token or "/" not in repo:
        print(
            "devloop council report: needs GITHUB_TOKEN (or gh signed in) and the "
            "repository (--repo owner/name)",
            file=sys.stderr,
        )
        return 2
    try:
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
