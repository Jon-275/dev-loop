"""``devloop main-health``: open, update or close one workflow's "main is red" issue.

Run on every push to ``main``, after the workflow's other jobs, whatever they did.
``--needs`` is ``toJSON(needs)``: the result of every job the workflow ran. A job that
failed or was cancelled (GitHub reports a job that hit its timeout as ``cancelled``)
makes main red for that workflow:

- red: one open issue per workflow, titled ``main is red: <workflow>`` with the
  ``main-red`` label, is created, or commented on when already open;
- green: that issue, if open, is closed with a comment naming the commit.

One issue per workflow, so one workflow going green never closes another's issue. Every
open ``main-red`` issue is read, however many there are, and an issue is this
workflow's only when its title matches exactly. An extra open issue with the same title
(left by an older devloop) is named when red and closed when green. Only the run for
main's current head reports, because runs can finish out of order; the workflow runs
one report at a time for each workflow, so two runs never both open the issue.

Each ``gh`` call stops after ``GH_TIMEOUT`` seconds. A call that timed out, failed, or
answered in the wrong shape (no commit for main, a listing line that is not an issue)
stops the run with exit 2, never read as "main moved on" or "no issue". It needs the
``gh`` CLI with ``GH_TOKEN`` able to write issues.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

LABEL = "main-red"
RED_RESULTS = frozenset({"failure", "cancelled"})

#: Seconds one gh call may take: the red path makes at most four, inside the job's 5 minutes.
GH_TIMEOUT = 30.0
HEAD = ["api", "repos/{owner}/{repo}/commits/main"]
SHA = re.compile(r"[0-9a-f]{40}")
#: Every open issue with the label, a page at a time (``--paginate`` fills ``$endCursor``).
QUERY = """
query($owner: String!, $name: String!, $label: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    issues(states: OPEN, labels: [$label], first: 100, after: $endCursor) {
      nodes { number title }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

Gh = Callable[[list[str]], str]


class GhFailed(subprocess.CalledProcessError):
    """gh gave no usable answer: it timed out, or answered in the wrong shape."""

    def __init__(self, args: list[str], why: str) -> None:
        """Name the command by its first two words and say ``why``."""
        super().__init__(1, ["gh", *args[:2]], stderr=why)


def red_jobs(needs: Mapping[str, Any]) -> list[str]:
    """Return the jobs whose result makes main red, in name order."""
    return sorted(name for name, job in needs.items() if job.get("result") in RED_RESULTS)


def title(workflow: str) -> str:
    """Return the issue title for ``workflow``."""
    return f"main is red: {workflow}"


def run_gh(args: list[str], cwd: Path | None = None) -> str:
    """Run ``gh`` in ``cwd`` and return its output; one that does not end in time is ``GhFailed``.

    ``cwd`` (default: the current folder) is where gh finds the repository when
    ``GH_REPO`` is not set.
    """
    try:
        done = subprocess.run(
            ["gh", *args], check=True, capture_output=True, text=True, timeout=GH_TIMEOUT, cwd=cwd
        )
    except subprocess.TimeoutExpired:
        raise GhFailed(args, f"did not answer within {GH_TIMEOUT:g}s") from None
    return done.stdout


def _issue(line: str) -> tuple[int, str]:
    """Return one listing line's issue number and title; anything else is ``GhFailed``."""
    try:
        issue = json.loads(line)
    except ValueError:
        issue = None
    number = issue.get("number") if isinstance(issue, dict) else None
    name = issue.get("title") if isinstance(issue, dict) else None
    if type(number) is not int or not isinstance(name, str):
        raise GhFailed(["api", "graphql"], "listed something that is not an issue")
    return number, name


def open_issues(gh: Gh, workflow: str) -> list[int]:
    """Return this workflow's open main-red issues, oldest first: the one resolver."""
    found = gh(
        ["api", "graphql", "--paginate", "-F", f"label={LABEL}", "-F", "owner={owner}"]
        + ["-F", "name={repo}", "-f", f"query={QUERY}"]
        + ["--jq", ".data.repository.issues.nodes[] | {number, title}"]
    )
    issues = [_issue(line) for line in found.splitlines() if line.strip()]
    return sorted(number for number, name in issues if name == title(workflow))


def main_head(gh: Gh) -> str:
    """Return the commit main points at now; no commit in the answer is ``GhFailed``."""
    head = gh([*HEAD, "--jq", ".sha"]).strip()
    if not SHA.fullmatch(head):
        raise GhFailed(HEAD, "gave no commit for main")
    return head


def report(gh: Gh, workflow: str, sha: str, run_url: str, needs: Mapping[str, Any]) -> str:
    """Bring the issue in line with this run and return what was done."""
    head = main_head(gh)
    if head != sha:
        return f"skipped: main has moved on to {head[:12]}, whose run reports instead"
    red = red_jobs(needs)
    numbers = open_issues(gh, workflow)
    if red:
        detail = ", ".join(f"`{name}` {needs[name]['result']}" for name in red)
        body = f"{sha[:12]}: {detail}. Run: {run_url}"
        if numbers:
            gh(["issue", "comment", str(numbers[0]), "--body", f"Still red at {body}"])
            extra = ", ".join(f"#{number}" for number in numbers[1:])
            return f"commented on #{numbers[0]}" + (f" (also open: {extra})" if extra else "")
        gh(
            ["label", "create", LABEL, "--color", "B60205", "--force"]
            + ["--description", "a workflow is failing on main"]
        )
        gh(
            ["issue", "create", "--title", title(workflow), "--label", LABEL]
            + ["--body", f"{workflow} is failing on main.\n\n{body}"]
        )
        return "opened"
    for number in numbers:
        gh(["issue", "close", str(number), "--comment", f"Green again at {sha[:12]}: {run_url}"])
    if numbers:
        return "closed " + ", ".join(f"#{number}" for number in numbers)
    return "nothing to do"
