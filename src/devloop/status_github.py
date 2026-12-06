"""The parts of ``devloop status`` that GitHub answers: the pull request, threads and checks.

Read only: GETs, and one GraphQL query, through devloop's one GitHub client within
status's own budget (``status_reads``, decision 0012), with ``GITHUB_TOKEN``. A listing
is read to its end or not at all: one past :data:`PAGES` pages, or whose items do not
add up to GitHub's own count, is not read. The repository and the branch never reach a
URL unchecked or unquoted.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import quote

from devloop.git import FULL_ID, GitTimeout
from devloop.github_client import GITHUB_API
from devloop.pr_open import HostUnresolved, repo_from_url
from devloop.review import feedback as fb
from devloop.status import (
    ABSENT,
    NOT_READ,
    READ,
    SHOWN,
    Part,
    Sources,
    git_text,
    reason_of,
    safe,
)

#: The pages of 100 read of a head's check runs, of its statuses and of a PR's threads.
PAGES = 10
_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
_REMOTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")
_FAILING = frozenset(
    {"failure", "timed_out", "cancelled", "action_required", "startup_failure", "stale", "error"}
)
NO_TOKEN = "no GITHUB_TOKEN: set it, for example to the output of `gh auth token`, or use --offline"
THREADS_QUERY = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved isOutdated path line
          comments(first: 1) { nodes { author { login } url } }
        }
      }
    }
  }
}"""


class Unexpected(Exception):
    """A reply from GitHub is not in the shape this command reads."""


def repository(src: Sources) -> tuple[str | None, str]:
    """Return ``owner/name`` on github.com from ``--repo`` or the remote, or why there is none."""
    if src.repo is not None:
        text = src.repo
    else:
        if not _REMOTE.fullmatch(src.remote):
            return None, f"{safe(src.remote)!r} is not a remote name"
        try:
            url = git_text(src.root, "remote", "get-url", src.remote).strip()
            found = repo_from_url(url, run=subprocess.run)
        except (GitTimeout, HostUnresolved) as error:  # not read, never "no remote"
            return None, f"remote {src.remote!r} was not read: {reason_of(error)}"
        except (subprocess.CalledProcessError, OSError) as error:
            return None, f"no remote {src.remote!r}: {reason_of(error)}"
        if found is None or not found.startswith("github.com/"):
            return None, f"remote {src.remote!r} is not a repository on github.com"
        text = found.removeprefix("github.com/")
    owner, _, name = text.partition("/")
    if not (_OWNER.fullmatch(owner) and _NAME.fullmatch(name) and name not in (".", "..")):
        return None, f"{safe(text)!r} is not owner/name"
    return f"{owner}/{name}", ""


def read_github(src: Sources, branch: Part) -> tuple[Part, Part, Part]:
    """Read the branch's pull request, its review threads and its head's checks."""
    why = ""
    if src.offline:
        why = "--offline: GitHub was not asked"
    elif branch.state != READ:
        why = "the branch was not read"
    elif branch.data.get("detached"):
        why = "HEAD is detached: there is no branch to look up"
    repo, problem = (None, "") if why else repository(src)
    why = why or problem
    token = src.env.get("GITHUB_TOKEN", "")
    if not why and not token:
        why = NO_TOKEN
    if why or repo is None:
        return Part(NOT_READ, why), Part(NOT_READ, why), Part(NOT_READ, why)
    src.say("devloop status: reading GitHub (--offline skips this)")
    name = str(branch.data["name"])
    try:
        pull = _pull_request(src, token, repo, name, branch.data.get("head"))
    except (fb.FeedbackError, Unexpected) as error:
        why = f"pull request: {reason_of(error)}"
        return Part(NOT_READ, why), Part(NOT_READ, f"the {why}"), Part(NOT_READ, f"the {why}")
    if pull.state != READ:
        why = "no pull request, so nothing to read"
        return pull, Part(ABSENT, why), Part(ABSENT, why)
    return (
        pull,
        _guarded(_threads, src, token, repo, pull),
        _guarded(_checks, src, token, repo, pull),
    )


def _guarded(
    reader: Callable[[Sources, str, str, Part], Part],
    src: Sources,
    token: str,
    repo: str,
    pull: Part,
) -> Part:
    """Run one GitHub reader; a failed or unexpected read is that part not read."""
    try:
        return reader(src, token, repo, pull)
    except (fb.FeedbackError, Unexpected) as error:
        return Part(NOT_READ, reason_of(error))


