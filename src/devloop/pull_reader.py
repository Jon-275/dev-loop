"""Read a pull request as GitHub has it now: its head, its change and a status on it.

For a check that judges a pull request from GitHub and never from a checkout, as the
council's status does. One read of the pull request gives the head and
the base, so they describe the same moment; the files are those between that read's two
commits, never a list by number, which is the list of whatever head it has when asked.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Self

from devloop.git import FULL_ID
from devloop.github_client import GITHUB_API, Http, Reply, http
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
from devloop.review.github import JobBudget, job_budget

#: A comparison lists at most 300 files, all on its first page; that many may be cut short.
COMPARE_FILES = 300
#: The pages of a head's statuses that are read, 100 contexts each, before giving up.
STATUS_PAGES = 10


@dataclass(frozen=True)
class Status:
    """One commit status as GitHub's combined list gives it: its state and its text.

    That list does not say who posted a status.
    """

    state: str
    description: str


@dataclass(frozen=True)
class Pull:
    """One read of a pull request: its head, and what GitHub says of its change."""

    number: int
    head: guard.Head
    #: The base branch's commit, the commits the pull request has and the files it
    #: changes, as GitHub gave them: not yet checked (:meth:`PullReader.change` does).
    base: object
    commits: object
    changed_files: object
    #: The base branch's name, as GitHub gave it: author-chosen, not yet checked.
    base_ref: object = None


@dataclass(frozen=True)
class Change:
    """What is judged: the files between a pull request's head and its merge base.

    ``complete`` is False when GitHub could not list every file (too many to compare, or
    a comparison that is not of this pull request's commits): the paths are then not the
    whole change, and the caller must not judge it by them.
    """

    merge_base: str
    paths: tuple[str, ...]
    complete: bool


@dataclass
class PullReader:
    """Reads of one pull request and its head, within the run's one budget.

    Every call shares ``budget.work``. A run that could not check goes on with
    :meth:`closing`, whose calls are paid from the reserve.
    """

    token: str
    repo: str
    send: Http = http
    budget: JobBudget = field(default_factory=job_budget)

    def _get(self, url: str) -> Reply:
        """Return one GET's reply: its JSON and the next page's URL."""
        return fb.request("GET", url, self.token, send=self.send, budget=self.budget.work)

    def closing(self) -> Self:
        """Return this reader for a run that could not check: it spends the reserve."""
        return replace(self, budget=self.budget.closed())

    def pull(self, number: int) -> Pull:
        """Return pull request ``number`` as it is now, and whether a status is due on it.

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
            base.get("ref") if isinstance(base, dict) else None,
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

    def status(self, sha: str, context: str) -> Status | None:
        """Return the newest status named ``context`` on commit ``sha``, or None.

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
                if isinstance(found, dict) and found.get("context") == context:
                    if not isinstance(found.get("state"), str):
                        raise fb.FeedbackError(f"GitHub's {context} status has no state")
                    return Status(found["state"], str(found.get("description") or ""))
            seen, total, url = seen + len(statuses), data.get("total_count"), reply.next_url
        if url is not None:
            raise fb.TooLong(f"the head has more than {STATUS_PAGES} pages of statuses")
        if type(total) is not int or total != seen:
            raise fb.FeedbackError(
                f"GitHub listed {seen} of the head's {total!r} statuses: the list is not whole"
            )
        return None
