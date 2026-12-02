"""Each command makes one budget and every call of the run shares it (decision 0012).

A run that could not check turns to its reserve for the status that says so, and for
the read that decides whether to post it: neither is skipped because the work used up
its time.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from budgets import quiet
from test_base_check import _start
from test_council_status import TIERED
from test_council_status import Fake as CouncilFake

from devloop import base_check, council_status, metrics
from devloop.base_record import Api as BaseApi
from devloop.config import Gate
from devloop.council import Rules
from devloop.council_report import Binding, Verdict, bind
from devloop.gate import reader as gate
from devloop.pull_reader import PullReader
from devloop.repo_read import Reader
from devloop.review import feedback as fb
from devloop.review import github as gh
from devloop.review import labels as lb
from devloop.review.github import TIMEOUT_SECONDS, JobBudget, Reply, Unavailable, job_budget

API = "https://api.github.com"
HEAD, BASE = "a" * 40, "b" * 40
PULL = {
    "state": "open",
    "commits": 1,
    "changed_files": 1,
    "head": {"sha": HEAD, "repo": {"full_name": "o/r"}},
    "base": {"sha": BASE, "ref": "main", "repo": {"full_name": "o/r", "default_branch": "main"}},
}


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
    assert (budget.work.retries, budget.closing.retries) == (gh.JOB_RETRIES, gh.CLOSING_RETRIES)
    budget.work.sleep = budget.closing.sleep = lambda seconds: None
    for number in range(4):
        with pytest.raises(fb.FeedbackError):
            read(api, number)
    assert len(down.sent) == 3 + 3 + 1 + 1  # two retries, two more, then none are left
    assert make(down).budget.work is not budget.work  # another run has its own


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


class Spending:
    """Answers the pull request, uses up the run's work budget, then counts what follows."""

    def __init__(self, work: gh.Budget, statuses: list[dict[str, Any]] | None = None) -> None:
        """Keep the budget to spend and the statuses the head has."""
        self.work, self.statuses = work, statuses or []
        self.sent: list[tuple[str, str, object]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> gh.Reply:
        """Answer one request."""
        if url.endswith("/pulls/7") and not self.sent:
            self.work.spent = self.work.seconds
            self.sent.append((method, url, None))
            return gh.Reply(200, PULL)
        self.sent.append((method, url, body))
        if "/status?" in url:
            return gh.Reply(200, {"statuses": self.statuses, "total_count": len(self.statuses)})
        return gh.Reply(201, {})

    def posts(self) -> list[object]:
        """Return the state of each status posted."""
        return [body["state"] for method, _, body in self.sent if isinstance(body, dict)]


def test_the_gate_reports_from_its_reserve_when_its_work_budget_is_spent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    budget = quiet()
    world = Spending(budget.work)
    api = gate.Api("t", "o/r", "Gate", send=world, budget=budget)
    assert gate.evaluate(api, "o/r", 7, Gate()) == 1
    assert world.posts() == ["failure"] and len(world.sent) == 2  # no read was sent after
    assert budget.closing.used == 0 and "used up" in capsys.readouterr().err


def test_labels_reports_from_its_reserve_when_its_work_budget_is_spent() -> None:
    budget = quiet()
    budget.work.spent = budget.work.seconds
    world = Spending(budget.work)
    api = lb.Github("t", "o/r", send=world, budget=budget)
    with pytest.raises(fb.FeedbackError, match="used up"):
        lb.run(api, 7, "run", {}, ["accepted"], event_sha=HEAD)
    assert world.posts() == ["failure"] and len(world.sent) == 1


def _council(statuses: list[dict[str, Any]]) -> Spending:
    """Run CI's council status with the work budget spent after the first read."""
    budget = quiet()
    world = Spending(budget.work, statuses)
    api = council_status.Api("t", "o/r", send=world, budget=budget)
    with pytest.raises(fb.FeedbackError, match="used up"):
        council_status.publish(api, 7, lambda: pytest.fail("no rules are read"), None, "run")
    return world


def test_the_council_reads_the_standing_verdict_from_its_reserve_and_keeps_it() -> None:
    """A read refused unsent would be taken for "no verdict", and the verdict replaced."""
    said = bind(Verdict("success", "safe: reviewed"), Binding(7, BASE, 1)).description
    standing = {"context": council_status.CONTEXT, "state": "success", "description": said}
    world = _council([standing])
    assert [url.rsplit("/", 1)[1] for _, url, _ in world.sent[1:]] == ["status?per_page=100"]
    assert world.posts() == []


def test_the_council_reports_from_its_reserve_when_no_verdict_stands() -> None:
    world = _council([])
    assert world.posts() == ["failure"] and len(world.sent) == 3


def test_the_base_check_marks_from_its_reserve_when_its_work_budget_is_spent() -> None:
    budget = quiet()
    budget.work.spent = budget.work.seconds
    world = Spending(budget.work)
    api = BaseApi("t", "o/r", send=world, budget=budget)
    with pytest.raises(fb.FeedbackError, match="used up"):
        base_check.judge(api, 7, "synchronize", HEAD, BASE, "main")
    assert world.posts() == ["failure"] and len(world.sent) == 1


class SpentAfter:
    """Answers every request, and uses up the work budget once ``when`` has been answered."""

    def __init__(self, work: gh.Budget, when: Callable[[str, str], bool]) -> None:
        """Keep the budget to spend, and which request spends it."""
        self.work, self.when = work, when
        self.sent: list[tuple[str, str, object]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> gh.Reply:
        """Answer one request; after the one ``when`` names, the work budget is spent."""
        self.sent.append((method, url, body))
        if self.when(method, url):
            self.work.spent = self.work.seconds
        if url.endswith("/pulls/7"):
            return gh.Reply(200, PULL)
        if "/status?" in url:
            return gh.Reply(200, {"statuses": [], "total_count": 0})
        return gh.Reply(201 if method == "POST" else 200, {})

    def posts(self) -> list[tuple[str, object]]:
        """Return the state and description of each status posted."""
        return [(b["state"], b["description"]) for _, _, b in self.sent if isinstance(b, dict)]


def _pull_read(method: str, url: str) -> bool:
    """Spend the work budget once the pull request (the head) has been read."""
    return url.endswith("/pulls/7")


def _pending(method: str, url: str) -> bool:
    """Spend the work budget once the pending status has been posted."""
    return method == "POST"


def _labels(world: SpentAfter, budget: JobBudget) -> None:
    """Run the labels check."""
    lb.run(lb.Github("t", "o/r", send=world, budget=budget), 7, "run", {}, ["accepted"])


def _base(event: str) -> Callable[[SpentAfter, JobBudget], None]:
    """Return a run of the base check after ``event`` on this head."""

    def run(world: SpentAfter, budget: JobBudget) -> None:
        base_check.judge(
            BaseApi("t", "o/r", send=world, budget=budget), 7, event, HEAD, BASE, "main"
        )

    return run


def _too_long(monkeypatch: pytest.MonkeyPatch, budget: JobBudget) -> None:
    """Make the threads' listing too long, after it used up the work budget."""

    def listing(*args: object, **kwargs: object) -> list[Any]:
        budget.work.spent = budget.work.seconds
        raise fb.TooLong("more than 200 requests")

    monkeypatch.setattr(fb, "pr_threads", listing)


#: Every place a run that could not check posts its failure from the reserve, with the
#: work budget used up after the head was read: the run, when it spends, and what it posts.
CLOSING_SITES = [
    (
        "gate",
        lambda w, b: gate.evaluate(
            gate.Api("t", "o/r", "Gate", send=w, budget=b), "o/r", 7, Gate()
        ),
        _pull_read,
        False,
        ["failure"],
    ),
    ("labels", _labels, _pending, False, ["pending", "failure"]),
    ("labels-too-long", _labels, lambda m, u: False, True, ["pending", "failure"]),
    ("base-judged", _base("synchronize"), _pull_read, False, ["failure"]),
    ("base-edited", _base("edited"), _pull_read, False, ["failure"]),
]


@pytest.mark.parametrize(
    ("name", "run", "when", "too_long", "states"), CLOSING_SITES, ids=[s[0] for s in CLOSING_SITES]
)
def test_every_failure_status_is_paid_from_the_reserve(
    name: str,
    run: Callable[[SpentAfter, JobBudget], object],
    when: Callable[[str, str], bool],
    too_long: bool,
    states: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    budget = quiet()
    world = SpentAfter(budget.work, when)
    if too_long:
        _too_long(monkeypatch, budget)
    try:
        run(world, budget)
    except fb.FeedbackError:
        pass
    assert [state for state, _ in world.posts()] == states
    assert budget.work.spent == budget.work.seconds  # the work could pay for nothing more


Sender = Callable[[str, str, str, object], Reply]


class SpendsAt:
    """Passes each request to ``world``, and uses up the work budget once ``at`` are answered.

    A request refused for want of budget is never sent, so ``at`` is the count of requests
    sent before the one that finds the work budget spent.
    """

    def __init__(self, world: Sender, work: gh.Budget, at: int = -1) -> None:
        """Keep the world to ask and the budget to spend (never, with ``at`` of -1)."""
        self.world, self.work, self.at = world, work, at
        self.sent: list[tuple[str, str, object]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request from ``world``; the ``at``-th spends the work budget."""
        self.sent.append((method, url, body))
        reply = self.world(method, url, token, body)
        if len(self.sent) == self.at:
            self.work.spent = self.work.seconds
        return reply

    def posts(self) -> list[tuple[int, str, str]]:
        """Return the place, state and description of each status posted."""
        return [
            (place, str(body["state"]), str(body["description"]))
            for place, (method, url, body) in enumerate(self.sent)
            if method == "POST" and "/statuses/" in url and isinstance(body, dict)
        ]


def _labels_world() -> Sender:
    """Return a GitHub for the labels check: its pending post comes after the head."""
    return SpentAfter(gh.Budget(), lambda m, u: False)


def _run_labels(world: Sender, budget: JobBudget) -> object:
    """Run the labels check."""
    return lb.run(lb.Github("t", "o/r", send=world, budget=budget), 7, "run", {}, ["accepted"])


def _council_world(files: list[str]) -> Callable[[], Sender]:
    """Return a GitHub for CI's council status on a change of ``files``."""
    return lambda: CouncilFake(files)


def _run_council(world: Sender, budget: JobBudget) -> object:
    """Run CI's council status (no report)."""
    api = council_status.Api("t", "o/r", send=world, budget=budget)
    rules = lambda: Rules(TIERED, {}, "Rules: fixed")  # noqa: E731
    return council_status.publish(api, 7, rules, None, "run")


def _base_world() -> Sender:
    """Return a GitHub whose pull request's first Base check job is still to run."""
    return _start(run=False)


def _run_base(world: Sender, budget: JobBudget) -> object:
    """Run the Base check for the opening of the pull request."""
    assert isinstance(world, SpendsAt)
    real = world.world
    assert hasattr(real, "head") and hasattr(real, "base_sha")
    api = BaseApi("t", "o/r", send=world, budget=budget)
    return base_check.judge(api, 7, "opened", real.head, real.base_sha, "main")


#: Each run, and whether the status at risk is its first post (labels: the pending
#: one) or its last (the verdict).
VERDICT_POSTS = [
    ("labels-pending", _labels_world, _run_labels, "first"),
    ("council-pending", _council_world(["src/app.py"]), _run_council, "last"),
    ("council-not-required", _council_world(["docs/a.md"]), _run_council, "last"),
    ("base-opened", _base_world, _run_base, "last"),
]


@pytest.mark.parametrize(
    ("name", "make", "run", "which"), VERDICT_POSTS, ids=[s[0] for s in VERDICT_POSTS]
)
def test_a_status_post_the_work_cannot_pay_for_is_reported_from_the_reserve(
    name: str,
    make: Callable[[], Sender],
    run: Callable[[Sender, JobBudget], object],
    which: str,
) -> None:
    """The work budget runs out just before a status post: the reserve says so.

    A clean run finds where the post is. The same run, with the work budget used up just
    before it, posts a failure from the reserve and fails; it never sends the post again.
    """
    clean = SpendsAt(make(), gh.Budget())
    try:
        run(clean, quiet())
    except fb.FeedbackError:
        pass  # the labels fake reads no threads: only the pending post matters there
    places = [place for place, _, _ in clean.posts()]
    at = places[0] if which == "first" else places[-1]
    budget = quiet()
    world = SpendsAt(make(), budget.work, at)
    with pytest.raises(fb.FeedbackError, match="used up"):
        run(world, budget)
    after = [(state, said) for place, state, said in world.posts() if place >= at]
    assert after and all(state == "failure" for state, _ in after), world.posts()
    assert budget.work.spent == budget.work.seconds


class Landed(CouncilFake):
    """The council's GitHub, where a post lands, its reply is lost, and the work is spent."""

    def __init__(self, files: list[str], work: gh.Budget) -> None:
        """Answer with ``files`` as the change; ``work`` is spent by the post."""
        super().__init__(files)
        self.work = work

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request: a post shows on the head, and its reply never comes."""
        if method != "POST":
            return super().__call__(method, url, token, body)
        assert isinstance(body, dict)
        self.posted.append(body)
        self.current, self.said = body["state"], body["description"]
        self.work.spent = self.work.seconds
        raise Unavailable("GitHub could not be reached (TimeoutError)")


@pytest.mark.parametrize("files", [["src/app.py"], ["docs/a.md"]])
def test_a_council_verdict_that_landed_is_not_replaced_by_could_not_check(
    files: list[str], tmp_path: Path
) -> None:
    """The reply to CI's post is lost and no retry is left: the head shows the verdict."""
    budget = quiet()
    world = Landed(files, budget.work)
    outputs = tmp_path / "output"
    outputs.write_text("", encoding="utf-8")
    api = council_status.Api("t", "o/r", send=world, budget=budget)
    with pytest.raises(fb.FeedbackError):
        council_status.publish(
            api, 7, lambda: Rules(TIERED, {}, "Rules: fixed"), None, "run", str(outputs)
        )
    assert [body["state"] for body in world.posted] == [
        "pending" if files[0][0] == "s" else "success"
    ]
    assert "result=could-not-check" in outputs.read_text()  # the run failed, and says so


def test_a_base_verdict_that_stands_is_not_followed_by_could_not_check() -> None:
    """A run that posted its verdict, then fails on what it could not read, leaves it."""
    world = _start()
    first = world.head
    world.push(**{"app.py": "new head"})
    world.statuses[world.head] = []  # nothing stands: this run posts its verdict (no record)
    world.fail = "/branches-where-head"
    with pytest.raises(fb.FeedbackError):
        world.run("labeled", first, world.base_sha, "main")
    assert [s["state"] for s in world.statuses[world.head]] == ["pending"]
    assert world.said()[1].startswith(base_check.NO_RECORD)  # not COULD_NOT over it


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


class Slow:
    """GitHub failing in passing as a seeded script says, each failure taking ``took`` s."""

    def __init__(self, seed: int, took: float) -> None:
        """Start at time zero."""
        self.rng, self.took, self.now = random.Random(seed), took, 0.0

    def clock(self) -> float:
        """Return the time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Pass ``seconds`` at once."""
        self.now += seconds

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer, or fail after ``took`` seconds: a lost reply or a 502."""
        kind = self.rng.choice(["ok", "ok", "lost", "502"])
        if kind != "ok":
            self.now += self.took
            if kind == "lost":
                raise Unavailable("GitHub could not be reached (TimeoutError)")
            return Reply(502, None)
        if url.endswith("/pulls/7"):
            return Reply(200, PULL)
        if "/status?" in url:
            return Reply(200, {"statuses": [], "total_count": 0})
        return Reply(201 if method == "POST" else 200, [] if method == "GET" else {})


def _short_run(job: str, world: Slow, budget: JobBudget) -> None:
    """Run one short job against ``world`` with ``budget``."""
    if job == "gate":
        gate.evaluate(gate.Api("t", "o/r", "Gate", send=world, budget=budget), "o/r", 7, Gate())
    elif job == "labels":
        lb.run(lb.Github("t", "o/r", send=world, budget=budget), 7, "run", {}, ["accepted"])
    elif job == "council":
        council = council_status.Api("t", "o/r", send=world, budget=budget)
        council_status.publish(council, 7, lambda: pytest.fail("no rules are read"), None, "run")
    else:
        base = BaseApi("t", "o/r", send=world, budget=budget)
        base_check.judge(base, 7, "synchronize", HEAD, BASE, "main")


@pytest.mark.parametrize("job", ["gate", "labels", "council", "base"])
def test_a_short_job_ends_inside_its_step_when_failures_take_one_and_a_half_timeouts(
    job: str,
) -> None:
    """Each failed attempt takes 45 s, not 30: the work is charged that, the run still fits.

    The timeout applies to each socket operation, so one attempt can last longer than it.
    Decision 0012 takes an attempt to end within about 1.5 times the timeout.
    """
    longest = 0.0
    for seed in range(400):
        world = Slow(seed, 1.5 * TIMEOUT_SECONDS)
        try:
            _short_run(job, world, job_budget(world.clock, world.sleep))
        except (fb.FeedbackError, Unavailable):
            pass  # a run that could not check: what it costs is the question here
        longest = max(longest, world.now)
    assert longest <= 300  # the step each short job runs in (test_budget_step_limits.py)
