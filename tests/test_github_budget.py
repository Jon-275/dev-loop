"""One budget per run: what any sequence of GitHub failures can cost, and what is sent.

Invariants (decision 0012), each attempt taken to return within the 30 s timeout:

- B1. A budget never spends more than its seconds or its retries.
- B2. A short job's failures cost at most its work budget plus its reserve; each call
  on the reserve after the first may add one attempt.
- B3. Every call on the reserve is sent at least once, whatever the work budget's state,
  and at most twice.
- B4. A write that is not a commit status is sent exactly once.
- B5. A call returns a reply GitHub sent, or raises: a spent budget makes up no answer.
- C1. A status post that looks before it repeats (the council's) is sent again only
  after a read that said to send it again.
"""

from __future__ import annotations

import random
from collections.abc import Callable

import pytest

from devloop import github_client as hc
from devloop.review import feedback as fb
from devloop.review import github as gh
from devloop.review.model import ReviewError

API = "https://api.github.com/repos/o/r"
SHA = "a" * 40


class World:
    """A clock, and a GitHub that fails as a seeded script says, each attempt taking time."""

    def __init__(self, seed: int, *, down: float) -> None:
        """Start at time zero; ``down`` is the share of attempts that fail in passing."""
        self.rng = random.Random(seed)
        self.down = down
        self.now = 0.0
        self.slept = 0.0
        #: Time of attempts that failed in passing, by whether a budget pays for the call.
        self.failed = {"budgeted": 0.0, "write": 0.0}
        self.sent: dict[str, int] = {}
        self.replies: list[hc.Reply] = []

    def clock(self) -> float:
        """Return the time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Pass ``seconds`` at once, and count them."""
        self.now += seconds
        self.slept += seconds

    def send(self, method: str, url: str, token: str, body: object) -> hc.Reply:
        """Take up to the timeout, then answer, fail in passing or lose the reply."""
        key = str(body["id"]) if isinstance(body, dict) and "id" in body else url
        self.sent[key] = self.sent.get(key, 0) + 1
        took = self.rng.uniform(0.0, hc.TIMEOUT_SECONDS)
        self.now += took
        kind = "write" if key.startswith("write") else "budgeted"
        roll = self.rng.random()
        if roll < self.down / 2:
            self.failed[kind] += took
            raise hc.Unavailable("lost")
        if roll < self.down:
            self.failed[kind] += took
            return hc.Reply(self.rng.choice(sorted(hc.TRANSIENT_STATUS)), None)
        reply = hc.Reply(404 if roll > 0.97 else 200, {"n": len(self.replies)})
        self.replies.append(reply)
        return reply


def _looked(world: World, rng: random.Random, name: str, budget: gh.Budget) -> Callable[[], None]:
    """Return a post of status ``name`` that reads before it repeats, and checks C1."""
    again = [0]

    def look() -> str | None:
        """Read the head, as the council does, and say at random whether to send again."""
        fb.request("GET", f"{API}/commits/{name}/status", "t", send=world.send, budget=budget)
        if rng.random() < 0.5:
            return "kept"
        again[0] += 1
        return None

    def post() -> None:
        """Post, then check the status was sent at most once per read that allowed it."""
        try:
            fb.post_status("o/r", SHA, {"id": name}, "t", send=world.send, budget=budget, look=look)
        finally:
            assert world.sent.get(name, 0) <= again[0] + 1  # C1

    return post


