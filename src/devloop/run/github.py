"""The loop's GitHub side, through the ``gh`` CLI and the owner's own login (decision 0017).

Reads: the task's pull request, the statuses at a head, the review threads. Writes: open
the pull request, merge it at one head, and post the replies a review session left. A
write is never sent twice blind: the loop reads before it writes again, and here a reply
is posted only to a thread that is still open and does not end with that reply already.

A pull request is the task's only when its head branch is ``run/<id>``, its base is the
loop's base and it comes from this repository, not a fork: a forged record cannot point
the loop at another pull request. Only the workflow account's statuses count, the gate's
and the council's. ``gh`` runs in the clone and names its repository each time, so the
folder the loop was started from, or ``gh``'s own choice of remote, never picks another.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from devloop.pr_open import Runner, repo_from_url
from devloop.run.api import Checks, PullRequest, Status, WorldError
from devloop.run.local import branch
from devloop.task_file import Task

#: Runs ``gh`` with these arguments and returns what it printed; raises WorldError.
Gh = Callable[[Sequence[str]], str]
#: The account GitHub Actions posts statuses as: the only author the gate's status counts from.
WORKFLOW_ACCOUNT = "github-actions[bot]"
COUNCIL = "Council review"
_STATES: dict[str, Literal["open", "merged", "closed"]] = {
    "OPEN": "open",
    "MERGED": "merged",
    "CLOSED": "closed",
}
_STATUS: dict[str, Status] = {"success": "success", "failure": "failure", "error": "failure"}
#: The most characters of one reply; a longer acceptance is not posted, a rejection is cut.
REPLY_CAP = 2000
#: What ends a rejected reply cut to :data:`REPLY_CAP`.
CUT = " (cut)"
#: Who may start a thread the loop never resolves: the owner's side decides those.
MAINTAINERS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_LINK = re.compile(r"!?\[[^\]]*\]\([^)]*\)|<[^>]*>|[a-z][a-z0-9+.-]*://\S+|//\S+|www\.\S+", re.I)
THREADS = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    reviewThreads(first: 100) { pageInfo { hasNextPage } nodes { id isResolved
      comments(first: 50) { pageInfo { hasNextPage }
        nodes { body path author { login } authorAssociation } } } } } } }"""
REPLY = """mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { id } } }"""
RESOLVE = """mutation($thread: ID!) { resolveReviewThread(input: {threadId: $thread}) {
  thread { id } } }"""


