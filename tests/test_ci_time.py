"""``devloop ci-time``: wait against run time per job, with every job left out named."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from devloop import ci_time
from devloop.ci_time import Report, add_jobs, main, render
from devloop.github_client import Http, Reply

T0 = "2026-12-01T10:00:00Z"


def _job(name: str, created: str, started: str, done: str, **extra: object) -> dict[str, Any]:
    """Return one job as GitHub lists it."""
    times = {"created_at": created, "started_at": started, "completed_at": done}
    return {"name": name, **times, **extra}


def _at(seconds: int) -> str:
    """Return T0 plus ``seconds``, as GitHub writes a time."""
    return f"2026-12-01T10:{seconds // 60:02d}:{seconds % 60:02d}Z"


def test_each_job_is_timed_or_named_with_why_it_was_left_out() -> None:
    report = Report()
    add_jobs(
        report,
        "CI",
        [
            _job("check", _at(0), _at(30), _at(130)),
            _job("lint", _at(0), _at(5), _at(5), conclusion="skipped"),
            _job("docs", _at(0), "", _at(9)),
            _job("odd", _at(50), _at(10), _at(60)),
        ],
    )
    assert [(t.name, t.wait, t.run) for t in report.timed] == [("check", 30.0, 100.0)]
    assert report.skipped == ["CI / lint"]
    assert report.untimed == ["CI / docs (a time is missing)", "CI / odd (its times run backwards)"]


def test_the_report_gives_the_share_waiting_and_counts_every_exclusion() -> None:
    report = Report(runs=2, skipped=["CI / lint"], unread=["CI run 7 (gone)"])
    add_jobs(report, "CI", [_job("a", _at(0), _at(90), _at(100))])
    add_jobs(report, "CI", [_job("a", _at(0), _at(10), _at(20))])
    text = render(report)
    assert "| CI / a | 2 | 50 | 90 | 10 | 10 |" in text
    assert "100 s waiting, 20 s running (83% waiting, over 2 job(s))" in text
    assert "Mostly waiting" in text
    assert "Skipped jobs (not counted): 1\n- CI / lint" in text
    assert "Runs whose jobs were not read (not counted): 1\n- CI run 7 (gone)" in text


def test_a_run_bound_project_is_told_to_select_tests() -> None:
    report = Report(runs=1)
    add_jobs(report, "CI", [_job("tests", _at(0), _at(2), _at(600))])
    assert "Mostly running: running fewer tests" in render(report)


class FakeGitHub:
    """Answers the run listing and each run's jobs; records every URL asked."""

    def __init__(self, jobs: dict[int, Reply]) -> None:
        """Serve runs 1..n, whose jobs replies are ``jobs``."""
        self.jobs = jobs
        self.asked: list[str] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Return the reply for ``url``; only GETs are expected."""
        assert method == "GET" and token == "t" and body is None
        self.asked.append(url)
        if "/jobs?" in url:
            return self.jobs[int(url.split("/runs/")[1].split("/")[0])]
        runs = [{"id": key, "name": "CI"} for key in self.jobs]
        return Reply(200, {"total_count": len(runs), "workflow_runs": runs})


def _run(
    fake: Http, repo: str = "o/r", runs: int = 5, workflow: str | None = None
) -> tuple[int, list[str], list[str]]:
    """Run the command with ``fake`` and return (exit code, printed, errors)."""
    out: list[str] = []
    err: list[str] = []
    env = {"GITHUB_TOKEN": "t"}
    code = main(Path("."), repo, runs, workflow, env, out.append, err.append, fake)
    return code, out, err


def test_a_run_whose_jobs_do_not_add_up_is_not_read_and_the_report_is_partial() -> None:
    good = Reply(200, {"total_count": 1, "jobs": [_job("check", _at(0), _at(1), _at(9))]})
    short = Reply(200, {"total_count": 3, "jobs": []})
    missing = Reply(404, {"message": "Not Found"})
    code, out, _ = _run(FakeGitHub({1: good, 2: short, 3: missing}))
    assert code == 3  # not judged in full: a run was not read
    assert out[0].startswith("# CI time: 3 completed run(s) listed, 1 read")
    assert "CI run 2 (GitHub counts 3 jobs and listed 0)" in out[0]
    assert "- CI run 3 (" in out[0]
    assert "over 1 job(s)" in out[0]


def test_a_full_read_exits_0_and_asks_only_for_completed_runs_of_the_workflow() -> None:
    good = Reply(200, {"total_count": 1, "jobs": [_job("check", _at(0), _at(1), _at(9))]})
    fake = FakeGitHub({1: good})
    code, _, _ = _run(fake, workflow="ci.yml", runs=7)
    assert code == 0
    listing = "/repos/o/r/actions/workflows/ci.yml/runs?status=completed&per_page=7"
    assert fake.asked[0].endswith(listing)
    assert fake.asked[1].endswith("/repos/o/r/actions/runs/1/jobs?filter=latest&per_page=100")


def test_a_listing_that_fails_is_an_error_not_an_empty_report() -> None:
    def refuse(method: str, url: str, token: str, body: object) -> Reply:
        """Refuse every call."""
        return Reply(403, {"message": "no"})

    code, out, _ = _run(FakeGitHub({}))
    assert code == 3 and "No job with its three times" in out[0]  # nothing measured
    code, out, err = _run(refuse)
    assert code == 1 and out == [] and "could not be read" in err[0]


def test_bad_setup_is_refused_before_any_read() -> None:
    fake = FakeGitHub({})
    for code, _, err in (
        _run(fake, repo="not a repo"),
        _run(fake, runs=0),
        _run(fake, runs=101),
        _run(fake, workflow="../x.yml"),
    ):
        assert code == 2 and err
    assert fake.asked == []


def test_no_time_at_all_gives_no_reading() -> None:
    report = Report(runs=1)
    add_jobs(report, "CI", [_job("x", _at(0), _at(0), _at(0))])
    text = render(report)
    assert "no time measured, no reading" in text and "Mostly" not in text
    assert "latest attempt only" in text


def test_the_90th_percentile_is_the_nearest_rank() -> None:
    from devloop.ci_time import _p90

    assert _p90([5.0]) == 5.0
    assert _p90([float(n) for n in range(1, 11)]) == 9.0
    assert _p90([float(n) for n in range(1, 21)]) == 18.0
    assert _p90([float(n) for n in range(10, 0, -1)]) == 9.0  # order does not matter


def test_jobs_that_all_measured_zero_time_are_not_judged() -> None:
    zero = Reply(200, {"total_count": 1, "jobs": [_job("check", _at(0), _at(0), _at(0))]})
    code, out, _ = _run(FakeGitHub({1: zero}))
    assert code == 3 and "no time measured" in out[0]


def test_a_job_name_with_a_pipe_or_a_line_break_stays_in_its_cell() -> None:
    report = Report(runs=1)
    add_jobs(report, "CI", [_job("Python | 3.12\nlinux", _at(0), _at(10), _at(20))])
    (row,) = [line for line in render(report).splitlines() if line.startswith("| CI /")]
    assert row == "| CI / Python \\| 3.12 linux | 1 | 10 | 10 | 10 | 10 |"


def test_a_time_with_no_zone_is_untimed_not_a_crash() -> None:
    report = Report()
    add_jobs(report, "CI", [_job("x", "2026-12-01T10:00:00", _at(10), _at(20))])
    assert report.timed == [] and report.untimed == ["CI / x (a time is missing)"]


def test_a_git_that_hangs_is_a_setup_error_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled ``git remote get-url`` stops within the bound and says so, not "no origin"."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").write_text("#!/bin/sh\nexec sleep 10\n", encoding="utf-8")
    (bin_dir / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}")
    monkeypatch.setattr(ci_time, "LOCAL_TIMEOUT", 0.5)
    fake = FakeGitHub({})
    err: list[str] = []
    started = time.monotonic()
    code = main(tmp_path, None, 5, None, {"GITHUB_TOKEN": "t"}, print, err.append, fake)
    assert time.monotonic() - started < 5
    assert code == 2 and fake.asked == []
    assert err == ["devloop ci-time: git remote get-url origin did not answer within 0.5s"]
