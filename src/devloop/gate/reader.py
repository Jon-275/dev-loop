"""``devloop gate``: read a pull request from GitHub, judge it and post the gate's status.

The rules are :mod:`devloop.gate.rules`, with the ``[gate]`` table of the ``devloop.toml``
in the folder the command runs in. The workflow checks out the default branch there, so
a pull request never supplies its own rules.

Invariants:

1. No status is written unless the pull request is open, goes into the repository's
   default branch, and its status is due by :mod:`devloop.review.status_guard` (not a
   fork's pull request whose head a branch of the base repository also heads). The
   one exception is a ``failure`` when one of the three could not be read: a record
   without its state, base branch or default branch is "could not check", never
   "nothing is due".
2. This command is the only writer of ``pending``, and writes it only after the guards.
3. Whatever cannot be read is a ``failure`` on the head and exit code 1, never a pass
   and never an earlier success left standing. A pull request that cannot be read at
   all gets no status, only the failed run.
4. The changed files are read by the two commits, never by the pull request's number,
   and the commit judged is the commit posted on. A list that does not cover the pull
   request's commits and files counts as a control change.
5. A check bound to its workflow is judged from every check run of its name, of any
   app and every attempt, and the workflow runs on the head, all read whole. The Actions
   app's check run whose suite has no workflow run there, or a run missing a field the
   rule needs, is could not check.
6. With ``gate.base_check``, the default branch's tip is read after every other read of
   a pass, and one that cannot be read, or names another branch or no commit, is could
   not check.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from devloop import full_run
from devloop.base_marks import COMMIT
from devloop.base_marks import CONTEXT as BASE_CHECK
from devloop.config import CONFIG_FILE, ConfigError, Gate, GateCheck, load_config
from devloop.gate import rules
from devloop.github_client import GITHUB_API, Http, JobBudget, http, job_budget
from devloop.review import feedback as fb
from devloop.review import status_guard as guard
from devloop.review.labels import write_outputs

#: A list from the API is read to at most this many pages of 100.
MAX_PAGES = 30
#: The most pages of 100 runs read: GitHub lists at most 1000 for a filtered listing.
RUN_PAGES = 10
#: The full-checks jobs the gate judges a run by (full-checks.yml's job names).
BIND_JOB = "Bind the run to the pull request"
TEST_JOB = "Every check"
#: Waits before each read again of a pull request whose test merge GitHub has not yet
#: computed (``mergeable`` is null).
MERGEABLE_WAITS = (3.0, 6.0, 12.0)
_REPO = re.compile(r"[\w.-]+/[\w.-]+")
_SHA = re.compile(r"[0-9a-f]{40,64}")
#: GitHub's form of a time, in UTC: two of them compare as text in the order of time.
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)
#: How a commit stands to the default branch, by GitHub's comparison: on it, or not.
_CONTAINED = {"behind": True, "identical": True, "ahead": False, "diverged": False}


class GitHub(Protocol):
    """What the gate needs of GitHub: reads of the API, and one status write."""

    def get(self, path: str) -> object:
        """Return the decoded JSON of ``GET <api>/<path>``; raises ``FeedbackError``."""
        ...

    def post(self, sha: str, state: str, description: str) -> None:
        """Post the gate's status on ``sha``; raises ``FeedbackError``."""
        ...

    def closing(self) -> GitHub:
        """Return this API for a run that could not check: it spends the reserve."""
        ...


@dataclass(frozen=True)
class Api:
    """GitHub's REST API with the token of the job, within the run's one budget.

    Every read and status post of a run shares ``budget.work`` (``fb.request``); the
    failure status of a run that could not check is paid from ``budget.closing``
    (:meth:`closing`), so it is tried even when the work used up its time.
    """

    token: str
    repo: str
    context: str
    run_url: str = ""
    send: Http = http
    budget: JobBudget = field(default_factory=job_budget)

    def get(self, path: str) -> object:
        """Return the decoded JSON of ``GET <api>/<path>``."""
        url = f"{GITHUB_API}/{path}"
        return fb.request("GET", url, self.token, send=self.send, budget=self.budget.work).data

    def post(self, sha: str, state: str, description: str) -> None:
        """Post the gate's status on ``sha``, linked to the run when its URL is known."""
        body = {"state": state, "context": self.context, "description": description[:140]}
        if self.run_url:
            body["target_url"] = self.run_url
        fb.post_status(self.repo, sha, body, self.token, send=self.send, budget=self.budget.work)

    def closing(self) -> Api:
        """Return this API for a run that could not check: it spends the reserve."""
        return replace(self, budget=self.budget.closed())


