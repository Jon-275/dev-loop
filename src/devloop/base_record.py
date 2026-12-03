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
from devloop.github_client import GITHUB_API
from devloop.pull_reader import COMPARE_FILES, STATUS_PAGES, PullReader
from devloop.review import feedback as fb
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
#: The moves in GitHub's activity log of a branch that keep one life going forward.
#: ``push`` is not a force-push: GitHub logs that as ``force_push``.
_FORWARD = ("branch_creation", "push", "pr_merge", "merge_queue_merge", "branch_deletion")
#: The most tips a deleted branch's life may have for its last tip to be checked.
_MOST_TIPS = 30


def ref_ok(ref: object) -> bool:
    """Return whether ``ref`` is a branch name as git allows one, in UTF-8."""
    if not isinstance(ref, str):
        return False
    try:
        size = len(ref.encode())
    except UnicodeError:  # stray bytes from the environment: not a name to ask about
        return False
    return 0 < size <= 255 and not _BAD_REF.search(ref)


def digest(base: str, ref: str, *, gone: bool = False) -> str:
    """Return what an ``at`` mark names: an event's base commit and base branch, as 40 hex.

    The branch name itself is never written in a status: its author chose it. The
    digest tells two pairs apart only when ``base`` is a commit id and ``ref`` passes
    :func:`ref_ok` (neither then holds a line break): the caller checks both.

    ``gone``: a run read that branch as gone and its log proved nothing yet. That mark
    has a digest of its own, which no pull request's base and branch give, so only a
    run of that event settles it, and from the log, never from a branch of that name
    made again.
    """
    tail = "\ngone" if gone else ""
    return hashlib.sha256(f"{base}\n{ref}{tail}".encode()).hexdigest()[:40]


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

    def last_tip(self, ref: str, base: str) -> str | None:
        """Return the tip branch ``ref`` had when it was deleted, when GitHub's log proves it.

        Read from the repository's activity log for exactly ``refs/heads/<ref>``. The
        tip is the deletion's ``before``, and only when the log shows one life of the
        branch: one creation, one deletion, no force-push, every other move linking the
        previous one's ``after`` to its ``before``, ``base`` one of its tips, and the
        last tip containing every tip. Any tests that merged into the branch while it
        lived merged into a commit that tip contains. None when the log does not show
        that (two lives, a force-push, a creation older than the log, a log too long):
        the branch is then a base nothing contains.

        Trusted: that GitHub's log lists every move of the branch.

        Raises:
            FeedbackError: the log cannot be read, is not of the shape GitHub
                documents, is for another branch, or does not show the deletion or a
                move before it (it may lag behind the branch read): a re-run of the
                job reads it again.

        """
        if not ref_ok(ref):
            raise fb.FeedbackError("the base branch's name is not one git allows")
        full = f"refs/heads/{ref}"
        url: str | None = (
            f"{GITHUB_API}/repos/{self.repo}/activity?ref={quote(full, safe='')}&per_page=100"
        )
        moves: list[tuple[str, str, str]] = []
        wrong = fb.FeedbackError("GitHub's activity log for the base branch cannot be read")
        for _ in range(STATUS_PAGES):
            if url is None:
                break
            reply = self._get(url)
            if not isinstance(reply.data, list):
                raise wrong
            for item in reply.data:
                if not isinstance(item, dict) or item.get("ref") != full:
                    raise wrong
                kind, was, now = item.get("activity_type"), item.get("before"), item.get("after")
                if (
                    not isinstance(kind, str)
                    or not isinstance(was, str)
                    or not isinstance(now, str)
                ):
                    raise wrong
                if not COMMIT.fullmatch(was) or not COMMIT.fullmatch(now):
                    raise wrong
                moves.append((kind, was, now))
            url = reply.next_url
        if url is not None:
            return None  # longer than devloop reads: not proven
        kinds = [kind for kind, _, _ in moves]
        if "branch_deletion" not in kinds:
            raise fb.FeedbackError(
                "GitHub's activity log does not show the base branch deleted yet"
            )
        if kinds.count("branch_deletion") != 1 or kinds.count("branch_creation") != 1:
            return None
        if any(kind not in _FORWARD for kind in kinds):
            return None  # a force-push, or a move devloop does not know
        tips = self._chain(moves)
        if tips is None or base not in tips or len(set(tips)) > _MOST_TIPS:
            return None
        last = tips[-1]
        for tip in dict.fromkeys(tips):
            if tip != last and self.compare(last, tip).ahead != 0:
                return None  # a "push" that did not move forward
        return last

    @staticmethod
    def _chain(moves: list[tuple[str, str, str]]) -> list[str] | None:
        """Return a branch's tips in order, from its creation to its deletion, or None.

        The moves are linked by commit, not by the log's order: each move's ``before``
        is the tip the one before it left. None when they do not make one chain that
        uses every move.

        Raises:
            FeedbackError: no listed move starts where the chain has got to: a move the
                log does not show yet.

        """
        left = [move for move in moves if move[0] != "branch_creation"]
        tips = [move[2] for move in moves if move[0] == "branch_creation"][:1]
        while left and tips:
            found = [move for move in left if move[1] == tips[-1]]
            if not found:  # a move not listed yet: the log may lag behind the branch
                raise fb.FeedbackError("GitHub's activity log does not show every move yet")
            if len(found) != 1:
                return None
            left.remove(found[0])
            if found[0][0] == "branch_deletion":
                return tips if not left and found[0][2] == NONE else None
            if found[0][2] == NONE:
                return None
            tips.append(found[0][2])
        return None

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
