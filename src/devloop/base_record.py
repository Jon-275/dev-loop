"""What the ``Base check`` status records, and the GitHub reads it needs.

A head of a pull request has a **record**: the newest base commit that every check on it
was judged against. It rides at the end of the status's description,
``<text> [#<number> tip <40 hex>]``, written and read by one pair of functions
(:func:`write`, :func:`read`).

A status can instead end with a **mark**, ``[#<number> ran <40 hex>]``: a base that a
check ran against on this head and that has not been settled into the record yet (the
comparison failed, or there was no record). A later run settles it.

A status can also end ``[#<number> at <40 hex>]``: a check ran on an event whose base
branch could not be read. The 40 characters are a digest of that event's base commit
and base branch name (:func:`digest`), so only a run that knows both can settle it.

A record or a mark counts only when the workflow account posted it for this pull
request, whatever the status's state (so no other text of this status may end that
way), and both are looked for through every ``Base check`` status on the commit,
newest first: a status posted on top (another pull request on the same commit, another
account, a failure that carries neither) does not erase them.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import quote

from devloop.council_report import DESCRIPTION_LIMIT
from devloop.pull_reader import COMPARE_FILES, STATUS_PAGES, PullReader
from devloop.review import feedback as fb
from devloop.review.github import GITHUB_API
from devloop.review.model import BOT_LOGIN

CONTEXT = "Base check"
#: A commit as a record names it. GitHub's commit ids are 40 hex characters.
COMMIT = re.compile(r"[0-9a-f]{40}")
#: The tip a record names when checks on a head ran against bases that do not follow
#: one another: no base contains it, so only a new head passes.
NONE = "0" * 40
_TAIL = re.compile(
    r"(?P<text>.+) \[#(?P<pr>[1-9][0-9]*) (?P<kind>tip|ran|at) (?P<tip>[0-9a-f]{40})\]"
)


#: A branch name devloop will ask GitHub about: what git itself allows in a branch's
#: name, and no more than 255 bytes. Checked before the name is put, percent-encoded,
#: in a URL.
_BAD_REF = re.compile(
    r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|^/|/$|^\.|/\.|\.$|\.lock$|\.lock/|^@$|^-|^HEAD$"
)
#: What GitHub says, with a 404, when a repository it can read has no such branch. A 404
#: with other words is a repository or a token it could not read: a failed read.
_NO_BRANCH = "Branch not found"


def ref_ok(ref: object) -> bool:
    """Return whether ``ref`` is a branch name as git allows one, in UTF-8."""
    if not isinstance(ref, str):
        return False
    try:
        size = len(ref.encode())
    except UnicodeError:  # stray bytes from the environment: not a name to ask about
        return False
    return 0 < size <= 255 and not _BAD_REF.search(ref)


def digest(base: str, ref: str) -> str:
    """Return what an ``at`` mark names: an event's base commit and base branch, as 40 hex.

    The branch name itself is never written in a status: its author chose it. The
    digest tells two pairs apart only when ``base`` is a commit id and ``ref`` passes
    :func:`ref_ok` (neither then holds a line break): the caller checks both.
    """
    return hashlib.sha256(f"{base}\n{ref}".encode()).hexdigest()[:40]


@dataclass(frozen=True)
class Record:
    """What a ``Base check`` status ends with: the pull request and a base commit.

    ``kind`` is ``tip`` for the record itself and ``ran`` for a mark of a base commit.
    For an ``at`` mark, ``tip`` is not a commit but a :func:`digest`.
    """

    pr: int
    tip: str
    kind: str = "tip"


def write(text: str, record: Record) -> str:
    """Return a status description: ``text`` cut to fit, then ``record``.

    Raises:
        FeedbackError: the result would not read back (:func:`read`) as this text and
            record within the limit.

    """
    tail = f" [#{record.pr} {record.kind} {record.tip}]"
    room = DESCRIPTION_LIMIT - len(tail)
    if len(text) > room:
        text = text[: room - 1] + "…"
    said = text + tail
    if len(said) > DESCRIPTION_LIMIT or read(said) != (text, record):
        raise fb.FeedbackError("the base judged cannot be written in a status description")
    return said


def read(description: str) -> tuple[str, Record] | None:
    """Return a description's text and its record or mark, or None when it has none.

    None unless the whole description is one line of text and then one record or mark
    as :func:`write` writes it.
    """
    found = _TAIL.fullmatch(description)
    if found is None:
        return None
    return found["text"], Record(int(found["pr"]), found["tip"], found["kind"])


@dataclass(frozen=True)
class Posted:
    """A status as GitHub lists it on a commit: its state, its text and who posted it."""

    state: str
    description: str
    creator: str


@dataclass(frozen=True)
class Compared:
    """One comparison of two commits: what ``new`` has that ``old`` lacks."""

    ahead: int
    merge_base: str
    #: The files between the merge base and ``new`` (a moved file at both names), or
    #: None when the list may be cut short.
    files: tuple[str, ...] | None


@dataclass
class Api(PullReader):
    """The GitHub calls the base check needs, on top of the shared reads."""

    def standing(
        self, sha: str, number: int
    ) -> tuple[Posted | None, Record | None, tuple[Record, ...]]:
        """Return the newest ``Base check`` on ``sha``, ``number``'s record and its marks.

        The record is that of the newest such status the workflow account posted that
        reads as a record for this pull request, wherever it is in the list. The marks
        are that account's marks for this pull request that are newer than the record,
        oldest first: what has not been settled into it. The list is
        every status on the commit, newest first, which names each poster.

        Raises:
            FeedbackError: the list cannot be read, is not a list of statuses, or does
                not end within ``STATUS_PAGES`` pages with no record found: read as
                "no record", one would be lost.

        """
        top: Posted | None = None
        marks: list[Record] = []
        url: str | None = f"{GITHUB_API}/repos/{self.repo}/commits/{sha}/statuses?per_page=100"
        for _ in range(STATUS_PAGES):
            if url is None:
                return top, None, tuple(reversed(marks))
            reply = self._get(url)
            if not isinstance(reply.data, list):
                raise fb.FeedbackError("GitHub's reply for the head's statuses is not a list")
            for found in reply.data:
                if not isinstance(found, dict) or found.get("context") != CONTEXT:
                    continue
                state, by = found.get("state"), found.get("creator")
                login = by.get("login") if isinstance(by, dict) else None
                if not isinstance(state, str):
                    raise fb.FeedbackError("GitHub's Base check status has no state")
                said = Posted(
                    state,
                    str(found.get("description") or ""),
                    login if isinstance(login, str) else "",
                )
                top = top or said
                ours = read(said.description) if said.creator == BOT_LOGIN else None
                if ours is None or ours[1].pr != number:
                    continue
                if ours[1].kind == "tip":
                    return top, ours[1], tuple(reversed(marks))
                marks.append(ours[1])
            url = reply.next_url
        if url is not None:
            raise fb.TooLong(f"the head has more than {STATUS_PAGES} pages of statuses")
        return top, None, tuple(reversed(marks))

    def tip(self, ref: str) -> str | None:
        """Return the commit branch ``ref`` is at now, or None when there is no such branch.

        None only when GitHub says so in its own words; any other 404 is a failed read.

        Raises:
            FeedbackError: the name is not a branch name, the branch cannot be read, or
                the reply is for another branch (a renamed one) or names no commit.

        """
        if not ref_ok(ref):
            raise fb.FeedbackError("the base branch's name is not one git allows")
        url = f"{GITHUB_API}/repos/{self.repo}/branches/{quote(ref, safe='')}"
        try:
            data = self._get(url).data
        except fb.FeedbackError as error:
            if error.status == 404 and error.said == _NO_BRANCH:
                return None
            raise
        commit = data.get("commit") if isinstance(data, dict) else None
        sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(data, dict) or data.get("name") != ref:
            raise fb.FeedbackError("GitHub's reply is not for the base branch that was asked")
        if not isinstance(sha, str) or not COMMIT.fullmatch(sha):
            raise fb.FeedbackError("GitHub's reply for the base branch names no commit")
        return sha

    def compare(self, old: str, new: str) -> Compared:
        """Return GitHub's comparison of two commits.

        Raises:
            FeedbackError: it cannot be read, or is not of the shape GitHub documents.

        """
        url = f"{GITHUB_API}/repos/{self.repo}/compare/{old}...{new}?per_page=1&page=1"
        data = self._get(url).data
        wrong = fb.FeedbackError("GitHub's comparison of two commits cannot be read")
        if not isinstance(data, dict):
            raise wrong
        ahead, files = data.get("ahead_by"), data.get("files")
        merged = data.get("merge_base_commit")
        fork = merged.get("sha") if isinstance(merged, dict) else None
        if type(ahead) is not int or not isinstance(files, list):
            raise wrong
        if not isinstance(fork, str) or not COMMIT.fullmatch(fork):
            raise wrong
        names: list[str] = []
        for item in files:
            name = item.get("filename") if isinstance(item, dict) else None
            earlier = item.get("previous_filename") if isinstance(item, dict) else None
            if not isinstance(name, str) or not name or not isinstance(earlier, str | None):
                raise wrong
            names += [name, earlier] if earlier else [name]
        return Compared(ahead, fork, tuple(names) if len(files) < COMPARE_FILES else None)

    def post(self, sha: str, state: str, description: str, url: str) -> None:
        """Post the Base check status on ``sha``."""
        body = {"state": state, "context": CONTEXT, "description": description}
        if url:
            body["target_url"] = url
        fb.post_status(self.repo, sha, body, self.token, send=self.send, budget=self.budget.work)
