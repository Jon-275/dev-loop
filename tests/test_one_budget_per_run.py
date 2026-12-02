"""Each command makes one budget and every call of the run shares it (decision 0012)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from devloop import council_status, metrics
from devloop.base_record import Api as BaseApi
from devloop.gate import reader as gate
from devloop.pull_reader import PullReader
from devloop.repo_read import Reader
from devloop.review import feedback as fb
from devloop.review import github as gh
from devloop.review import labels as lb

API = "https://api.github.com"


class Down:
    """GitHub answering 502 to everything, counting what it was sent."""

    def __init__(self) -> None:
        """Start with nothing sent."""
        self.sent: list[tuple[str, str]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> gh.Reply:
        """Count the request and fail it."""
        self.sent.append((method, url))
        return gh.Reply(502, None)


#: Each command's GitHub object, made as the command makes it (no budget passed), and
#: a read through it.
READERS: list[tuple[str, Callable[[gh.Http], Any], Callable[[Any, int], object]]] = [
    ("gate", lambda send: gate.Api("t", "o/r", "Gate", send=send), lambda a, n: a.get(f"x/{n}")),
    ("labels", lambda send: lb.Github("t", "o/r", send=send), lambda a, n: a.get(f"{API}/{n}")),
    ("labels-head", lambda send: lb.Github("t", "o/r", send=send), lambda a, n: a.head(n)),
    ("labels-threads", lambda send: lb.Github("t", "o/r", send=send), lambda a, n: a.threads(n)),
    ("pull", lambda send: PullReader("t", "o/r", send=send), lambda a, n: a.pull(n)),
    ("council", lambda send: council_status.Api("t", "o/r", send=send), lambda a, n: a.pull(n)),
    ("base", lambda send: BaseApi("t", "o/r", send=send), lambda a, n: a.pull(n)),
]


@pytest.mark.parametrize(("name", "make", "read"), READERS, ids=[r[0] for r in READERS])
def test_the_reads_of_one_run_share_its_four_retries(
    name: str, make: Callable[[gh.Http], Any], read: Callable[[Any, int], object]
) -> None:
    down = Down()
    api = make(down)  # one object, as one run has; its budget is the default
    budget = api.budget
    assert (budget.retries, budget.seconds) == (gh.JOB_RETRIES, gh.JOB_SECONDS)
    budget.sleep = lambda seconds: None
    for number in range(4):
        with pytest.raises(fb.FeedbackError):
            read(api, number)
    assert len(down.sent) == 3 + 3 + 1 + 1  # two retries, two more, then none are left
    assert make(down).budget is not budget  # another run has its own


def test_the_settings_reads_share_one_budget_and_stay_not_judged() -> None:
    down = Down()
    reader = Reader("t", down)
    assert (reader.budget.retries, reader.budget.seconds) == (gh.JOB_RETRIES, gh.JOB_SECONDS)
    reader.budget.sleep = lambda seconds: None
    answers = [reader.get(f"repos/o/r/x/{number}") for number in range(4)]
    assert len(down.sent) == 8 and all(answer.status == 502 for answer in answers)
    reader.budget.spent = reader.budget.seconds
    unsent = reader.get("repos/o/r/actions/permissions")
    assert len(down.sent) == 8 and unsent.data is None
    assert "this run's time for its failures is used up" in unsent.reason


def test_the_feedback_loop_shares_six_retries_over_its_reads() -> None:
    down = Down()
    budget = gh.Budget(sleep=lambda seconds: None)
    for _ in range(5):
        with pytest.raises(fb.FeedbackError):
            fb.recent_merged_prs("t", "o/r", send=down, budget=budget)
    assert len(down.sent) == 3 + 3 + 3 + 1 + 1 and budget.used == 6


def test_collect_makes_one_budget_for_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[gh.Budget] = []

    def listing(*args: object, budget: gh.Budget, **more: object) -> list[int]:
        seen.append(budget)
        return [1] if len(seen) == 1 else []

    monkeypatch.setattr(fb, "recent_merged_prs", listing)
    monkeypatch.setattr(fb, "pr_threads", listing)
    fb.collect("t", "o/r", {}, {}, ["accepted"])
    assert len(seen) == 2 and seen[0] is seen[1]
    assert (seen[0].retries, seen[0].seconds) == (6, 180.0)


def test_metrics_makes_one_budget_for_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[gh.Budget] = []

    def graphql(token: str, text: str, variables: object, *, budget: gh.Budget) -> dict[str, Any]:
        seen.append(budget)
        raise fb.FeedbackError("stop here") if len(seen) > 1 else fb.TooLong("once more")

    def twice(query: metrics.Query, *args: object) -> list[Any]:
        for _ in range(2):
            try:
                query("query { x }", {})
            except fb.TooLong:
                continue
        return []

    monkeypatch.setattr(fb, "graphql", graphql)
    monkeypatch.setattr(metrics, "merged_pull_requests", twice)
    (tmp_path / "devloop.toml").write_text('[framework]\nversion = "0.13"\n', encoding="utf-8")
    env = {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"}
    assert metrics.main(tmp_path, 1, None, env) == 1
    assert len(seen) == 2 and seen[0] is seen[1]
    assert (seen[0].retries, seen[0].seconds) == (6, 180.0)