def _get(src: Sources, token: str, path: str) -> object:
    """Return the JSON of ``GET <api>/<path>``, within the run's budget."""
    return fb.request("GET", f"{GITHUB_API}/{path}", token, send=src.send, budget=src.budget).data


def _pull_request(src: Sources, token: str, repo: str, branch: str, head: object) -> Part:
    """Find the branch's pull request by head ``owner:branch``: the open one, else the newest."""
    owner = repo.split("/")[0]
    wanted = quote(f"{owner}:{branch}", safe="")
    found = _get(src, token, f"repos/{repo}/pulls?head={wanted}&state=all&per_page=100")
    if not isinstance(found, list) or not all(isinstance(item, dict) for item in found):
        raise Unexpected("GitHub's list of pull requests is not a list of records")
    if len(found) >= 100:
        raise Unexpected("100 or more pull requests have this head: more than one page")
    if not found:
        return Part(ABSENT, f"no pull request from {safe(owner)}:{safe(branch)} in {repo}")
    for item in found:
        sha = item.get("head", {}).get("sha") if isinstance(item.get("head"), dict) else None
        if not isinstance(item.get("number"), int) or not FULL_ID.fullmatch(str(sha)):
            raise Unexpected("a pull request in GitHub's answer has no number or head")
        if item["head"].get("ref") != branch:
            raise Unexpected("GitHub listed a pull request whose head is another branch")
    opened = [item for item in found if item.get("state") == "open"]
    pick = max(opened or found, key=lambda item: int(item["number"]))
    state = (
        "open" if pick.get("state") == "open" else "merged" if pick.get("merged_at") else "closed"
    )
    data = {
        "number": pick["number"],
        "pr_state": state,
        "draft": bool(pick.get("draft")),
        "head": pick["head"]["sha"],
        "url": safe(pick.get("html_url", "")),
        "found": len(found),
        "local_head": head,
    }
    return Part(READ, data=data)


def _threads(src: Sources, token: str, repo: str, pull: Part) -> Part:
    """Count the pull request's review threads and list each unresolved one."""
    owner, name = repo.split("/")
    nodes: list[Any] = []
    after: str | None = None
    total = None
    for _ in range(PAGES):
        variables = {"owner": owner, "name": name, "number": pull.data["number"], "after": after}
        data = fb.graphql(token, THREADS_QUERY, variables, send=src.send, budget=src.budget)
        try:
            pr = data["repository"]["pullRequest"]
            if pr is None:
                raise Unexpected("GitHub did not find the pull request it listed")
            page = pr["reviewThreads"]
            nodes += list(page["nodes"])
            total = page["totalCount"]
            more, after = page["pageInfo"]["hasNextPage"], page["pageInfo"]["endCursor"]
        except (KeyError, TypeError) as error:
            raise Unexpected(
                f"GitHub's review threads are not in the expected shape ({error})"
            ) from None
        if not more:
            break
    else:
        raise Unexpected(f"the review threads take more than {PAGES} pages")
    if total != len(nodes):
        raise Unexpected(f"GitHub counts {total} review threads and listed {len(nodes)}")
    try:
        unresolved = [_thread(node) for node in nodes if not node["isResolved"]]
    except (KeyError, TypeError, IndexError) as error:
        raise Unexpected(f"a review thread is not in the expected shape ({error})") from None
    return Part(READ, data={"total": total, "unresolved": len(unresolved), "open": unresolved})


def _thread(node: Mapping[str, Any]) -> dict[str, object]:
    """Return what is shown of one unresolved thread: never its text."""
    if not isinstance(node, dict):
        raise TypeError("a thread is not a record")
    first = (node["comments"]["nodes"] or [{}])[0]
    if not isinstance(first, dict):
        raise TypeError("a thread's first comment is not a record")
    author = first.get("author") or {}
    if not isinstance(author, dict):
        raise TypeError("a comment's author is not a record")
    return {
        "path": safe(node.get("path") or ""),
        "line": node.get("line") if isinstance(node.get("line"), int) else None,
        "outdated": bool(node.get("isOutdated")),
        "author": safe(author.get("login") or "unknown"),
        "url": safe(first.get("url") or ""),
    }