def _field(record: object, *keys: str) -> object:
    """Return the value at ``keys`` inside nested records, or None when one is missing."""
    for key in keys:
        record = record.get(key) if isinstance(record, Mapping) else None
    return record


def _records(value: object) -> list[dict[str, Any]]:
    """Return ``value`` as a list of records; raises when it is anything else."""
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise fb.FeedbackError("a list from the API is not a list of records")
    return value


def _pages(
    hub: GitHub, path: str, key: str | None = None, *, counted: bool = False
) -> list[dict[str, Any]]:
    """Return every item of a paged list, read to its last page; raises when it does not end.

    With ``counted``, a last page that carries ``total_count`` must count exactly the
    items read: a short page that ends the list early is could not check, never its end.
    """
    items: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        answer = hub.get(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        record = answer if isinstance(answer, dict) else {}
        if key is not None:
            if not isinstance(answer, dict):
                raise fb.FeedbackError("an answer from the API is not a record")
            answer = answer.get(key)
        batch = _records(answer)
        items.extend(batch)
        if len(batch) < 100:
            total = record.get("total_count", len(items))
            if counted and (type(total) is not int or total != len(items)):
                raise fb.FeedbackError(
                    f"a list from the API listed {len(items)} items, not its total_count"
                )
            return items
    raise fb.FeedbackError("a list from the API has more pages than the gate reads")


def _tree(hub: GitHub, repo: str, sha: str) -> dict[str, str]:
    """Return every path of the tree of ``sha`` with its git mode; raises when it is not whole."""
    tree = hub.get(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if not isinstance(tree, dict) or tree.get("truncated") is not False:
        raise fb.FeedbackError("a tree could not be read whole")
    return {str(entry.get("path")): str(entry.get("mode")) for entry in _records(tree.get("tree"))}


def _changed(entry: Mapping[str, object], modes: Mapping[str, str]) -> rules.ChangedFile:
    """Return one record of the comparison as a changed file; raises when it is not text."""
    name, status, previous = (entry.get(k) for k in ("filename", "status", "previous_filename"))
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(status, str)
        or not (previous is None or isinstance(previous, str))
    ):
        raise fb.FeedbackError("a changed file's name or kind of change is not text")
    return rules.ChangedFile(path=name, status=status, previous=previous, mode=modes.get(name))


def _lane_of(hub: GitHub, repo: str, pull: dict[str, Any], gate: Gate) -> tuple[rules.Lane, int]:
    """Return the lane of the head of ``pull`` as it was read, and how many files it changes.

    The files are read by the two commits (invariant 4): a list read by the pull
    request's number is the list of whatever head it has at that moment. The comparison
    answers every file at once, up to 300; a longer list falls short of the count the
    pull request reports and so is not complete. It must also cover as many commits as
    the pull request has: a comparison with another base is not this pull request's
    list. A list that is not complete is strict and flagged, never light.
    """
    sha, base = str(pull["head"]["sha"]), str(pull["base"]["sha"])
    answer = hub.get(f"repos/{repo}/compare/{base}...{sha}?per_page=1&page=1")
    if not isinstance(answer, dict):
        raise fb.FeedbackError("the comparison of the two commits is not a record")
    counts = (answer.get("total_commits"), pull["commits"])
    if counts[0] != counts[1] or any(type(count) is not int for count in counts):
        return rules.Lane(False, True, "the list of changed files is not complete"), 0
    modes = _tree(hub, repo, sha)
    files = [_changed(entry, modes) for entry in _records(answer.get("files"))]
    known = _tree(hub, repo, base)
    found = rules.lane(files, expected=int(pull["changed_files"]), known=known, gate=gate)
    return found, len(files)


def _is_job(name: object, job: str) -> bool:
    """Return whether a job's ``name`` names ``job``: its last `` / `` part is exactly it.

    GitHub names a job of a called workflow ``<caller job> / <job>``, once per level of
    calls, and the caller's job name is the project's own.
    """
    return isinstance(name, str) and name.rsplit(" / ", 1)[-1] == job


def _stamp(value: object, what: str) -> str:
    """Return ``value`` when it is a time in GitHub's form; raises when it is not."""
    if not isinstance(value, str) or not _STAMP.fullmatch(value):
        raise fb.FeedbackError(f"{what} in GitHub's form")
    return value


def _contained(answer: object) -> bool:
    """Return whether a comparison with the default branch puts the commit on it.

    Only an answer GitHub documents is one: anything else raises, never "not on it".
    """
    status = _field(answer, "status")
    if not isinstance(status, str) or status not in _CONTAINED:
        raise fb.FeedbackError(
            "the comparison of a full run's commit with the default branch could not be read"
        )
    return _CONTAINED[status]


def _job_ends(hub: GitHub, repo: str, run_id: int, finished: bool) -> tuple[str | None, str | None]:
    """Return how the run's bind and test jobs ended (``None`` while one has not).

    A run not yet finished may list no job yet (queued, or held by its concurrency
    group): both are ``None``, so the gate waits. A finished run without one of the two
    jobs (cancelled while pending, or failed at start-up) is ``"missing"``: never a pass,
    and not a test that failed. A job is named by the last `` / `` part of its name
    (:func:`_is_job`), so ``full / Not Every check`` is not the test job. Two jobs of one
    name cannot be told apart: could not check.
    Every page of the run's jobs is read before a job is called missing; a page that
    cannot be read, more pages than :data:`MAX_PAGES`, or fewer jobs than the answer's
    ``total_count`` is could not check.
    """
    path = f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest"
    listed = _pages(hub, path, "jobs", counted=True)
    ends: dict[str, str | None] = {}
    for key, name in (("bind", BIND_JOB), ("test", TEST_JOB)):
        mine = [job for job in listed if _is_job(job.get("name"), name)]
        if len(mine) > 1:
            raise fb.FeedbackError(f"a full run has two {key} jobs of full-checks.yml")
        if not mine:
            ends[key] = "missing" if finished else None
            continue
        done = mine[0].get("status") == "completed"
        conclusion = mine[0].get("conclusion")
        ends[key] = conclusion if done and isinstance(conclusion, str) else None
    return ends["bind"], ends["test"]


def _blob(hub: GitHub, repo: str, path: str, ref: str) -> str:
    """Return the blob id of ``path`` at ``ref``; raises when it cannot be read."""
    answer = hub.get(f"repos/{repo}/contents/{quote(path)}?ref={quote(ref, safe='')}")
    blob = _field(answer, "sha")
    if not isinstance(blob, str) or not _SHA.fullmatch(blob):
        raise fb.FeedbackError(f"{path} could not be read at {ref}")
    return blob


def _full_runs(
    hub: GitHub, repo: str, gate: Gate, pull: Mapping[str, Any], title: str, made: str
) -> tuple[list[rules.FullRun], int]:
    """Return the dispatched runs of the full-checks workflow that name ``title``.

    Every run created since the pull request was opened is read, newest first, up to
    :data:`RUN_PAGES` pages (GitHub lists at most 1000); a full last page is "could not
    check", never "missing". The second value counts the runs named for this pull request
    and head that finished and were created since the test merge was made (``made``),
    whatever tree or other text they carry, verified or not, plus every run named for this
    exact tree, finished or not. A run named for another pull request, or whose name does
    not parse (a mistyped dispatch by hand), is no business of this one. The read fails, so
    the gate stops starting runs it cannot recognise, when no run since the pull request
    opened has a name that parses and there are :data:`rules.MAX_FULL_STARTS` or more, and
    when that many runs name this pull request and head and none of them is verified for
    this tree: the caller's ``run-name`` may not say what it tested. A run started by a gate
    that read the earlier test merge, seconds after a new one was made, also counts here:
    the message says so, and a re-run of the gate judges again.

    A run named for this tree whose ``path`` is not the configured workflow file (a run of
    an older name of it) can never be verified, so nothing more is read for it: no
    comparison, no workflow file and no jobs. It still counts toward the bound, and a run
    named for this tree with no id or commit is could not check, whatever its path.

    ``made`` and the ``created_at`` of each finished run named for this pull request and
    head are times in GitHub's form, or the read is could not check: they are compared as
    text. A named run's comparison with the default branch is ``ahead``, ``behind``,
    ``identical`` or ``diverged``, asked for with one commit and one file; any other
    answer is could not check, never "not on the default branch".
    """
    default = str(_field(pull, "base", "repo", "default_branch"))
    since = str(_field(pull, "created_at") or "")
    flow, path = quote(gate.full_workflow, safe=""), f".github/workflows/{gate.full_workflow}"
    query = f"event=workflow_dispatch&branch={quote(default, safe='')}&per_page=100"
    if since:
        query += f"&created=%3E%3D{quote(since, safe='')}"
    named: list[dict[str, Any]] = []
    counted: set[object] = set()
    prefix = title.split(" tree ", 1)[0] + " "
    parsed = unparsed = 0
    for page in range(1, RUN_PAGES + 1):
        answer = hub.get(f"repos/{repo}/actions/workflows/{flow}/runs?{query}&page={page}")
        batch = _records(answer.get("workflow_runs") if isinstance(answer, dict) else None)
        for run in batch:
            shown = str(run.get("display_title"))
            finished = run.get("status") == "completed"
            if shown.startswith(prefix) and finished:
                created = _stamp(
                    run.get("created_at"), "a full run for this head has no creation time"
                )
                if created >= made:
                    counted.add(run.get("id"))  # this head, whatever tree or text it names
            if full_run.parse(shown) is None:
                unparsed += 1
                continue
            parsed += 1
            if shown == title:
                if type(run.get("id")) is not int or not _SHA.fullmatch(str(run.get("head_sha"))):
                    raise fb.FeedbackError("a full run has no id or commit")
                counted.add(run.get("id"))  # of any workflow path
                if rules.of_workflow(run.get("path"), path):
                    named.append(run)
        if len(batch) < 100:
            break
    else:
        raise fb.FeedbackError("the full-checks workflow has more runs than GitHub lists")
    if not parsed and unparsed >= rules.MAX_FULL_STARTS:
        raise fb.FeedbackError(
            f"no run of {gate.full_workflow} names what it tested: its run-name must be "
            f"{full_run.RUN_NAME!r}"
        )
    current = _blob(hub, repo, path, default) if named else ""
    found: list[rules.FullRun] = []
    for run in named:
        run_id, sha = run.get("id"), run.get("head_sha")
        if type(run_id) is not int or not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise fb.FeedbackError("a full run has no id or commit")
        where = hub.get(f"repos/{repo}/compare/{quote(default, safe='')}...{sha}?per_page=1&page=1")
        contained = _contained(where)
        bind, test = _job_ends(hub, repo, run_id, run.get("status") == "completed")
        found.append(
            rules.FullRun(
                id=run_id,
                title=title,
                path=str(run.get("path")),
                event=str(run.get("event")),
                branch=str(run.get("head_branch")),
                on_default=contained,
                same_file=contained and _blob(hub, repo, path, sha) == current,
                bind=bind,
                test=test,
            )
        )
    started = len(counted)
    if started >= rules.MAX_FULL_STARTS and not any(
        rules.verified(run, title=title, path=path, default=default) for run in found
    ):
        raise fb.FeedbackError(
            f"{started} runs named this pull request and head (finished since its test "
            "merge was made, or named for its tree; runs of any workflow path count), and none "
            "counts for that test merge: "
            f"check the caller's run-name is {full_run.RUN_NAME!r}; if the default branch "
            "moved while a run was starting, re-run the gate"
        )
    return found, started


def _full(
    hub: GitHub,
    repo: str,
    pull: Mapping[str, Any],
    gate: Gate,
    sleep: Callable[[float], None],
) -> tuple[rules.FullAnswer, dict[str, str]]:
    """Return the full run's answer for the head of ``pull``, and what to start if one is due.

    The run must be for this head and for the tree of GitHub's test merge as it is now,
    so a push or a move of the default branch leaves an earlier run's result behind.
    GitHub computes the test merge after a push: while ``mergeable`` is not yet known, the
    pull request is read again, up to :data:`MERGEABLE_READS` times.
    """
    head = str(_field(pull, "head", "sha"))
    head_repo = _field(pull, "head", "repo", "full_name")
    if not isinstance(head_repo, str) or head_repo.casefold() != repo.casefold():
        why = "a fork's head gets no full run: a maintainer re-opens it from a branch here"
        return rules.FullAnswer(rules.Signal.FAILED, False, why), {}
    for wait in MERGEABLE_WAITS:
        if pull.get("mergeable") is not None:
            break
        sleep(wait)
        again = hub.get(f"repos/{repo}/pulls/{pull['number']}")
        if not isinstance(again, dict) or _field(again, "head", "sha") != head:
            break
        pull = again
    mergeable = pull.get("mergeable")
    if mergeable is False:
        return rules.FullAnswer(rules.Signal.FAILED, False, "conflicts with the default branch"), {}
    merge = pull.get("merge_commit_sha")
    if mergeable is not True or not isinstance(merge, str) or not _SHA.fullmatch(merge):
        return rules.FullAnswer(rules.Signal.WAITING, False, "waiting for GitHub's test merge"), {}
    commit = hub.get(f"repos/{repo}/git/commits/{merge}")
    parents = _records(_field(commit, "parents"))
    tree = _field(commit, "tree", "sha")
    # Not the base: GitHub keeps base.sha at the base of the pull request's last push.
    if len(parents) != 2 or parents[1].get("sha") != head:
        why = "waiting for GitHub's test merge of this head"
        return rules.FullAnswer(rules.Signal.WAITING, False, why), {}
    if not isinstance(tree, str) or not _SHA.fullmatch(tree):
        raise fb.FeedbackError("the test merge names no tree")
    default = str(_field(pull, "base", "repo", "default_branch"))
    title = full_run.title(int(pull["number"]), head, tree)
    made = _stamp(_field(commit, "committer", "date"), "the test merge has no commit date")
    runs, started = _full_runs(hub, repo, gate, pull, title, made)
    path = f".github/workflows/{gate.full_workflow}"
    answer = rules.full_signal(runs, title=title, path=path, default=default, started=started)
    start = {"pr": str(pull["number"]), "head": head, "merge": merge, "tree": tree}
    return answer, start if answer.start else {}


def _whole(value: object, what: str) -> int:
    """Return ``value`` when it is a whole number; raises when it is not."""
    if type(value) is not int:
        raise fb.FeedbackError(f"{what} is not a whole number")
    return value


def _text(value: object, what: str) -> str:
    """Return ``value`` when it is text; raises when it is not."""
    if not isinstance(value, str):
        raise fb.FeedbackError(f"{what} is not text")
    return value


def _check_run(record: Mapping[str, Any]) -> rules.CheckRun:
    """Return one check run of the API as the gate reads it; raises when a field is missing."""
    conclusion = record.get("conclusion")
    if conclusion is not None and not isinstance(conclusion, str):
        raise fb.FeedbackError("a check run's conclusion is not text")
    return rules.CheckRun(
        id=_whole(record.get("id"), "a check run's id"),
        name=_text(record.get("name"), "a check run's name"),
        app=_whole(_field(record, "app", "id"), "a check run's app"),
        head_sha=_text(record.get("head_sha"), "a check run's commit"),
        suite=_whole(_field(record, "check_suite", "id"), "a check run's suite"),
        status=_text(record.get("status"), "a check run's status"),
        conclusion=conclusion,
    )


def _workflow_run(record: Mapping[str, Any]) -> rules.WorkflowRun:
    """Return one workflow run of the API as the gate reads it; raises when a field is missing."""
    called = _records(record.get("referenced_workflows"))
    return rules.WorkflowRun(
        status=_text(record.get("status"), "a workflow run's status"),
        suite=_whole(record.get("check_suite_id"), "a workflow run's suite"),
        path=_text(record.get("path"), "a workflow run's file"),
        event=_text(record.get("event"), "a workflow run's event"),
        head_sha=_text(record.get("head_sha"), "a workflow run's commit"),
        title=_text(record.get("display_title"), "a workflow run's title"),
        refs=tuple(_text(item.get("ref"), "a called workflow's ref") for item in called),
    )


def _bound_check_runs(hub: GitHub, repo: str, sha: str, check: GateCheck) -> list[rules.CheckRun]:
    """Return every check run of ``check``'s name on ``sha``, from any app and of every attempt.

    Read whole: a last page short of ``total_count`` may hide a forged run, so it is
    could not check.
    """
    query = f"check_name={quote(check.name, safe='')}&filter=all"
    path = f"repos/{repo}/commits/{sha}/check-runs?{query}"
    listed = _pages(hub, path, "check_runs", counted=True)
    return [_check_run(record) for record in listed]


def _origin(
    pull: Mapping[str, Any],
    check: GateCheck,
    found: Sequence[rules.CheckRun],
    on_head: Sequence[Mapping[str, Any]],
) -> tuple[rules.Signal, str]:
    """Return the signal of ``check``, bound to its workflow, on the head of ``pull``.

    ``found`` are its check runs, read before the workflow runs on the head (``on_head``),
    so a run that starts between the two reads has its workflow run listed. The check's
    app's run whose suite names no workflow run read is could not check, never a pass.
    """
    sha = str(_field(pull, "head", "sha"))
    suites = {run.suite for run in found if run.app == check.app}
    runs = [_workflow_run(record) for record in on_head if record.get("check_suite_id") in suites]
    if suites - {run.suite for run in runs}:
        raise fb.FeedbackError(f"a {check.name} check run has no workflow run on the head")
    return rules.origin_signal(
        found,
        runs,
        check,
        head=sha,
        number=_whole(pull.get("number"), "the pull request's number"),
        default=str(_field(pull, "base", "repo", "default_branch")),
    )


def _tip(hub: GitHub, repo: str, branch: str) -> str:
    """Return the commit ``branch`` is at now; raises when the answer is not that branch's."""
    answer = hub.get(f"repos/{repo}/branches/{quote(branch, safe='')}")
    sha = _field(answer, "commit", "sha")
    if _field(answer, "name") != branch or not isinstance(sha, str) or not COMMIT.fullmatch(sha):
        raise fb.FeedbackError("the default branch's tip could not be read")
    return sha


def _running(
    pull: Mapping[str, Any],
    check: GateCheck,
    found: Sequence[rules.CheckRun],
    on_head: Sequence[Mapping[str, Any]],
) -> bool:
    """Return whether a run of the base job's bound workflow for ``pull`` has no job yet.

    ``found`` are the job's check runs. Only the runs of that workflow file are read as
    runs: one missing a field the rule needs is could not check.
    """
    path = f".github/workflows/{check.workflow}"
    runs = [_workflow_run(record) for record in on_head if record.get("path") == path]
    number = _whole(pull.get("number"), "the pull request's number")
    head = str(_field(pull, "head", "sha"))
    seen = {run.suite for run in found}
    return rules.running(runs, check, head=head, number=number, seen=seen)


def _base(
    hub: GitHub, repo: str, pull: Mapping[str, Any], statuses: Sequence[Mapping[str, Any]]
) -> tuple[rules.Signal, str]:
    """Return what Base check says for ``pull`` at the default branch's tip, read now.

    Read after the statuses, so a tip that matches the record is no older than they are.
    """
    default = str(_field(pull, "base", "repo", "default_branch"))
    number = _whole(pull.get("number"), "the pull request's number")
    return rules.base_signal(statuses, number, _tip(hub, repo, default))


def _verdict(
    hub: GitHub,
    repo: str,
    pull: Mapping[str, Any],
    found: rules.Lane,
    trusted: bool,
    gate: Gate,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[rules.Verdict, list[str], dict[str, str]]:
    """Return the verdict for the head from the reviews as they stand now, and a line per review.

    With ``gate.full_workflow`` set, the strict lane also needs a verified full run once
    every other signal has passed (before that, the other signals keep it from passing),
    and the third value names the full run to start.
    """
    sha = str(_field(pull, "head", "sha"))
    statuses = _pages(hub, f"repos/{repo}/commits/{sha}/statuses")
    needed = {context: rules.status_signal(statuses, context) for context in gate.statuses}
    bound: dict[str, rules.Signal] = {}
    why: dict[str, str] = {}
    # The check runs first, then the workflow runs: a check run's workflow run exists
    # before the check run does, so every check run read has its run in the later read.
    checked = {
        check.name: _bound_check_runs(hub, repo, sha, check)
        for check in gate.checks
        if check.workflow
    }
    on_head: list[dict[str, Any]] = []
    if checked:
        # Every workflow run on the head, read whole: a full last page is could not check.
        path = f"repos/{repo}/actions/runs?head_sha={sha}"
        try:
            on_head = _pages(hub, path, "workflow_runs", counted=True)
        except fb.FeedbackError as error:
            if error.status != 403:
                raise
            raise fb.FeedbackError(
                "GitHub refused to list the workflow runs (403): a check bound to its "
                "workflow needs the gate job to hold actions: read"
            ) from error
    for check in gate.checks:
        job = gate.base_check and check.base_job
        if check.workflow:
            signal, why[check.name] = _origin(pull, check, checked[check.name], on_head)
            ran = checked[check.name]
            if job and signal is rules.Signal.PASSED and _running(pull, check, ran, on_head):
                signal, why[check.name] = rules.Signal.WAITING, "a newer run has not started it"
            needed[check.name] = bound[check.name] = signal
            continue
        query = f"check_name={quote(check.name, safe='')}&app_id={check.app}"
        runs = _pages(hub, f"repos/{repo}/commits/{sha}/check-runs?{query}", "check_runs")
        # The base job skipped measured nothing: never a pass, whoever the author is.
        needed[check.name] = rules.check_signal(runs, check, trusted=trusted and not job)
        if job:
            bound[check.name] = needed[check.name]
    if gate.base_check:
        signal, why[BASE_CHECK] = _base(hub, repo, pull, statuses)
        needed[BASE_CHECK] = bound[BASE_CHECK] = signal
    blocking = {context: rules.status_signal(statuses, context) for context in gate.light_blocks}
    lines = [
        f"- {name}: {signal.value}" + (f" ({why[name]})" if name in why else "")
        for name, signal in {**blocking, **needed}.items()
    ]
    start: dict[str, str] = {}
    if gate.full_workflow and not found.light and (trusted or not found.control):
        if all(signal is rules.Signal.PASSED for signal in needed.values()):
            answer, start = _full(hub, repo, pull, gate, sleep)
            needed[full_run.CONTEXT] = answer.signal
            lines.append(f"- {full_run.CONTEXT}: {answer.reason}")
        else:
            lines.append(f"- {full_run.CONTEXT}: started once every other review passes")
    verdict = rules.decide(found, trusted=trusted, needed=needed, blocking=blocking, bound=bound)
    return verdict, lines, start


def evaluate(
    hub: GitHub,
    repo: str,
    number: int,
    gate: Gate,
    *,
    outputs: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Judge pull request ``number`` of ``repo`` and post the verdict; return the exit code.

    0 when a verdict was posted, or none is due (a closed pull request, another base
    branch, a fork's head that a branch of ``repo`` also heads, a head that moved
    meanwhile). 1 when the gate could not check (invariant 3). After posting, the
    reviews are read once more and the verdict posted again if it changed. That narrows
    the time in which a slow run can leave an older answer over a newer one; the
    workflow closes it by running one evaluation of a pull request at a time.

    The head judged is written to ``outputs`` (``$GITHUB_OUTPUT``) as ``sha`` as soon as
    it is known, before any later read can fail, so the workflow reports a run that
    broke on this commit.

    Raises:
        FeedbackError: the pull request could not be read or names no head commit, or a
            failure could not be posted.

    """
    pull = hub.get(f"repos/{repo}/pulls/{number}")
    if not isinstance(pull, dict):
        raise fb.FeedbackError("the pull request could not be read")
    sha = _field(pull, "head", "sha")
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise fb.FeedbackError("the pull request names no head commit")
    posted: rules.Verdict | None = None
    try:
        write_outputs(outputs, sha=sha)
        state, ref = _field(pull, "state"), _field(pull, "base", "ref")
        default = _field(pull, "base", "repo", "default_branch")
        if not all(isinstance(value, str) and value for value in (state, ref, default)):
            raise fb.FeedbackError("the pull request names no state, base or default branch")
        if state != "open":
            print(f"Pull request {number} is not open; nothing posted.")
            return 0
        if ref != default:
            print(f"Pull request {number} does not go into {default}; nothing posted.")
            return 0
        where = f"repos/{repo}/commits/{sha}/branches-where-head"
        if not guard.head_of(pull, number, lambda _: hub.get(where)).due:
            print(guard.notice(gate.context, number, sha))
            return 0
        trusted = rules.is_trusted(pull, repo, gate.trusted_bots)
        hub.post(sha, "pending", "Checking the lane and the reviews")
        found, count = _lane_of(hub, repo, pull, gate)
        start: dict[str, str] = {}
        for _ in range(2):
            verdict, lines, start = _verdict(hub, repo, pull, found, trusted, gate, sleep)
            again = hub.get(f"repos/{repo}/pulls/{number}")
            if not isinstance(again, dict):
                raise fb.FeedbackError("the pull request could not be read again")
            now = _field(again, "head", "sha")
            if not isinstance(now, str) or not now:
                raise fb.FeedbackError("the pull request, read again, names no head commit")
            if now != sha:
                print("The head moved while the gate was reading; its own run judges it.")
                return 0
            if verdict == posted:
                break
            hub.post(sha, verdict.state, verdict.description)
            posted = verdict
            print(f"{gate.context}: {verdict.state}: {verdict.description} ({count} files)")
            print("\n".join(lines))
            pull = again  # the second pass judges from the fresh read
        if start:
            # The dispatch job, which alone holds actions: write, starts this full run.
            values = {f"full_{k}": v for k, v in start.items()}
            write_outputs(outputs, full_start="true", full_workflow=gate.full_workflow, **values)
    except Exception as error:
        # Anything unexpected is "could not check": a failure on the head and a failed run.
        hub.closing().post(sha, "failure", "The merge gate could not check this head; re-run it")
        # Only devloop's own errors are quoted: another error's text may hold what was read.
        detail = f": {error}" if isinstance(error, fb.FeedbackError) else ""
        print(f"devloop gate: could not check: {type(error).__name__}{detail}", file=sys.stderr)
        return 1
    return 0


def main(
    root: Path,
    repo: str,
    number: int,
    run_url: str,
    env: Mapping[str, str],
    expected: str | None = None,
) -> int:
    """Run the gate for one pull request; 2 when it cannot start, 1 when it could not check.

    The status's name is written to ``$GITHUB_OUTPUT`` as ``context`` before anything is
    read from GitHub, so the workflow can report a run that broke under the same name.
    Settings that cannot be read and outputs that cannot be written are start-up errors.
    So is ``expected``, the name the calling workflow reports a broken run under, when it
    is given, even as an empty name, and is not ``gate.context``: the two would post
    under different names.
    """
    outputs = env.get("GITHUB_OUTPUT", "")
    try:
        gate = rules.rules(load_config(root / CONFIG_FILE))
    except ConfigError as error:
        print(f"devloop gate: {error}", file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError):
        print(f"devloop gate: {CONFIG_FILE} could not be read", file=sys.stderr)
        return 2
    if expected is not None and expected != gate.context:
        print(
            f"devloop gate: the workflow's context is {expected!r} but gate.context in "
            f"{CONFIG_FILE} is {gate.context!r}; make them the same",
            file=sys.stderr,
        )
        return 2
    token = env.get("GITHUB_TOKEN", "")
    if not token or not _REPO.fullmatch(repo) or number <= 0:
        print(
            "devloop gate: GITHUB_TOKEN, --repo owner/name and a positive --pr are required",
            file=sys.stderr,
        )
        return 2
    try:
        write_outputs(outputs, context=gate.context)
    except OSError:
        print("devloop gate: GITHUB_OUTPUT could not be written", file=sys.stderr)
        return 2
    try:
        api = Api(token, repo, gate.context, run_url)
        return evaluate(api, repo, number, gate, outputs=outputs)
    except fb.FeedbackError as error:
        print(f"devloop gate: could not check: {error}", file=sys.stderr)
        return 1
