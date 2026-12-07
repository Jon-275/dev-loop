"""Tests that every Council review status says what it judged, and CI keeps only a match.

The identity: a judged change is a pull request's number, its head and the merge base of
that head with its base. The head is the commit the status sits on; the description ends
with the rest, ``[#<number> base <merge base> tier <tier>]``, written and read by one
pair of functions. CI keeps a success or failure on a head only when it is a council's
verdict for the change CI computes now. Anything else is judged again: a status with no
binding, another pull request's, one judged against another merge base or tier.
"""

from __future__ import annotations

import random

import pytest
from budgets import quiet
from review_helpers import pull
from test_council_status import CARD, CARDS, HEAD, MERGE, TIERED, Fake, _publish, _report

from devloop.council import CouncilError, Rules, parse_card
from devloop.council_report import (
    DESCRIPTION_LIMIT,
    Binding,
    ReportError,
    Verdict,
    bind,
    bound,
    parse_report,
)
from devloop.council_status import COULD_NOT_CHECK, UNLISTED, Api, covers, publish
from devloop.github_client import Reply
from devloop.review import feedback as fb

J = Binding(7, MERGE, 1)
TAIL = f" [#7 base {MERGE} tier 1]"
SAFE = "safe: P0 0, P1 0, P2 0, P3 0"


def test_a_description_ends_with_what_was_judged_and_reads_back() -> None:
    said = bind(Verdict("success", SAFE), J)
    assert said == Verdict("success", SAFE + TAIL)
    assert bound(said.description) == (SAFE, J)


@pytest.mark.parametrize("seed", range(30))
def test_the_text_is_cut_to_fit_and_the_binding_never(seed: int) -> None:
    """Whatever the text holds, a look-alike binding included, the last one is the judge's."""
    rng = random.Random(seed)
    forged = f" [#{rng.randint(1, 99)} base {'e' * 40} tier {rng.randint(1, 3)}]"
    text = "".join(rng.choice(["safe: ", "é", "x" * rng.randint(1, 90), forged]) for _ in range(4))
    judged = Binding(rng.choice([1, 7, 10**9]), rng.choice([MERGE, "0" * 40]), rng.randint(1, 3))
    said = bind(Verdict("pending", text), judged).description
    assert len(said) <= DESCRIPTION_LIMIT
    read = bound(said)
    assert read is not None and read[1] == judged
    assert text.startswith(read[0].removesuffix("…"))


@pytest.mark.parametrize(
    "said",
    [
        SAFE,
        "",
        TAIL.strip(),  # no text before it
        SAFE + TAIL + " and more",
        SAFE + TAIL + "\n",
        SAFE + "\nmore" + TAIL,
        SAFE + TAIL.replace("#7", "#07"),
        SAFE + TAIL.replace("#7", "#0"),
        SAFE + TAIL.replace("#7", "#٧"),  # a digit, but not an ASCII one
        SAFE + TAIL.replace("#7", "7"),
        SAFE + TAIL.replace(MERGE, MERGE[:39]),
        SAFE + TAIL.replace(MERGE, MERGE.upper()),
        SAFE + TAIL.replace(MERGE, "main"),
        SAFE + TAIL.replace("tier 1", "tier 4"),
        SAFE + TAIL.replace("tier 1", "tier １"),
        SAFE + TAIL.replace(" [", "[", 1),
    ],
)
def test_a_description_that_is_not_exactly_text_and_binding_says_nothing(said: str) -> None:
    assert bound(said) is None


@pytest.mark.parametrize(
    ("text", "judged"),
    [
        ("", J),
        ("safe:\nmore", J),
        (SAFE, Binding(7, MERGE, 4)),
        (SAFE, Binding(7, MERGE, 0)),
        (SAFE, Binding(7, "d" * 64, 1)),
        (SAFE, Binding(0, MERGE, 1)),
        (SAFE, Binding(10**83, MERGE, 1)),
    ],
)
def test_what_would_not_read_back_is_never_written(text: str, judged: Binding) -> None:
    """One pair: nothing is posted that the reader would not take as this text and binding."""
    with pytest.raises(ReportError, match="cannot be written"):
        bind(Verdict("success", text), judged)