def _listing(src: Sources, token: str, path: str, key: str) -> list[dict[str, Any]]:
    """Return every item of a listing with ``total_count``, read to its end."""
    items: list[dict[str, Any]] = []
    for page in range(1, PAGES + 1):
        answer = _get(src, token, f"{path}?per_page=100&page={page}")
        batch = answer.get(key) if isinstance(answer, dict) else None
        total = answer.get("total_count") if isinstance(answer, dict) else None
        if not isinstance(batch, list) or not isinstance(total, int):
            raise Unexpected(f"GitHub's {key} are not in the expected shape")
        if not all(isinstance(item, dict) for item in batch):
            raise Unexpected(f"GitHub's {key} are not a list of records")
        items += batch
        if len(items) >= total or not batch:
            if len(items) != total:
                raise Unexpected(f"GitHub counts {total} {key} and listed {len(items)}")
            return items
    raise Unexpected(f"the {key} take more than {PAGES} pages")


def _checks(src: Sources, token: str, repo: str, pull: Part) -> Part:
    """Sort the head's check runs and its latest status per context into four groups."""
    head = str(pull.data["head"])
    runs = _listing(src, token, f"repos/{repo}/commits/{head}/check-runs", "check_runs")
    statuses = _listing(src, token, f"repos/{repo}/commits/{head}/status", "statuses")
    failing: list[str] = []
    pending: list[str] = []
    other: list[str] = []
    passed = 0
    for run in runs:
        name = safe(run.get("name") or "unnamed")
        conclusion = run.get("conclusion")
        if run.get("status") != "completed":
            pending.append(name)
        elif conclusion == "success":
            passed += 1
        elif conclusion in _FAILING:
            failing.append(f"{name} ({conclusion})")
        else:
            other.append(f"{name} ({safe(conclusion)})")
    for status in statuses:
        name = safe(status.get("context") or "unnamed")
        state = status.get("state")
        if state == "success":
            passed += 1
        elif state == "pending":
            pending.append(name)
        elif state in _FAILING:
            failing.append(f"{name} ({state})")
        else:
            other.append(f"{name} ({safe(state)})")
    data = {
        "head": head,
        "total": len(runs) + len(statuses),
        "passed": passed,
        "failing": failing,
        "pending": pending,
        "other": other,
    }
    return Part(READ, data=data)


def _listed(label: str, items: Sequence[str]) -> list[str]:
    """Return ``label`` and the first :data:`SHOWN` items, then how many more there are."""
    if not items:
        return []
    more = f", and {len(items) - SHOWN} more" if len(items) > SHOWN else ""
    return [f"  {label}: {', '.join(items[:SHOWN])}{more}"]


def _pull_lines(part: Part) -> list[str]:
    """Return the pull request's lines."""
    data = part.data
    draft = ", draft" if data["draft"] else ""
    lines = [f"Pull request: #{data['number']} {data['pr_state']}{draft}, {data['url']}"]
    if data["found"] != 1:
        lines.append(f"  {data['found']} pull requests have this branch as head; shown: this one")
    if data["local_head"] != data["head"]:
        lines.append(f"  local HEAD {data['local_head']} is not its head {data['head']}")
    return lines


def _check_lines(part: Part) -> list[str]:
    """Return the head's checks: counts, then the failing and pending ones by name."""
    data = part.data
    failing, pending, other = data["failing"], data["pending"], data["other"]
    assert isinstance(failing, list) and isinstance(pending, list) and isinstance(other, list)
    head = str(data["head"])[:12]
    lines = [
        f"Checks on {head}: {len(failing)} failing, {len(pending)} pending, "
        f"{data['passed']} passed, {len(other)} other, of {data['total']}"
    ]
    return (
        lines + _listed("failing", failing) + _listed("pending", pending) + _listed("other", other)
    )


def _thread_lines(part: Part) -> list[str]:
    """Return the unresolved threads: the count, then the first few by place and author."""
    data = part.data
    lines = [f"Review threads: {data['unresolved']} unresolved of {data['total']}"]
    found = data["open"]
    assert isinstance(found, list)
    for thread in found[:SHOWN]:
        line = f":{thread['line']}" if thread["line"] else ""
        old = ", outdated" if thread["outdated"] else ""
        lines.append(f"  {thread['path']}{line} by {thread['author']}{old}: {thread['url']}")
    if len(found) > SHOWN:
        lines.append(f"  and {len(found) - SHOWN} more (all of them with --json)")
    return lines


#: The text of each GitHub part that was read.
LINES: Mapping[str, Callable[[Part], list[str]]] = {
    "pull_request": _pull_lines,
    "threads": _thread_lines,
    "checks": _check_lines,
}