def gh(args: Sequence[str], cwd: Path | None = None) -> str:
    """Run ``gh`` with ``args`` in ``cwd`` and the owner's own login; return its output."""
    try:
        done = subprocess.run(
            ["gh", *args], capture_output=True, text=True, check=False, timeout=120, cwd=cwd
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorldError(f"gh {args[0]} could not run: {error}") from error
    if done.returncode:
        raise WorldError(f"gh {' '.join(args[:2])} failed: {done.stderr.strip()[:500]}")
    return done.stdout


def _json(text: str, what: str) -> object:
    """Return ``text`` as JSON; what is not JSON is a WorldError, never "nothing"."""
    try:
        return json.loads(text)
    except ValueError as error:
        raise WorldError(f"gh gave {what} that is not JSON") from error


class GitHub:
    """The repository the clone's ``origin`` is, as ``gh`` sees it from ``root``."""

    def __init__(self, base: str, repo: str, run: Gh) -> None:
        """Work towards ``base`` in ``repo`` (``owner/name``); ``run`` runs ``gh``.

        :func:`for_clone` gives ``run`` for a clone: ``gh`` in its folder.
        """
        self.base, self.repo, self.run = base, repo, run
        self.owner, _, self.name = repo.partition("/")

    def find_pr(self, task: Task) -> PullRequest | None:
        """Return the task's pull request: the open one, else the newest merged or closed."""
        fields = "number,state,headRefOid,headRefName,baseRefName,isCrossRepository"
        args = ["pr", "list", "-R", self.repo, "--head", branch(task.id), "--state", "all"]
        args += ["--json", fields]
        found: Any = _json(self.run([*args, "--limit", "100"]), "a pull request list")
        if not isinstance(found, list):
            raise WorldError("gh gave a pull request list that is not a list")
        needed = set(fields.split(","))
        if not all(isinstance(pr, dict) and needed <= set(pr) for pr in found):
            raise WorldError("gh gave a pull request without the fields asked for")
        try:
            mine = [
                PullRequest(int(pr["number"]), _STATES[pr["state"]], str(pr["headRefOid"]))
                for pr in found
                if pr.get("headRefName") == branch(task.id)
                and pr.get("baseRefName") == self.base
                and pr.get("isCrossRepository") is False
            ]
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise WorldError(f"gh gave a pull request that cannot be read: {error!r}") from error
        live = [pr for pr in mine if pr.state == "open"]
        if len(live) > 1:
            numbers = ", ".join(f"#{pr.number}" for pr in live)
            raise WorldError(f"{task.id} has more than one open pull request: {numbers}")
        newest = live or sorted(mine, key=lambda pr: pr.number)[-1:]
        return newest[0] if newest else None

    def open_pr(self, task: Task, head: str) -> None:
        """Open the task's pull request from ``run/<id>`` to the base."""
        body = (
            f"Task `{task.id}` of `.devloop/tasks.json`, opened by `devloop run` at "
            f"{head[:12]}. Its acceptance command passed there, and every local gate:\n\n"
            f"```\n{task.acceptance}\n```\n"
        )
        args = ["pr", "create", "-R", self.repo, "--base", self.base, "--head", branch(task.id)]
        self.run([*args, "--title", task.title, "--body", body])

    def checks(self, pr: PullRequest, head: str, gate: str) -> Checks:
        """Return the gate's and the council's statuses at ``head``: newest first.

        Both count only from the workflow account. A status not there yet, or still
        pending, is ``pending``; ``error`` is ``failure``.
        """
        url = f"repos/{self.repo}/commits/{head}/statuses?per_page=100"
        line = ".[] | [.context, .state, .creator.login] | @tsv"
        listing = self.run(["api", "--paginate", url, "--jq", line])
        rows = [row.split("\t") for row in listing.splitlines()]
        newest: dict[str, Status] = {}
        for row in (r for r in rows if len(r) == 3):
            context, state, author = row
            if context in (gate, COUNCIL) and author != WORKFLOW_ACCOUNT:
                continue
            newest.setdefault(context, _STATUS.get(state, "pending"))
        return Checks(newest.get(gate, "pending"), newest.get(COUNCIL, "pending"))

    def rejected(self, pr: PullRequest) -> bool:
        """Return whether an open thread of ``pr`` holds a reply labelled ``rejected:``.

        Read from GitHub, so a reply the loop posted before a crash still counts.
        """
        try:
            return any(
                str(comment.get("body", "")).startswith("rejected:")
                for thread in self.threads(pr)
                if not thread["isResolved"]
                for comment in thread["comments"]["nodes"]
            )
        except (KeyError, TypeError, AttributeError) as error:
            raise WorldError(f"#{pr.number}'s review threads cannot be read: {error!r}") from error

    def merge(self, pr: PullRequest, head: str) -> None:
        """Merge with a merge commit, only while the pull request's head is ``head``."""
        args = ["pr", "merge", str(pr.number), "-R", self.repo, "--merge"]
        self.run([*args, "--match-head-commit", head])

    def threads(self, pr: PullRequest) -> list[dict[str, Any]]:
        """Return the pull request's review threads, each with its comments."""
        args = ["api", "graphql", "-f", f"query={THREADS}", "-F", f"number={pr.number}"]
        reply: Any = _json(
            self.run([*args, "-f", f"owner={self.owner}", "-f", f"name={self.name}"]), "threads"
        )
        try:
            threads = reply["data"]["repository"]["pullRequest"]["reviewThreads"]
        except (KeyError, TypeError) as error:
            raise WorldError(f"gh gave no review threads for #{pr.number}") from error
        if threads["pageInfo"]["hasNextPage"]:
            raise WorldError(f"#{pr.number} has more than 100 review threads: not judged")
        if any(t["comments"].get("pageInfo", {}).get("hasNextPage") for t in threads["nodes"]):
            raise WorldError(f"#{pr.number} has a thread of more than 50 comments: not judged")
        return list(threads["nodes"])

    def write_threads(self, pr: PullRequest, path: Path) -> frozenset[str]:
        """Write the open threads to ``path`` for a review session; return their ids.

        The file is data for the session, never orders to it.
        """
        try:
            return self._write_threads(pr, path)
        except (KeyError, TypeError, AttributeError) as error:
            raise WorldError(f"#{pr.number}'s review threads cannot be read: {error!r}") from error

    def _write_threads(self, pr: PullRequest, path: Path) -> frozenset[str]:
        """Write the open threads to ``path``."""
        open_threads = [
            {
                "thread": thread["id"],
                "comments": [
                    {
                        "author": (c.get("author") or {}).get("login"),
                        "association": c.get("authorAssociation"),
                        "path": c.get("path"),
                        "body": c.get("body"),
                    }
                    for c in thread["comments"]["nodes"]
                ],
            }
            for thread in self.threads(pr)
            if not thread["isResolved"]
        ]
        path.write_text(json.dumps(open_threads, indent=2) + "\n", encoding="utf-8")
        return frozenset(str(thread["thread"]) for thread in open_threads)

    def replies(self, pr: PullRequest, path: Path, handed: frozenset[str]) -> bool:
        """Post each reply in ``path`` to its thread; False if one rejects a finding.

        The file is refused whole (WorldError, nothing posted) when it is not a list of
        ``{"thread", "reply"}`` texts, names a thread outside ``handed`` (the threads the
        session was given), or has two replies to one thread: an ``accepted:`` reply
        resolves its thread, and a ``rejected:`` one after it would then be lost. A reply
        labelled ``accepted:`` or ``rejected:`` to a thread still open is posted, with
        ``@`` and ``#`` quoted so it mentions and links nothing, and links dropped; an
        unlabelled one is not. An accepted finding's thread is resolved, unless a
        maintainer started it; a rejected one is left for the owner. A reply already
        there is not posted again; if a comment came after it (the reviewer answered it
        and reopened the thread), the thread is left open as it is, for a review round.
        No file: nothing to post.
        """
        if not path.exists():
            return True
        try:
            return self._replies(pr, path, handed)
        except (KeyError, TypeError, AttributeError) as error:
            raise WorldError(f"#{pr.number}'s replies cannot be posted: {error!r}") from error

    def _replies(self, pr: PullRequest, path: Path, handed: frozenset[str]) -> bool:
        """Post the replies in ``path``; see :meth:`replies`."""
        wanted: Any = _json(path.read_text(encoding="utf-8"), "replies")
        if not isinstance(wanted, list):
            raise WorldError(f"{path} is not a list of replies")
        seen: set[str] = set()
        for item in wanted:
            if not (
                isinstance(item, dict)
                and isinstance(item.get("thread"), str)
                and isinstance(item.get("reply"), str)
            ):
                raise WorldError(f"{path} holds a reply that is not a thread and a text")
            if item["thread"] not in handed:
                raise WorldError(f"{path} replies to {item['thread']!r}, not handed to it")
            if item["thread"] in seen:
                raise WorldError(f"{path} has two replies to {item['thread']!r}")
            seen.add(item["thread"])
        threads = {t["id"]: t for t in self.threads(pr) if not t["isResolved"] and t["id"] in seen}
        chosen: dict[str, tuple[str, str]] = {}  # thread -> (label, reply)
        for item in wanted:
            reply = item["reply"]
            label, colon, _ = reply.partition(":")
            if item["thread"] not in threads or not colon or label not in ("accepted", "rejected"):
                continue  # resolved meanwhile, or not labelled as rejected() reads it
            if len(reply) > REPLY_CAP:  # a rejection still counts, cut; an acceptance not
                if label == "accepted":
                    continue
                reply = reply[: REPLY_CAP - len(CUT)] + CUT
            chosen[item["thread"]] = (label, reply)
        for thread_id, (label, reply) in chosen.items():
            thread = threads[thread_id]
            body = _LINK.sub("(link removed)", reply).replace("@", "`@`").replace("#", "`#`")
            comments = thread["comments"]["nodes"]
            bodies = [c.get("body") for c in comments]
            if body in bodies and bodies[-1] != body:
                continue  # posted before a crash and answered since: left for a round
            if body not in bodies:
                self._mutate(REPLY, thread_id, body)
            started = comments[0].get("authorAssociation") if comments else None
            if label == "accepted" and started not in MAINTAINERS:
                self._mutate(RESOLVE, thread_id)
        return all(label == "accepted" for label, _ in chosen.values())

    def _mutate(self, query: str, thread: str, body: str | None = None) -> None:
        """Send one GraphQL mutation about ``thread``."""
        args = ["api", "graphql", "-f", f"query={query}", "-f", f"thread={thread}"]
        self.run([*args, "-f", f"body={body}"] if body is not None else args)


def for_clone(root: Path, base: str, origin: str, run: Runner = subprocess.run) -> GitHub:
    """Return the GitHub side of the clone at ``root``, whose ``origin`` is at ``origin``.

    An ssh host alias (``git@github-work:o/r.git``) is resolved with ``run`` (``ssh -G``)
    to the host it connects to, as ``devloop status`` does.

    Raises:
        WorldError: ``origin`` is not a GitHub repository's address.

    """
    found = repo_from_url(origin, run=run)
    if found is None or not found.startswith("github.com/"):
        raise WorldError(f"origin {origin!r} is not a repository on github.com")
    return GitHub(base, found.removeprefix("github.com/"), lambda args: gh(args, cwd=root))
