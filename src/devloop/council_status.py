"""Post the ``Council review`` commit status on a pull request's head.

Two writers keep it current (decision 0003: not judged is never a pass):

- **CI** (``council.yml``, on every push) posts without a report: pending while the
  head's tier needs a council, or success where none is required. Where a council is
  needed, it leaves in place a success or failure already on that head that reads as a
  verdict, and judges again a status that says it is not one: its own "not required"
  pass, and a failure that says the head could not be checked.
- **A maintainer** posts a council report's verdict (``--report``) after the
  ``council-review`` skill ran, whatever stands on the head.

The head and the changed files are read from GitHub, never from a local checkout. A
change that cannot be read (a failed read, an empty or malformed list) is not judged,
and the run fails. CI then writes a failure on the head that says so, unless it can read
that a verdict stands there, which it leaves; a maintainer's post writes nothing. With no head there
is no commit to write on, and nothing is posted.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from devloop.config import Config
from devloop.council import RoleCard, plan
from devloop.council_report import (
    NOT_REQUIRED,
    Report,
    ReportError,
    Verdict,
    judge,
    parse_report,
)
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
from devloop.review.github import GITHUB_API, Http, Reply, http
from devloop.review.labels import write_outputs
from devloop.review.run import pr_tier

CONTEXT = "Council review"
#: GitHub lists at most 3000 files of a pull request; a longer list is cut short.
MAX_FILES = 3000
#: The states a verdict has; CI leaves one in place on the same head.
VERDICT_STATES = ("success", "failure")
#: CI's failure for a head it could not check. Not a verdict: the next run judges again.
COULD_NOT_CHECK = "Council review could not check this head; see the run"
#: Words in a status that say it is not a council's verdict: CI's own pass, CI's own
#: failure above, and the failure ``council.yml`` writes for a run that broke
#: ("Council review could not run; re-run the job").
NOT_A_VERDICT = (NOT_REQUIRED, "could not")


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

    def head(self, number: int) -> guard.Head:
        """Return the pull request's current head commit and whether its status is due."""
        return guard.read_head(self.repo, number, self.token, send=self.send, sleep=self.sleep)

    def files(self, number: int) -> list[str]:
        """Return every file the pull request changes, over every page.

        Raises:
            FeedbackError: the list cannot be read, has more pages than GitHub's limit
                fills, is cut short at GitHub's limit, is
                empty, or has a record with no file name or with an earlier name that is
                not text: the change is not judged.

        """
        url: str | None = f"{GITHUB_API}/repos/{self.repo}/pulls/{number}/files?per_page=100"
        found: list[str] = []
        listed = 0  # GitHub's limit counts its entries, not the paths a rename adds
        pages = MAX_FILES // 100 + 1  # the limit's pages, and one to see that it ended
        while url:
            if not pages:
                raise fb.TooLong(
                    f"the pull request has more than {MAX_FILES // 100 + 1} pages of files"
                )
            pages -= 1
            reply = self._get(url)
            if not isinstance(reply.data, list):
                raise fb.FeedbackError("GitHub's list of the pull request's files is not a list")
            listed += len(reply.data)
            for item in reply.data:
                name = item.get("filename") if isinstance(item, dict) else None
                if not isinstance(name, str) or not name:
                    raise fb.FeedbackError(
                        "GitHub's list of the pull request's files has a record with no file name"
                    )
                # A rename counts where it came from too, so moving code never lowers a tier.
                found.append(name)
                previous = item.get("previous_filename")  # absent, null or "" : not moved
                if previous not in (None, "") and not isinstance(previous, str):
                    raise fb.FeedbackError(
                        "GitHub's list of the pull request's files has a record whose "
                        "earlier name is not text"
                    )
                if previous:
                    found.append(previous)
            url = reply.next_url
        if listed >= MAX_FILES:
            raise fb.FeedbackError(f"the pull request lists {listed} files, GitHub's limit")
        if not found:  # no file is tier 2, which passes where only tier 1 needs a council
            raise fb.FeedbackError("the pull request lists no changed file")
        return found

    def current(self, sha: str) -> Verdict | None:
        """Return the head's newest Council review status, or None.

        Raises:
            FeedbackError: the statuses cannot be read, the reply is not a list of
                them, or that status has no state.

        """
        data = self._get(f"{GITHUB_API}/repos/{self.repo}/commits/{sha}/status?per_page=100").data
        statuses = data.get("statuses") if isinstance(data, dict) else None
        if not isinstance(statuses, list):  # read as "no status", a verdict would be lost
            raise fb.FeedbackError("GitHub's reply for the head's statuses is not a list")
        found = next(
            (s for s in statuses if isinstance(s, dict) and s.get("context") == CONTEXT), None
        )
        if found is None:
            return None
        if not isinstance(found.get("state"), str):
            raise fb.FeedbackError("GitHub's Council review status has no state")
        return Verdict(found["state"], str(found.get("description") or ""))

    def post(self, sha: str, verdict: Verdict, url: str) -> None:
        """Post ``verdict`` as the Council review status on ``sha``."""
        body = {"state": verdict.state, "context": CONTEXT, "description": verdict.description}
        if url:
            body["target_url"] = url
        fb.post_status(self.repo, sha, body, self.token, send=self.send, sleep=self.sleep)