def _run(seed: int) -> None:
    """Play one random short job to its end and check where it ends."""
    rng = random.Random(seed)
    world = World(seed, down=rng.choice([0.0, 0.2, 0.6, 0.9, 1.0]))
    budget = gh.job_budget(world.clock, world.sleep)
    writes = 0
    for step in range(rng.randint(1, 25)):
        kind = rng.choice(["read", "read", "status", "looked", "write"])
        try:
            if kind == "looked":
                _looked(world, rng, f"looked-{step}", budget.work)()
                continue
            if kind == "read":
                url = f"{API}/pulls/{step}"
                reply = fb.request("GET", url, "t", send=world.send, budget=budget.work)
            elif kind == "status":
                body = {"id": f"status-{step}"}
                fb.post_status("o/r", SHA, body, "t", send=world.send, budget=budget.work)
                continue
            else:
                writes += 1
                body = {"id": f"write-{step}"}
                url = f"{API}/issues/1/comments"
                reply = fb.request("POST", url, "t", body, send=world.send, budget=budget.work)
            assert any(reply is real for real in world.replies) and reply.status < 400  # B5
        except fb.FeedbackError:
            if rng.random() < 0.7:  # most commands stop at the first failed call
                break
    before = world.failed["budgeted"] + world.slept
    assert budget.work.spent <= gh.JOB_SECONDS and budget.work.used <= gh.JOB_RETRIES  # B1
    assert before <= gh.JOB_SECONDS + 1e-6  # the same, measured by the world

    last = budget.closed()
    calls = rng.randint(1, 3)
    for number in range(calls):
        body = {"id": f"closing-{number}"}
        try:
            if rng.random() < 0.5:
                _looked(world, rng, body["id"], last.work)()
            else:
                fb.post_status("o/r", SHA, body, "t", send=world.send, budget=last.work)
        except fb.FeedbackError:
            pass
        assert 1 <= world.sent[f"closing-{number}"] <= gh.CLOSING_RETRIES + 1  # B3
    spent = world.failed["budgeted"] + world.slept - before
    extra = (calls - 1) * hc.TIMEOUT_SECONDS
    assert spent <= gh.CLOSING_SECONDS + extra + 1e-6  # B2
    assert budget.closing.used <= gh.CLOSING_RETRIES
    sent_writes = [n for key, n in world.sent.items() if key.startswith("write")]
    assert sent_writes == [1] * writes  # B4: each sent, and sent once
    assert all(n <= len(gh.RETRY_WAITS) + 1 for n in world.sent.values())


@pytest.mark.parametrize("block", range(8))
def test_no_sequence_of_failures_takes_a_run_past_its_budget(block: int) -> None:
    for seed in range(block * 250, (block + 1) * 250):
        _run(seed)


def test_the_numbers_are_the_owners_and_the_reserve_affords_one_retry() -> None:
    budget = gh.job_budget()
    assert (budget.work.retries, budget.work.seconds) == (4, 120.0)
    assert (budget.closing.retries, budget.closing.seconds) == (1, 75.0)
    assert budget.closing.reserve and not budget.work.reserve
    assert budget.work is not budget.closing
    # Two attempts that time out and the wait between them: the reserve's one retry fits.
    assert gh.CLOSING_SECONDS == 2 * hc.TIMEOUT_SECONDS + gh.RETRY_WAITS[0]
    assert (gh.Budget().retries, gh.Budget().seconds) == (6, 180.0)  # feedback, metrics, review


def _down(world: World) -> hc.Http:
    """Return a sender that always answers 502 after ten seconds."""

    def send(method: str, url: str, token: str, body: object) -> hc.Reply:
        world.sent[url] = world.sent.get(url, 0) + 1
        world.now += 10.0
        return hc.Reply(502, None)

    return send


