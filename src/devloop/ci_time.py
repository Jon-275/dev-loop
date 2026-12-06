"""``devloop ci-time``: how much of a project's CI job time is spent waiting for a runner.

Read only, through devloop's one GitHub client, within a short job's budget
(``job_reads``). For the newest completed workflow runs of a repository (or of one
workflow), each job's **wait** is ``started_at - created_at`` and its **run** is
``completed_at - started_at``. The report gives, per job name, the median and the 90th
percentile of each, and over all jobs the share of job time spent waiting.

It tells a project which case it is in. Mostly waiting: each job pays for its own
runner, so fewer, larger jobs save the most. Mostly running: the work itself is the
cost, so running fewer tests on each push (``[checks]``) saves the most.

A wait includes any time GitHub held the job back for a concurrency group, not only
the wait for a runner. Never hidden: a skipped job, a job without its three times, a
job whose times run backwards, and a run whose jobs could not be read are each counted
and named, and a report with a run not read, or with no job measured, exits 3 (not
judged in full). Only each run's latest attempt is read, and the report says so.
"""

from __future__ import annotations

import math
import re
import statistics
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from devloop.github_client import GITHUB_API, Http, http, job_reads
from devloop.pr_open import LOCAL_TIMEOUT
from devloop.review import feedback as fb

#: The most runs one report reads (one page of GitHub's run listing).
MAX_RUNS = 100
#: The most jobs of one run that are read (one page).
MAX_JOBS = 100
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
WORKFLOW = re.compile(r"[A-Za-z0-9._-]{1,100}\.ya?ml")


@dataclass(frozen=True)
class Timed:
    """One job that ran: its workflow, its name, and its wait and run in seconds."""

    workflow: str
    name: str
    wait: float
    run: float


@dataclass
class Report:
    """What the runs said: the timed jobs, and every job or run left out, with why."""

    runs: int = 0
    timed: list[Timed] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    untimed: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)


def _when(text: object) -> datetime | None:
    """Return GitHub's ``2026-01-02T03:04:05Z`` as a time, or ``None`` when it is not one."""
    if not isinstance(text, str) or not text:
        return None
    try:
        found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None  # a time with no zone is not one


def add_jobs(report: Report, workflow: str, jobs: Sequence[Mapping[str, object]]) -> None:
    """Add one run's jobs to ``report``: timed, skipped or untimed, each named."""
    for job in jobs:
        label = f"{workflow} / {job.get('name') or 'unnamed'}"
        if job.get("conclusion") == "skipped":
            report.skipped.append(label)
            continue
        created, started, completed = (
            _when(job.get(key)) for key in ("created_at", "started_at", "completed_at")
        )
        if created is None or started is None or completed is None:
            report.untimed.append(f"{label} (a time is missing)")
            continue
        wait = (started - created).total_seconds()
        run = (completed - started).total_seconds()
        if wait < 0 or run < 0:
            report.untimed.append(f"{label} (its times run backwards)")
            continue
        report.timed.append(Timed(workflow, str(job.get("name") or "unnamed"), wait, run))


def _p90(values: Sequence[float]) -> float:
    """Return the 90th percentile of ``values`` (nearest rank)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def _cell(text: str) -> str:
    """Return ``text`` as one Markdown table cell: one line, its pipes escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def render(report: Report) -> str:
    """Return the report as Markdown: the table, the share, and every exclusion."""
    read = report.runs - len(report.unread)
    lines = [f"# CI time: {report.runs} completed run(s) listed, {read} read", ""]
    if report.timed:
        lines += [
            "| job | jobs | wait median s | wait p90 s | run median s | run p90 s |",
            "|---|---|---|---|---|---|",
        ]
        groups: dict[str, list[Timed]] = {}
        for one in report.timed:
            groups.setdefault(f"{one.workflow} / {one.name}", []).append(one)
        for label in sorted(groups):
            waits = [one.wait for one in groups[label]]
            runs = [one.run for one in groups[label]]
            lines.append(
                f"| {_cell(label)} | {len(waits)} | {statistics.median(waits):.0f} | "
                f"{_p90(waits):.0f} | {statistics.median(runs):.0f} | {_p90(runs):.0f} |"
            )
        waited = sum(one.wait for one in report.timed)
        ran = sum(one.run for one in report.timed)
        lines += ["", f"Job time: {waited:.0f} s waiting, {ran:.0f} s running"]
        if waited + ran:
            share = 100 * waited / (waited + ran)
            lines[-1] += f" ({share:.0f}% waiting, over {len(report.timed)} job(s))."
            lines.append(
                "Mostly waiting: fewer, larger jobs save the most."
                if share >= 50
                else "Mostly running: running fewer tests on each push saves the most."
            )
        else:
            lines[-1] += f" over {len(report.timed)} job(s): no time measured, no reading."
    else:
        lines.append("No job with its three times: nothing to measure.")
    for title, items in (
        ("Skipped jobs (not counted)", report.skipped),
        ("Jobs without usable times (not counted)", report.untimed),
        ("Runs whose jobs were not read (not counted)", report.unread),
    ):
        lines += ["", f"{title}: {len(items)}"] + [f"- {item}" for item in items]
    lines += ["", "Each run's latest attempt only: jobs of earlier attempts are not read."]
    return "\n".join(lines) + "\n"