def test_devloop_s_own_texts_fit_beside_the_binding() -> None:
    """Only a list of reviewers can be cut: any other text is whole up to pull request 9,999,999."""
    texts = [
        "no council report for aaaaaaa (tier 1)",
        f"no council report for aaaaaaa: {UNLISTED}",
        "the report judged aaaaaaa, not the head bbbbbbb: run a delta check",
        "the report judged against base aaaaaaa, not bbbbbbb: run a delta check",
        "not safe: base not named, P0 100, P1 100, P2 100, P3 100",
        "the report is for #9999998, not #9999999",
        "reviewed as tier 3, but the change is tier 1",
        "tier 3: council review not required",
        "not safe: P0 100, P1 100, P2 100, P3 100",
    ]
    for text in texts:
        said = bind(Verdict("pending", text), Binding(9_999_999, MERGE, 1)).description
        assert bound(said) == (text, Binding(9_999_999, MERGE, 1)), text


@pytest.mark.parametrize(
    ("files", "text"),
    [(["src/app.py"], None), (["docs/a.md"], None), (["src/app.py"], _report())],
    ids=["pending", "not-required", "report"],
)
def test_every_status_devloop_posts_for_a_change_it_read_says_what_it_judged(
    files: list[str], text: str | None
) -> None:
    fake = Fake(files)
    _publish(fake, text)
    tier = 1 if files == ["src/app.py"] else 3
    [body] = fake.posted
    read = bound(body["description"])
    assert read is not None and read[1] == Binding(7, MERGE, tier)


def test_a_change_github_cannot_list_whole_says_so_in_full() -> None:
    fake = Fake(["docs/a.md"])
    fake.total_commits = 2
    assert _publish(fake, None) == "pending"
    assert bound(fake.posted[0]["description"]) == (
        f"no council report for aaaaaaa: {UNLISTED}",
        J,
    )


KEPT = [("success", SAFE + TAIL), ("failure", "not safe: P0 1, P1 0, P2 0, P3 0" + TAIL)]
NOT_KEPT = [
    ("success", "lgtm"),
    ("success", ""),
    ("success", SAFE),  # v0.13.0 and earlier, or by hand: no binding
    ("failure", "not safe: P0 1, P1 0, P2 0, P3 0"),
    ("success", SAFE + TAIL.replace("#7", "#8")),
    ("success", SAFE + TAIL.replace(MERGE, "e" * 40)),
    ("success", SAFE + TAIL.replace("tier 1", "tier 2")),
    ("success", "not safe: P0 1, P1 0, P2 0, P3 0" + TAIL),
    ("failure", SAFE + TAIL),
    ("success", "tier 1: council review not required" + TAIL),
    ("success", "unsafe: no" + TAIL),
    ("success", "safe" + TAIL),
    ("success", SAFE + TAIL + " (posted for #8)"),
    ("failure", COULD_NOT_CHECK),
]


@pytest.mark.parametrize(("state", "said"), KEPT)
def test_ci_keeps_a_council_s_verdict_for_exactly_this_change(state: str, said: str) -> None:
    fake = Fake(["src/app.py"], current=state, said=said)
    assert _publish(fake, None) == state and fake.posted == []