def test_a_run_with_github_down_stops_asking_and_says_so_on_standard_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Twelve reads used to wait 45 s each; one budget stops them inside 120 s."""
    world = World(0, down=1.0)
    budget = gh.job_reads(world.clock, world.sleep)
    errors: list[str] = []
    for number in range(12):
        with pytest.raises(fb.FeedbackError) as caught:
            url = f"{API}/pulls/{number}"
            fb.request("GET", url, "t", send=_down(world), budget=budget)
        errors.append(str(caught.value))
    assert world.now <= gh.JOB_SECONDS and budget.spent <= gh.JOB_SECONDS
    # 75 s on the first read; one attempt each for the next two; then nothing is sent.
    assert [world.sent.get(f"{API}/pulls/{n}", 0) for n in range(12)] == [3, 1, 1] + [0] * 9
    assert errors[3] == (
        "GitHub could not be read: GitHub was not asked: this run's time for its "
        "failures is used up (2 of 4 retries, 95 s of 120 s)"
    )
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines() == [
        "GitHub is unavailable (502, attempt 1 of 3); retrying in 15 s (retry 1 of 4 in this run)",
        "GitHub is unavailable (502, attempt 2 of 3); retrying in 30 s (retry 2 of 4 in this run)",
        "GitHub is unavailable (502); this run's retries are used up "
        "(2 of 4 retries, 85 s of 120 s)",
        "GitHub is unavailable (502); this run's retries are used up "
        "(2 of 4 retries, 95 s of 120 s)",
    ]
    assert "http" not in printed.err and "::" not in printed.err


def test_a_spent_budget_is_not_a_failure_that_may_pass() -> None:
    """Nothing was sent: a caller that looks before sending again must not think it was."""
    assert not issubclass(hc.Spent, hc.Unavailable) and issubclass(hc.Spent, ReviewError)


def test_a_write_is_sent_once_even_when_the_budget_is_spent() -> None:
    world = World(0, down=0.0)
    budget = gh.job_reads(world.clock, world.sleep)
    budget.spent = budget.seconds
    reply = fb.request("POST", f"{API}/issues/1/comments", "t", {}, send=world.send, budget=budget)
    assert reply.status == 200 and sum(world.sent.values()) == 1


def test_the_reserve_sends_a_first_attempt_whatever_it_has_spent() -> None:
    world = World(0, down=0.0)
    closing = gh.job_budget(world.clock, world.sleep).closing
    closing.spent = closing.seconds
    fb.post_status("o/r", SHA, {"state": "failure"}, "t", send=world.send, budget=closing)
    assert sum(world.sent.values()) == 1


def test_the_reserve_keeps_its_retry_when_github_times_out_a_little_late() -> None:
    """An attempt is charged the 30 s timeout at most, so 75 s still holds one retry."""
    world = World(0, down=0.0)
    closing = gh.job_budget(world.clock, world.sleep).closing
    replies = iter([gh.Reply(502, None), gh.Reply(201, {})])

    def late(method: str, url: str, token: str, body: object) -> gh.Reply:
        world.sent[url] = world.sent.get(url, 0) + 1
        world.now += gh.TIMEOUT_SECONDS + 0.2
        return next(replies)

    fb.post_status("o/r", SHA, {"state": "failure"}, "t", send=late, budget=closing)
    assert sum(world.sent.values()) == 2 and closing.used == 1
    assert closing.spent == gh.TIMEOUT_SECONDS + gh.RETRY_WAITS[0]  # not 30.2 s


def test_the_work_is_charged_the_whole_time_of_a_late_timeout() -> None:
    """The timeout is per socket operation: a work budget pays what the attempt took."""
    world = World(0, down=0.0)
    work = gh.job_budget(world.clock, world.sleep).work
    replies = iter([gh.Reply(502, None), gh.Reply(200, {})])

    def late(method: str, url: str, token: str, body: object) -> gh.Reply:
        world.now += 45.0
        return next(replies)

    assert gh.retrying(late, work, lambda line: None)("GET", API, "t", None).status == 200
    assert work.used == 1 and work.spent == 45.0 + 15.0


def test_a_status_is_not_sent_again_when_the_read_before_it_used_the_time() -> None:
    """The read before a repeat is paid from the same budget; a repeat must still fit."""
    world = World(0, down=0.0)
    budget = gh.job_reads(world.clock, world.sleep)

    def look() -> str | None:
        """Stand for a read that failed in passing before it was answered."""
        budget.spent += 80.0
        return None

    with pytest.raises(fb.FeedbackError, match="not sent again"):
        fb.post_status("o/r", SHA, {}, "t", send=_down(world), budget=budget, look=look)
    assert sum(world.sent.values()) == 1 and budget.spent <= gh.JOB_SECONDS


def test_a_status_that_looks_before_it_repeats_counts_its_retry() -> None:
    """The read before a repeat is a retry of the run, as a read's own retry is."""
    world = World(0, down=0.0)
    budget = gh.job_reads(world.clock, world.sleep)
    replies = iter([gh.Reply(502, None), gh.Reply(201, {})])

    def flaky(method: str, url: str, token: str, body: object) -> gh.Reply:
        world.now += 45.0
        return next(replies)

    done = fb.post_status("o/r", SHA, {}, "t", send=flaky, budget=budget, look=lambda: None)
    assert done == "posted" and budget.used == 1
    assert budget.spent == 45.0 + 15.0  # the work pays it all
