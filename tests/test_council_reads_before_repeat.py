"""CI's council status is never sent again blind (decision 0012, answer 4).

States. CI posts a status (pending, a pass where no council is needed, or "could not
check"); its reply may be lost after GitHub made it; a maintainer may post a council's
verdict at any moment. Invariant C1: CI sends its status a second time only after a
read, made after the first try, showed neither that status nor a verdict CI keeps; a
failed read ends the run with only "could not check" sent after it, from the reserve.
A maintainer's own post is still sent
again blind, so its verdict ends on top.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from budgets import quiet
from test_council_status import CARDS, MERGE, TIERED, Fake, _outputs, _report

from devloop.council import Rules
from devloop.council_report import NOT_REQUIRED, parse_report
from devloop.council_status import COULD_NOT_CHECK, Api, publish
from devloop.github_client import Reply, Unavailable
from devloop.review import feedback as fb

VERDICT = f"safe: P0 0, P1 0, P2 0, P3 0 [#7 base {MERGE} tier 1]"


class Flaky(Fake):
    """A fake GitHub whose status posts follow a script, and where a maintainer may post.

    Each post takes the next word of ``script``: ``ok`` (made, answered), ``made``
    (made, reply lost), ``lost`` (not made, reply lost) or ``502`` (not made). A post
    that is made becomes the head's status. With ``verdict_after`` set, the maintainer's
    verdict lands right after that many posts.
    """

    def __init__(self, script: list[str], verdict_after: int | None = None) -> None:
        """Answer a tier-1 change with no status on the head yet."""
        super().__init__(["src/app.py"])
        self.script, self.verdict_after = script, verdict_after
        self.sends: list[dict[str, object]] = []
        self.status_reads = 0
        self.fail_reads_after: int | None = None
        #: The verdict the maintainer posts: a council's, for #7 at tier 1.
        self.verdict = VERDICT

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request, posts by the script."""
        if "/status" in url and method == "GET" and "/statuses/" not in url:
            self.status_reads += 1
            if self.fail_reads_after is not None and self.status_reads > self.fail_reads_after:
                return Reply(403, {"message": "no"})
        if method != "POST":
            return super().__call__(method, url, token, body)
        assert isinstance(body, dict)
        self.sends.append(body)
        word = self.script.pop(0) if self.script else "ok"
        if word in ("ok", "made"):
            super().__call__(method, url, token, body)
            self.current, self.said = str(body["state"]), str(body["description"])
        if len(self.sends) == self.verdict_after:
            self.current, self.said = "success", self.verdict
        if word == "ok":
            return Reply(201, {})
        if word == "502":
            return Reply(502, None)
        raise Unavailable("lost")


def _ci(fake: Flaky, tmp_path: Path, report: str | None = None) -> tuple[str, dict[str, str]]:
    """Publish for #7 with CI's settings; return the state decided and the outputs."""
    outputs, read = _outputs(tmp_path)
    api = Api("t", "o/r", send=fake, budget=quiet())
    found = parse_report(report) if report is not None else None
    rules = lambda: Rules(TIERED, CARDS, "Rules: fixed")  # noqa: E731
    verdict = publish(api, 7, rules, found, "run", outputs)
    assert verdict is not None
    return verdict.state, read()


def test_a_lost_pending_is_not_sent_over_a_verdict_posted_meanwhile(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The case behind the answer: a blind repeat would put pending over the verdict."""
    fake = Flaky(["made"], verdict_after=1)
    state, outputs = _ci(fake, tmp_path)
    assert len(fake.sends) == 1 and (fake.current, fake.said) == ("success", VERDICT)
    assert state == "success" and outputs["result"] == "kept"
    err = capsys.readouterr().err
    assert "reading the head in 15 s before sending it again" in err
    assert "The status was not sent again: kept" in err


def test_a_lost_pending_that_was_made_is_not_sent_again(tmp_path: Path) -> None:
    fake = Flaky(["made"])
    state, outputs = _ci(fake, tmp_path)
    assert len(fake.sends) == 1 and fake.current == "pending"
    assert state == "pending" and outputs["result"] == "posted"


@pytest.mark.parametrize("word", ["lost", "502"])
def test_a_lost_pending_that_was_not_made_is_sent_again_after_the_read(
    word: str, tmp_path: Path
) -> None:
    fake = Flaky([word])
    reads = fake.status_reads
    state, outputs = _ci(fake, tmp_path)
    assert len(fake.sends) == 2 and fake.current == "pending"
    assert fake.status_reads == reads + 2  # the run's own read, and the read before the repeat
    assert state == "pending" and outputs["result"] == "posted"


def test_a_read_that_fails_before_the_repeat_sends_only_could_not_check_after(
    tmp_path: Path,
) -> None:
    fake = Flaky(["lost"])
    fake.fail_reads_after = 1  # the run's own read works; the one before the repeat does not
    with pytest.raises(fb.FeedbackError):
        _ci(fake, tmp_path)
    assert [s["description"] for s in fake.sends[1:]] == [COULD_NOT_CHECK]  # never pending


def test_a_maintainer_s_report_is_sent_again_blind_so_it_ends_on_top(tmp_path: Path) -> None:
    fake = Flaky(["made"])
    reads = fake.status_reads
    state, outputs = _ci(fake, tmp_path, _report())
    assert [s["state"] for s in fake.sends] == ["success", "success"]
    assert fake.status_reads == reads  # nothing read before the repeat
    assert state == "success" and outputs["result"] == "posted"


def test_could_not_check_is_not_sent_again_over_a_verdict_posted_meanwhile(
    tmp_path: Path,
) -> None:
    fake = Flaky(["made"], verdict_after=1)
    fake.fail = "/compare/"  # the change cannot be read: the run could not check
    with pytest.raises(fb.FeedbackError):
        _ci(fake, tmp_path)
    assert [s["description"] for s in fake.sends] == [COULD_NOT_CHECK]
    assert (fake.current, fake.said) == ("success", VERDICT)


def test_could_not_check_lost_and_not_made_is_sent_again(tmp_path: Path) -> None:
    fake = Flaky(["lost"])
    fake.fail = "/compare/"
    with pytest.raises(fb.FeedbackError):
        _ci(fake, tmp_path)
    assert [s["description"] for s in fake.sends] == [COULD_NOT_CHECK] * 2
    assert fake.current == "failure"


def test_a_lost_pass_where_no_council_is_needed_is_sent_again_over_a_verdict(
    tmp_path: Path,
) -> None:
    """CI keeps a verdict only instead of its pending; its "not required" pass is posted."""
    fake = Flaky(["lost"], verdict_after=1)
    fake.files = ["docs/guide.md"]  # tier 3: no council needed
    fake.verdict = f"safe: P0 0, P1 0, P2 0, P3 0 [#7 base {MERGE} tier 3]"
    state, outputs = _ci(fake, tmp_path)
    assert len(fake.sends) == 2 and NOT_REQUIRED in fake.said
    assert state == "success" and outputs["result"] == "posted"