@pytest.mark.parametrize(("state", "said"), NOT_KEPT)
def test_ci_judges_again_whatever_is_not_a_council_s_verdict_for_this_change(
    state: str, said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Any other success would be a pass nobody gave this pull request, base and tier."""
    fake = Fake(["src/app.py"], current=state, said=said)
    assert _publish(fake, None) == "pending"
    assert [(p["state"], bound(p["description"])) for p in fake.posted] == [
        ("pending", ("no council report for aaaaaaa (tier 1)", J))
    ]
    out = capsys.readouterr().out
    own = "not required" in said or "could not" in said  # CI's own: nothing to post again
    assert (f"::notice title=Council review::The {state} that stood on this head" in out) != own
    assert ("post its report again with a devloop later than 0.13.0" in out) != own
    assert said not in out or not said  # what the status said is never echoed to the log


@pytest.mark.parametrize("state", ["success", "failure"])
def test_where_no_council_is_needed_ci_posts_its_pass_over_a_verdict(state: str) -> None:
    """Even a council's verdict for exactly this change: the tier needs none."""
    said = KEPT[state == "failure"][1].replace("tier 1", "tier 3")
    fake = Fake(["docs/a.md"], current=state, said=said)
    assert _publish(fake, None) == "success"
    assert [bound(p["description"]) for p in fake.posted] == [
        ("tier 3: council review not required", Binding(7, MERGE, 3))
    ]


def _broken() -> Rules:
    """Fail as rules that cannot be read do."""
    raise CouncilError("no rules")


@pytest.mark.parametrize(
    ("said", "stands"),
    [(KEPT[0][1], True), (KEPT[0][1].replace(MERGE, "e" * 40), False)],
    ids=["this-base", "another-base"],
)
def test_a_run_that_fails_after_reading_the_change_compares_the_merge_base(
    said: str, stands: bool
) -> None:
    """A pass judged against another base is not left standing by rules that cannot be read."""
    fake = Fake(["src/app.py"], current="success", said=said)
    api = Api("t", "o/r", send=fake, budget=quiet())
    with pytest.raises(CouncilError):
        publish(api, 7, _broken, None)
    assert [p["description"] for p in fake.posted] == ([] if stands else [COULD_NOT_CHECK])


@pytest.mark.parametrize(
    ("said", "stands"),
    [(KEPT[0][1], True), (KEPT[0][1].replace("tier 1", "tier 2"), False)],
    ids=["this-tier", "another-tier"],
)
def test_a_run_that_fails_reading_the_status_compares_the_tier_too(said: str, stands: bool) -> None:
    fake = Fake(["src/app.py"], current="success", said=said)
    failed: list[str] = []

    def once(method: str, url: str, token: str, body: object) -> Reply:
        """Refuse the first read of the head's statuses, then answer as ``fake``."""
        if "/status?" in url and not failed:
            failed.append(url)
            return Reply(403, {"message": "no"})
        return fake(method, url, token, body)

    api = Api("t", "o/r", send=once, budget=quiet())
    with pytest.raises(fb.FeedbackError):
        publish(api, 7, lambda: Rules(TIERED, CARDS, "Rules: fixed"), None)
    assert [p["description"] for p in fake.posted] == ([] if stands else [COULD_NOT_CHECK])


@pytest.mark.parametrize(("state", "said"), [*KEPT, *NOT_KEPT[:9]])
def test_a_failed_read_leaves_only_a_council_s_verdict_for_this_pull_request(
    state: str, said: str
) -> None:
    """With no merge base to compare, the number decides; a status with none is replaced."""
    fake = Fake(["src/app.py"], current=state, said=said, fail="/compare/")
    with pytest.raises(fb.FeedbackError):
        _publish(fake, None)
    read = bound(said)
    stands = (
        read is not None
        and read[1].pr == 7
        and read[0].startswith("safe: " if state == "success" else "not safe: ")
    )
    assert [p["description"] for p in fake.posted] == ([] if stands else [COULD_NOT_CHECK])


@pytest.mark.parametrize("files", [["src/app.py"], ["docs/a.md"]], ids=["pending", "pass"])
def test_ci_posts_nothing_when_the_head_already_says_it(
    files: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """A run for an edited title must not add a status: a commit holds 1,000 of a name."""
    first = Fake(files)
    state = _publish(first, None)
    again = Fake(files, current=state, said=first.posted[0]["description"])
    assert _publish(again, None) == state and again.posted == []
    assert "Nothing posted: the head already says this" in capsys.readouterr().out


def test_a_list_of_reviewers_cut_to_fit_is_whole_in_the_log(
    capsys: pytest.CaptureFixture[str],
) -> None:
    names = [f"reviewer-{n:02}" for n in range(12)]
    cards = {
        name: parse_card(CARD.replace("architect", name).replace("core", name), name)
        for name in names
    }
    api = Api("t", "o/r", send=Fake(["src/app.py"]), budget=quiet())
    verdict = publish(api, 7, lambda: Rules(TIERED, cards, "Rules: fixed"), parse_report(_report()))
    assert verdict is not None and "…" in verdict.description
    assert f"In full: not reviewed by: {', '.join(names)}\n" in capsys.readouterr().out
    assert _publish(Fake(["src/app.py"]), None) == "pending"
    assert "In full" not in capsys.readouterr().out  # only when something was cut


def test_ci_says_so_on_the_head_when_what_it_judged_cannot_be_written() -> None:
    """A commit id of another length than a status can name: not judged, and said."""
    fake = Fake(["src/app.py"])
    fake.merge_base = {"sha": "d" * 64}
    with pytest.raises(ReportError):
        _publish(fake, None)
    assert [p["description"] for p in fake.posted] == [COULD_NOT_CHECK]


def test_a_pass_that_is_not_required_is_posted_when_the_statuses_cannot_be_read() -> None:
    """That read only saves a second post: it never costs a docs change its pass."""
    fake = Fake(["docs/a.md"], fail=f"/commits/{HEAD}/status")
    assert _publish(fake, None) == "success" and len(fake.posted) == 1


@pytest.mark.parametrize(
    ("base", "state"),
    [(MERGE, "success"), ("e" * 40, "pending")],
    ids=["this-base", "another-base"],
)
def test_a_posted_report_is_held_to_the_merge_base_it_names(base: str, state: str) -> None:
    """A report read against a parent branch is not a verdict for the change against main."""
    fake = Fake(["src/app.py"])
    assert _publish(fake, _report(base=base)) == state
    read = bound(fake.posted[0]["description"])
    assert read is not None and read[1] == J
    if state == "pending":
        assert read[0] == "the report judged against base eeeeeee, not ddddddd: run a delta check"
    else:
        assert read[0] == SAFE


@pytest.mark.parametrize(
    ("files", "pr"),
    [(["src/app.py"], 7), (["src/app.py"], 8), (["docs/a.md"], 7)],
    ids=["this-change", "another-pull-request", "no-council-needed"],
)
def test_a_report_that_names_no_base_is_never_posted(files: list[str], pr: int) -> None:
    """Refused before anything is read from GitHub, whatever the tier (decision 0034)."""
    fake = Fake(files)
    with pytest.raises(ReportError, match="the report names no `base`, so it cannot be posted"):
        _publish(fake, _report(pr=pr, base=""))
    assert fake.posted == [] and fake.gets == []


#: What devloop 0.15 posted for a safe report that named no base, written out as it was.
LEGACY = "safe: base not named, P0 0, P1 0, P2 0, P3 0" + TAIL


@pytest.mark.parametrize("state", ["success", "failure"])
def test_a_verdict_posted_from_a_report_with_no_base_is_judged_again(
    state: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """An older devloop's verdict for a base-less report is never kept: pending, with why."""
    said = ("not " if state == "failure" else "") + LEGACY
    fake = Fake(["src/app.py"], current=state, said=said)
    assert _publish(fake, None) == "pending"
    assert fake.posted[0]["description"].startswith("no council report for")
    out = capsys.readouterr().out
    assert "posted from a report that named no `base`" in out
    assert not covers(Verdict(state, said), 7, MERGE, 1)
    assert not covers(Verdict(state, said), 7, None, None)
    # The same text without the words is a council's verdict for this change: kept.
    kept = Fake(["src/app.py"], current=state, said=said.replace("base not named, ", ""))
    assert _publish(kept, None) == state
    assert kept.posted == []


def test_a_run_that_cannot_check_does_not_leave_a_verdict_for_a_report_with_no_base() -> None:
    """After a failed read, only a council's verdict is left: an old base-less one is not."""
    fake = Fake(["src/app.py"], current="success", said=LEGACY, fail="/compare/")
    with pytest.raises(fb.FeedbackError):
        _publish(fake, None)
    assert [p["description"] for p in fake.posted] == [COULD_NOT_CHECK]


class World:
    """A fake GitHub with one pull request (#7) that is pushed to and retargeted.

    ``files`` gives the change of each (head, merge base). A status posted on a commit
    replaces the one there, as the newest of a name does.
    """

    def __init__(self, rng: random.Random) -> None:
        """Start on the first head and base; every pair gets code or documents."""
        self.heads = [f"{n:x}" * 40 for n in range(1, 4)]
        self.bases = [f"{n:x}" * 40 for n in range(7, 10)]
        self.files = {
            (h, b): rng.choice([["src/app.py"], ["docs/a.md"]])
            for h in self.heads
            for b in self.bases
        }
        self.head, self.base = self.heads[0], self.bases[0]
        self.statuses: dict[str, tuple[str, str]] = {}
        self.posted: list[tuple[str, str, str]] = []

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request."""
        if method == "POST":
            assert isinstance(body, dict)
            sha = url.rsplit("/", 1)[1]
            self.statuses[sha] = (body["state"], body["description"])
            self.posted.append((sha, body["state"], body["description"]))
            return Reply(201, {})
        if url.endswith("/pulls/7"):
            count = len(self.files[self.head, self.base])
            at = {"sha": self.base, "repo": {"full_name": "o/r"}}
            return Reply(200, {**pull(self.head), "base": at, "commits": 1, "changed_files": count})
        if "/branches-where-head" in url:
            return Reply(200, [])
        if "/compare/" in url:
            old, new = url.split("/compare/")[1].split("?")[0].split("...")
            listed = [{"filename": f} for f in self.files[new, old]]
            reply = {"total_commits": 1, "merge_base_commit": {"sha": _merge(old)}, "files": listed}
            return Reply(200, reply)
        if "/status" in url:
            at_sha = self.statuses.get(url.split("/commits/")[1].split("/")[0])
            found = [
                {"context": "Council review", "state": s, "description": d}
                for s, d in ([at_sha] if at_sha else [])
            ]
            return Reply(200, {"statuses": found, "total_count": len(found)})
        raise AssertionError(url)

    def tier(self) -> int:
        """Return the tier of the change as it is now."""
        return 1 if self.files[self.head, self.base] == ["src/app.py"] else 3


def _merge(base: str) -> str:
    """Return the merge base GitHub answers for a base commit: another commit."""
    return "0" + base[1:]


def _act(world: World, rng: random.Random, api: Api) -> None:
    """Do one thing to the pull request: a push, a retarget, a run, a post, a forged status."""
    rules = lambda: Rules(TIERED, CARDS, "Rules: fixed")  # noqa: E731
    step = rng.randrange(6)
    if step == 0:
        world.head = rng.choice(world.heads)
    elif step == 1:
        world.base = rng.choice(world.bases)
    elif step == 2:
        publish(api, 7, rules, None)
    elif step == 3:  # a council's report on this head, or on an earlier one
        head = rng.choice([world.head, world.head, *world.heads])
        publish(api, 7, rules, parse_report(_report(head=head)))
    elif step == 4:  # by hand, or by an older devloop: no binding
        world.statuses[world.head] = ("success", rng.choice([SAFE, "lgtm", ""]))
    else:  # a pass copied from another pull request, or one judged against another base
        other = rng.choice(
            [
                Binding(8, _merge(rng.choice(world.bases)), rng.choice([1, 3])),
                Binding(
                    7, world.base, world.tier()
                ),  # the base branch's commit, not the merge base
                Binding(7, _merge(world.base), 4 - world.tier()),
            ]
        )
        text = rng.choice([SAFE, "tier 3: council review not required"])
        copied = bind(Verdict("success", text), other)
        world.statuses[world.head] = (copied.state, copied.description)


@pytest.mark.parametrize("seed", range(60))
def test_after_a_run_a_pass_on_the_head_was_given_to_this_change(seed: int) -> None:
    """Whatever came before: pushes, retargets, runs, posts, statuses nobody judged.

    Every success devloop posts says the pull request, merge base and tier it read with
    that head. After a clean run, a success on the head is CI's own for a change that
    needs no council, or a council's for exactly this number, merge base and tier.
    """
    rng = random.Random(seed)
    world = World(rng)
    api = Api("t", "o/r", send=world, budget=quiet())
    reports: set[tuple[str, Binding]] = set()
    for _ in range(rng.randrange(1, 12)):
        before = len(world.posted)
        _act(world, rng, api)
        for sha, state, said in world.posted[before:]:
            read = bound(said)
            assert read is not None, said
            if state == "success":
                assert read[1].pr == 7 and read[1].base[0] == "0"
                code = world.files[sha, read[1].base[1] + read[1].base[1:]] == ["src/app.py"]
                assert read[1].tier == (1 if code else 3)
                if read[0].startswith("safe: "):
                    reports.add((sha, read[1]))
    forged = seed % 2 == 0  # half the time the last act is a pass copied onto the head
    if forged:
        other = Binding(7, _merge(rng.choice(world.bases[1:])), 1)
        world.base = world.bases[0]
        world.statuses[world.head] = ("success", bind(Verdict("success", SAFE), other).description)
    publish(api, 7, lambda: Rules(TIERED, CARDS, "Rules: fixed"), None)
    state, said = world.statuses[world.head]
    now = Binding(7, _merge(world.base), world.tier())
    read = bound(said)
    assert read is not None and read[1] == now
    if state == "success" and world.tier() == 1:
        assert (world.head, now) in reports and read[0].startswith("safe: ")
    if state == "success" and world.tier() == 3:
        assert read[0] == "tier 3: council review not required"