def _is_verdict(standing: Verdict | None) -> bool:
    """Return whether a status on the head reads as a verdict.

    That is a success or failure that does not say it is CI's own (``NOT_A_VERDICT``).
    """
    return (
        standing is not None
        and standing.state in VERDICT_STATES
        and not any(words in standing.description for words in NOT_A_VERDICT)
    )


def _stands(api: Api, head: str) -> bool:
    """Return whether a verdict stands on ``head``; False when that cannot be read either."""
    try:
        return _is_verdict(api.current(head))
    except fb.FeedbackError:
        return False


def publish(
    api: Api,
    number: int,
    cards: Mapping[str, RoleCard],
    config: Config,
    report: Report | None,
    run_url: str = "",
    outputs: str = "",
) -> Verdict | None:
    """Judge pull request ``number``'s head and post the Council review status on it.

    Returns None, and posts nothing, for a fork's pull request whose head is also the head
    of a branch in this repository (:mod:`devloop.review.status_guard`); that holds for a
    maintainer's report too. The head is read once: the commit judged is the one posted on.

    With no ``report`` (CI), where the head's tier needs a council, a success or failure
    already on the head that reads as a verdict is kept and nothing is posted; a status
    that says it is not one (``NOT_A_VERDICT``) is judged again. Where the tier needs no
    council, CI posts its "not required" pass whatever stands. A verdict posted while CI
    runs can be overwritten with pending: post it again.

    ``outputs`` is ``$GITHUB_OUTPUT``. The workflow is told the head (``sha``) as soon as
    it is known, and then what was done (``result``): ``posted``, ``kept``, ``not-due``
    or ``could-not-check``. It passes on that word, never on an exit code alone.

    Raises:
        FeedbackError: GitHub could not be read or its reply could not be judged. Before
            the head is known nothing is posted. After it, CI posts a failure that says
            the head could not be checked, unless a verdict stands on the head, which is
            left as it is; a maintainer's post writes nothing. The run fails either way.

    """
    pull = api.head(number)
    head = pull.sha
    write_outputs(outputs, sha=head)
    if not pull.due:
        print(guard.notice(CONTEXT, number, head))
        write_outputs(outputs, result="not-due")
        return None
    try:
        paths = api.files(number)
        chosen = plan(cards, paths, pr_tier(paths, config.tiers))
        verdict = judge(report, head, chosen, config.council.require_status, pr=number)
        standing = api.current(head) if report is None and verdict.state == "pending" else None
    except fb.FeedbackError:
        if report is None:  # CI's status must say something on every head it was asked about
            if not _stands(api, head):  # a verdict is not replaced by "could not check"
                api.post(head, Verdict("failure", COULD_NOT_CHECK), run_url)
            write_outputs(outputs, result="could-not-check")
        raise
    if standing is not None and _is_verdict(standing):
        write_outputs(outputs, result="kept")
        return Verdict(standing.state, "kept the verdict already on this head")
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


def cli(args: argparse.Namespace, cards: Mapping[str, RoleCard], config: Config) -> int:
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
        verdict = publish(Api(token, repo), args.pr, cards, config, report, args.run_url, outputs)
    except (ReportError, OSError, UnicodeDecodeError) as error:
        print(f"devloop council report: {error}", file=sys.stderr)
        return 2
    except fb.FeedbackError as error:  # a failed read fails the run, so it is seen
        print(f"devloop council report: could not check: {error}")
        return 2
    if verdict is None:  # not due: publish said why
        return 0
    print(f"Council review on #{args.pr}: {verdict.state}: {verdict.description}")
    return 0 if verdict.state == "success" else 1