def measure(
    repo: str, token: str, runs: int, workflow: str | None, send: Http | None = None
) -> Report:
    """Read the newest ``runs`` completed runs and their jobs into a report.

    Raises:
        FeedbackError: the run listing itself could not be read, or is not a listing.

    """
    budget = job_reads()

    def get(path: str) -> object:
        """Return the JSON of ``GET <api>/<path>`` within this report's budget."""
        url = f"{GITHUB_API}/{path}"
        return fb.request("GET", url, token, send=send or http, budget=budget).data

    where = f"repos/{repo}/actions"
    if workflow is not None:
        where += f"/workflows/{quote(workflow, safe='')}"
    listing = get(f"{where}/runs?status=completed&per_page={runs}")
    found = listing.get("workflow_runs") if isinstance(listing, dict) else None
    if not isinstance(found, list) or not all(isinstance(run, dict) for run in found):
        raise fb.FeedbackError("GitHub's run listing is not in the expected shape")
    report = Report(runs=len(found))
    where_runs = f"repos/{repo}/actions/runs"
    for run in found:
        label = f"{run.get('name') or 'unnamed'} run {run.get('id')}"
        if not isinstance(run.get("id"), int):
            report.unread.append(f"{label} (no run id)")
            continue
        try:
            answer = get(f"{where_runs}/{run['id']}/jobs?filter=latest&per_page={MAX_JOBS}")
        except fb.FeedbackError as error:
            report.unread.append(f"{label} ({error})")
            continue
        jobs = answer.get("jobs") if isinstance(answer, dict) else None
        total = answer.get("total_count") if isinstance(answer, dict) else None
        if not isinstance(jobs, list) or not all(isinstance(job, dict) for job in jobs):
            report.unread.append(f"{label} (its jobs are not in the expected shape)")
        elif total != len(jobs):
            report.unread.append(f"{label} (GitHub counts {total} jobs and listed {len(jobs)})")
        else:
            add_jobs(report, str(run.get("name") or "unnamed"), jobs)
    return report


class SetupError(Exception):
    """The repository could not be found out: a local read did not answer in time."""


def repository(root: Path, given: str | None, env: Mapping[str, str]) -> str | None:
    """Return ``owner/name`` from ``--repo``, ``GITHUB_REPOSITORY`` or the ``origin`` remote.

    ``None`` when there is none (no origin, or not on github.com); a ``git`` or ``ssh -G``
    that does not answer within ``LOCAL_TIMEOUT`` is ``SetupError``, never "no origin".
    """
    text = given or env.get("GITHUB_REPOSITORY", "")
    if not text:
        from devloop.pr_open import HostUnresolved, repo_from_url

        try:
            url = subprocess.run(
                ["git", "-C", str(root), "remote", "get-url", "origin"],
                capture_output=True,
                text=True,
                check=True,
                timeout=LOCAL_TIMEOUT,
            ).stdout.strip()
        except subprocess.TimeoutExpired:
            raise SetupError(
                f"git remote get-url origin did not answer within {LOCAL_TIMEOUT:g}s"
            ) from None
        except (OSError, subprocess.CalledProcessError):
            return None
        try:
            found = repo_from_url(url, run=subprocess.run) or ""
        except HostUnresolved as error:
            raise SetupError(f"origin's host is not known: {error}") from None
        text = found.removeprefix("github.com/") if found.startswith("github.com/") else ""
    return text if REPO.fullmatch(text) and not text.endswith(("/.", "/..")) else None


def main(
    root: Path,
    repo: str | None,
    runs: int,
    workflow: str | None,
    env: Mapping[str, str],
    out: Callable[[str], None] = print,
    err: Callable[[str], None] = print,
    send: Http | None = None,
) -> int:
    """Print the report; 0 read in full, 3 not judged in full, 1 the listing failed, 2 bad setup.

    Bad setup includes a ``git`` that did not answer in time. Not judged in full: a run
    whose jobs were not read, or no time measured at all.
    """
    try:
        found = repository(root, repo, env)
    except SetupError as error:
        err(f"devloop ci-time: {error}")
        return 2
    token = env.get("GITHUB_TOKEN", "")
    if found is None or not token or not 1 <= runs <= MAX_RUNS:
        err(
            "devloop ci-time: needs GITHUB_TOKEN (for example `gh auth token`), a repository "
            f"(--repo owner/name, or an origin on github.com) and 1 <= --runs <= {MAX_RUNS}"
        )
        return 2
    if workflow is not None and not WORKFLOW.fullmatch(workflow):
        err("devloop ci-time: --workflow is a workflow file name, such as ci.yml")
        return 2
    try:
        report = measure(found, token, runs, workflow, send)
    except fb.FeedbackError as error:
        err(f"devloop ci-time: the runs could not be read: {error}")
        return 1
    out(render(report).rstrip("\n"))
    measured = sum(one.wait + one.run for one in report.timed)
    return 3 if report.unread or not measured else 0
