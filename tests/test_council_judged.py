"""Tests that the Council review status judges the files of the head it is posted on.

The identity: a judged change is a pull request's number, its head and the merge base of
that head with its base. The files are read by the two commits of one read of the pull
request, never by its number, so a push between two reads cannot put one head's files
under another head's status. A change GitHub cannot list whole is judged as the strictest
tier, never a lighter one. A head's statuses are read to the end of their list.
"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest
from review_helpers import pull
from test_council_status import BASE, CARD, CARDS, HEAD, MERGE, TIERED, Fake, _publish, _report

from devloop.council import RoleCard, Rules, parse_card, plan, plan_unlisted
from devloop.council_report import bound, parse_report
from devloop.council_status import (
    CONTEXT,
    COULD_NOT_CHECK,
    UNLISTED,
    Api,
    publish,
)
from devloop.pull_reader import Pull
from devloop.review import feedback as fb
from devloop.review.github import Http, Reply
from devloop.review.status_guard import Head

#: A second tier-1 card that no path of these tests summons, under another reviewer.
QUIET = parse_card(
    CARD.replace("name: architect", "name: security")
    .replace('summoned_by: ["**"]', 'summoned_by: ["keys/*"]')
    .replace("reviewer: core", "reviewer: sec"),
    "security",
)
BOTH = {**CARDS, "security": QUIET}
#: A card for tier 2 alone, under a third reviewer.
SECOND = parse_card(
    CARD.replace("name: architect", "name: gtm")
    .replace("tiers: [1, 2]", "tiers: [2]")
    .replace("reviewer: core", "reviewer: gtm"),
    "gtm",
)


def _text(fake: Fake) -> str:
    """Return the text of the one status posted, without what it says was judged."""
    [body] = fake.posted
    read = bound(body["description"])
    assert read is not None
    return read[0]


def _api(fake: Fake) -> Api:
    """Return the status's GitHub calls, answered by ``fake``."""
    return Api("t", "o/r", send=fake, sleep=lambda _: None)


def test_the_files_are_read_by_the_two_commits_of_one_read_of_the_pull_request() -> None:
    """Not by number: a list by number is the list of whatever head it has when asked."""
    fake = Fake(["src/app.py"])
    assert _publish(fake, None) == "pending"
    assert [u.removeprefix("https://api.github.com/repos/o/r/") for u in fake.gets][:2] == [
        "pulls/7",
        f"compare/{BASE}...{HEAD}?per_page=1&page=1",
    ]
    change = _api(fake).change(_api(fake).pull(7))
    assert (change.merge_base, change.paths, change.complete) == (MERGE, ("src/app.py",), True)


class Pushed:
    """A fake GitHub whose pull request gets a new head after any read.

    ``files`` gives each commit's files against the base. A read by number answers the
    head of that moment, as GitHub does; a comparison answers the commit it names.
    """

    def __init__(self, files: dict[str, list[str]], pushes: dict[int, str]) -> None:
        """Start at the first commit of ``files``; after read ``n``, head ``pushes[n]``."""
        self.files, self.pushes = files, pushes
        self.head = next(iter(files))
        self.reads = 0
        self.posted: list[tuple[str, str, str]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request, then apply the push that follows it."""
        if method == "POST":
            assert isinstance(body, dict)
            self.posted.append((url.rsplit("/", 1)[1], body["state"], body["description"]))
            return Reply(201, {})
        try:
            return Reply(200, self._read(url))
        finally:
            self.reads += 1
            self.head = self.pushes.get(self.reads, self.head)

    def _read(self, url: str) -> object:
        """Return the reply to one read as GitHub is now."""
        listed = [{"filename": f} for f in self.files[self.head]]
        if url.endswith("/pulls/7"):
            record = pull(self.head)
            return {**record, "base": {"sha": BASE, **_base(record)}, "commits": 1,
                    "changed_files": len(listed)}  # fmt: skip
        if "/pulls/7/files" in url:
            return listed
        if "/compare/" in url:
            sha = url.split("...")[1].split("?")[0]
            return {
                "total_commits": 1,
                "merge_base_commit": {"sha": MERGE},
                "files": [{"filename": f} for f in self.files[sha]],
            }
        if "/status" in url:
            return {"statuses": [], "total_count": 0}
        raise AssertionError(url)


def _base(record: dict[str, object]) -> dict[str, object]:
    """Return the ``base`` of a pull request record."""
    base = record["base"]
    assert isinstance(base, dict)
    return base


def test_a_push_between_the_reads_cannot_pass_the_earlier_head() -> None:
    """The tier-1 head is judged by its own files, not the docs-only push that followed."""
    world = Pushed({HEAD: ["src/app.py"], "b" * 40: ["docs/a.md"]}, {1: "b" * 40})
    api = Api("t", "o/r", send=world, sleep=lambda _: None)
    verdict = publish(api, 7, lambda: Rules(TIERED, CARDS, "Rules: fixed"), None)
    assert verdict is not None and verdict.state == "pending"
    assert [(sha, state) for sha, state, _ in world.posted] == [(HEAD, "pending")]


@pytest.mark.parametrize("seed", range(40))
def test_no_pass_lands_on_a_commit_whose_own_files_need_a_council(seed: int) -> None:
    """Whatever is pushed, and whenever: a "not required" pass is true of its commit."""
    rng = random.Random(seed)
    commits = {f"{n:x}" * 40: rng.choice([["src/app.py"], ["docs/a.md"]]) for n in range(1, 6)}
    pushes = {n: rng.choice(list(commits)) for n in range(1, 6) if rng.random() < 0.6}
    world = Pushed(commits, pushes)
    api = Api("t", "o/r", send=world, sleep=lambda _: None)
    for _ in range(3):
        publish(api, 7, lambda: Rules(TIERED, CARDS, "Rules: fixed"), None)
    assert world.posted
    for sha, state, _ in world.posted:
        assert (state == "success") == (commits[sha] == ["docs/a.md"])


@pytest.mark.parametrize(
    "limit",
    [{"total_commits": 2}, {"changed_files": 300}, {"changed_files": 2}, {"commits": 3}],
    ids=["other-commits", "too-many-files", "fewer-listed", "more-commits"],
)
def test_a_change_github_cannot_list_whole_is_the_strictest_tier(
    limit: dict[str, int], capsys: pytest.CaptureFixture[str]
) -> None:
    """A docs file is all that is listed, and it is still not "not required"."""
    fake = Fake(["docs/a.md"])
    for name, value in limit.items():
        setattr(fake, name, value)
    assert _publish(fake, None) == "pending"
    assert _text(fake) == f"no council report for aaaaaaa: {UNLISTED}"
    assert "judged as tier 1, to be reviewed by: core. Split" in capsys.readouterr().out


def test_a_change_under_the_limit_that_is_listed_whole_is_judged_by_its_files() -> None:
    fake = Fake([f"docs/{n}.md" for n in range(299)])
    assert _publish(fake, None) == "success"
    full = Fake([f"docs/{n}.md" for n in range(300)])  # all 300 listed: may be cut short
    assert _publish(full, None) == "pending"


def _unlisted(
    text: str | None,
    required: tuple[int, ...] = (1, 2),
    cards: dict[str, RoleCard] | None = None,
) -> tuple[str, str]:
    """Return the state and words for a change that cannot be listed, under two cards."""
    fake = Fake(["docs/a.md"])
    fake.total_commits = 2
    config = replace(TIERED, council=replace(TIERED.council, require_status=required))
    parsed = parse_report(text) if text is not None else None
    found = Rules(config, BOTH if cards is None else cards, "Rules: fixed")
    verdict = publish(_api(fake), 7, lambda: found, parsed)
    read = bound(verdict.description) if verdict is not None else None
    assert verdict is not None and read is not None
    return verdict.state, read[0]


def test_a_change_that_cannot_be_listed_summons_every_reviewer_of_its_tier() -> None:
    """A report from the one reviewer its listed file summons is not enough."""
    assert _unlisted(_report()) == ("pending", "not reviewed by: sec")
    both = _report().replace('["core"]', '["core", "sec"]')
    assert _unlisted(both)[0] == "success"


def test_a_change_that_cannot_be_listed_is_never_lighter_than_its_files_would_be() -> None:
    """A card for tier 2 alone is summoned too: listed whole, a tier-2 file would summon it."""
    cards = {**CARDS, "gtm": SECOND}
    assert _unlisted(_report(), cards=cards) == ("pending", "not reviewed by: gtm")
    assert _unlisted(_report().replace('["core"]', '["core", "gtm"]'), cards=cards)[0] == "success"
    # The tier is the strictest: a report written for tier 2 did not judge it as tier 1.
    lighter = _report().replace("tier: 1", "tier: 2").replace('["core"]', '["core", "gtm"]')
    assert _unlisted(lighter, cards=cards) == (
        "pending",
        "reviewed as tier 2, but the change is tier 1",
    )


def test_the_strictest_tier_is_the_strictest_one_that_needs_a_council() -> None:
    """Tier 2 where only tier 2 does; where none does, nothing is required of any change."""
    said = f"no council report for aaaaaaa: {UNLISTED}"
    assert _unlisted(None, (2,)) == ("pending", said)
    assert _unlisted(_report(), (2,))[0] == "pending"  # the tier-2 plan has both reviewers
    assert _unlisted(None, ()) == ("success", "tier 1: council review not required")


def test_the_plan_of_an_unlisted_change() -> None:
    cards = {**BOTH, "gtm": SECOND}
    assert [r.name for r in plan_unlisted(cards, (1, 2)).roles] == ["architect", "gtm", "security"]
    assert [r.name for r in plan_unlisted(cards, (1,)).roles] == ["architect", "security"]
    assert plan_unlisted(cards, (1, 2)).tier == 1 and plan_unlisted(cards, (2, 3)).tier == 2
    assert plan_unlisted(cards, ()).roles == () and plan_unlisted(cards, ()).tier == 1
    assert plan(cards, [], 1).roles == ()


@pytest.mark.parametrize("state", ["success", "failure"])
def test_ci_keeps_a_verdict_that_stands_on_a_change_it_cannot_list(state: str) -> None:
    fake = Fake(["docs/a.md"], current=state)
    fake.total_commits = 2
    assert _publish(fake, None) == state and fake.posted == []


@pytest.mark.parametrize(
    ("listed", "reported"), [([], 4), (["docs/a.md"], 0)], ids=["none-of-four", "one-of-none"]
)
def test_a_list_that_differs_from_the_reported_count_is_the_strictest_tier(
    listed: list[str], reported: int
) -> None:
    """Fewer or more files than the pull request reports: not "could not check", and no pass."""
    fake = Fake(listed)
    fake.changed_files = reported
    assert _publish(fake, None) == "pending"
    assert _text(fake).endswith(UNLISTED)


@pytest.mark.parametrize(
    "broken",
    [
        {"raw_compare": []},
        {"raw_compare": "no"},
        {"merge_base": None},
        {"merge_base": {"sha": "d" * 39}},
        {"merge_base": {"sha": "D" * 40}},
        {"merge_base": {"sha": "d" * 40 + "\n"}},
        {"total_commits": None},
        {"total_commits": True},
        {"total_commits": "1"},
        {"commits": True},
        {"commits": None},
        {"changed_files": "1"},
        {"changed_files": True},
        {"raw_compare": {"total_commits": 1, "merge_base_commit": {"sha": "d" * 40}}},
    ],
    ids=lambda broken: "-".join(f"{k}={v!r}"[:30] for k, v in broken.items()),
)
def test_a_comparison_that_is_malformed_is_not_judged(broken: dict[str, object]) -> None:
    """Could not check, said on the head: never a tier read from half an answer."""
    fake = Fake(["docs/a.md"])
    for name, value in broken.items():
        setattr(fake, name, value)
    with pytest.raises(fb.FeedbackError, match="cannot be read|does not count"):
        _publish(fake, None)
    assert [(p["state"], p["description"]) for p in fake.posted] == [("failure", COULD_NOT_CHECK)]


@pytest.mark.parametrize("base", [None, "c" * 39, 7, "main"])
def test_a_pull_request_that_names_no_base_commit_is_not_judged(base: object) -> None:
    fake = Fake(["docs/a.md"])
    record = pull(HEAD)
    named = {**record, "base": {**_base(record), "sha": base}, "commits": 1, "changed_files": 1}

    def send(method: str, url: str, token: str, body: object) -> Reply:
        return Reply(200, named) if url.endswith("/pulls/7") else fake(method, url, token, body)

    api = Api("t", "o/r", send=send, sleep=lambda _: None)
    with pytest.raises(fb.FeedbackError, match="names no two full commits"):
        publish(api, 7, lambda: Rules(TIERED, CARDS, "Rules: fixed"), None)
    assert [p["description"] for p in fake.posted] == [COULD_NOT_CHECK]


def test_a_head_that_is_not_a_full_commit_is_compared_with_nothing() -> None:
    fake = Fake(["docs/a.md"])
    with pytest.raises(fb.FeedbackError, match="names no two full commits"):
        _api(fake).change(Pull(7, Head("a" * 39, due=True), BASE, 1, 1))
    assert fake.gets == []


def _statuses(*pages: list[str], total: object = None) -> tuple[Http, list[str]]:
    """Return a sender that answers a head's statuses over ``pages`` of context names."""
    sent: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> Reply:
        sent.append(url)
        page = pages[len(sent) - 1]
        listed = [{"context": c, "state": "success", "description": f"said by {c}"} for c in page]
        data = {"statuses": listed, **({} if total is None else {"total_count": total})}
        more = "https://api.github.com/next" if len(sent) < len(pages) else None
        return Reply(200, data, more)

    return send, sent


def test_a_verdict_past_the_first_hundred_statuses_is_found() -> None:
    """Read as "no status" it was replaced with pending: the list is read to its end."""
    others = [f"check-{n}" for n in range(100)]
    send, sent = _statuses(others, ["late", CONTEXT], total=102)
    found = Api("t", "o/r", send=send, sleep=lambda _: None).current(HEAD)
    assert found is not None and found.description == f"said by {CONTEXT}"
    assert len(sent) == 2 and sent[0].endswith(f"/commits/{HEAD}/status?per_page=100")


def test_a_head_with_no_council_status_is_read_to_the_end_of_its_list() -> None:
    send, sent = _statuses(["a"] * 100, ["b"] * 100, ["c"], total=201)
    assert Api("t", "o/r", send=send, sleep=lambda _: None).current(HEAD) is None
    assert len(sent) == 3


@pytest.mark.parametrize("total", [2, 0, None, "1", True, 1.0])
def test_a_list_of_statuses_that_is_not_whole_is_not_judged(total: object) -> None:
    """Fewer or more than GitHub counts, or no count: a verdict may be among those not listed."""
    send, _ = _statuses(["a"], total=total)
    with pytest.raises(fb.FeedbackError, match="the list is not whole"):
        Api("t", "o/r", send=send, sleep=lambda _: None).current(HEAD)
