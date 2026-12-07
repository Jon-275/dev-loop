"""Tests for the Base check's record and its reads (devloop.base_record).

The record is the one thing the status remembers. It is written and read by one pair of
functions, counts only from the workflow account for this pull request, and is not
erased by a status posted on top of it.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

import pytest
from budgets import quiet

from devloop.base_record import (
    CONTEXT,
    NONE,
    Api,
    Compared,
    Posted,
    Record,
    digest,
    read,
    write,
)
from devloop.git import ref_ok
from devloop.github_client import Reply
from devloop.review import feedback as fb
from devloop.review.model import BOT_LOGIN, ReviewError

HEAD, TIP = "a" * 40, "d" * 40
TAIL = f" [#7 tip {TIP}]"


def test_a_description_ends_with_the_record_and_reads_back() -> None:
    said = write("fine", Record(7, TIP))
    assert said == "fine" + TAIL and read(said) == ("fine", Record(7, TIP))
    assert read(write("later", Record(7, TIP, "ran"))) == ("later", Record(7, TIP, "ran"))
    assert write("later", Record(7, TIP, "ran")) == f"later [#7 ran {TIP}]"
    long = write("x" * 200, Record(7, TIP))
    assert len(long) == 140 and read(long) == ("x" * (139 - len(TAIL)) + "…", Record(7, TIP))


@pytest.mark.parametrize(
    "said",
    [
        "fine",
        "",
        TAIL.strip(),
        "fine" + TAIL + " more",
        "fine" + TAIL + "\n",
        "a\nb" + TAIL,
        "fine" + TAIL.replace("#7", "#07"),
        "fine" + TAIL.replace("#7", "#٧"),
        "fine" + TAIL.replace(TIP, TIP[:39]),
        "fine" + TAIL.replace(TIP, TIP.upper()),
        "fine" + TAIL.replace("tip", "base"),
        "fine" + TAIL.replace("tip", "TIP"),
        f"fine [#7 base {TIP} tier 1]",  # the council's binding is not a record
    ],
)
def test_a_description_that_is_not_exactly_text_and_record_has_none(said: str) -> None:
    assert read(said) is None


@pytest.mark.parametrize(
    ("text", "rec"),
    [
        ("", Record(7, TIP)),
        ("fine", Record(0, TIP)),
        ("fine", Record(7, "main")),
        ("a\nb", Record(7, TIP)),
    ],
)
def test_what_would_not_read_back_is_never_written(text: str, rec: Record) -> None:
    with pytest.raises(fb.FeedbackError, match="cannot be written"):
        write(text, rec)


def _status(
    said: str, login: object = BOT_LOGIN, name: str = CONTEXT, state: object = "success"
) -> dict[str, Any]:
    """Return one status as GitHub lists it."""
    return {"context": name, "state": state, "description": said, "creator": {"login": login}}


def _api(*pages: object) -> Api:
    """Return the calls, answered with ``pages`` of statuses or one comparison."""
    left = list(pages)

    def send(method: str, url: str, token: str, body: object) -> Reply:
        """Answer the next page; every page but the last names a next one."""
        return Reply(200, left.pop(0), next_url=f"{url}&again" if left else None)

    return Api("t", "o/r", send=send, budget=quiet())


OURS = write("fine", Record(7, TIP))


def test_the_record_is_found_under_statuses_posted_on_top_of_it() -> None:
    """Nothing posted on top erases the record; a ``none`` status is neither record nor mark.

    Not another pull request on the commit, another account, or a failure with no record.
    """
    listed = [
        _status("lgtm", name="Other check"),
        _status("Base check could not check this head; see the run", state="failure"),
        _status(write("could not check", Record(7, NONE, "none")), state="failure"),
        _status(write("fine", Record(8, "e" * 40))),
        _status(write("fine", Record(7, "e" * 40)), login="someone"),
        _status(OURS),
        _status(write("older", Record(7, "f" * 40))),
    ]
    top, record, marks = _api(listed).standing(HEAD, 7)
    assert top == Posted("failure", listed[1]["description"], BOT_LOGIN)
    assert (record, marks) == (Record(7, TIP), ())
    assert _api([listed[0]], listed[1:]).standing(HEAD, 7) == (top, record, ())  # across pages


def test_the_marks_are_those_newer_than_the_record_oldest_first() -> None:
    """A base a check ran against, not yet settled: found until a record is posted over it."""

    def mark(sha: str, n: int = 7, by: str = BOT_LOGIN) -> dict[str, Any]:
        return _status(write("later", Record(n, sha, "ran")), by)

    listed = [
        mark("2" * 40),
        mark("9" * 40, n=8),
        mark("8" * 40, by="someone"),
        mark("1" * 40),
        _status(OURS),
        mark("0" * 40),  # older than the record: settled into it
    ]
    two = (Record(7, "1" * 40, "ran"), Record(7, "2" * 40, "ran"))
    assert _api(listed).standing(HEAD, 7)[1:] == (Record(7, TIP), two)
    assert _api(listed[:4]).standing(HEAD, 7)[1:] == (None, two)
    at = _status(write("later", Record(7, "3" * 40, "at")))  # a mark by digest is kept as one
    assert _api([at, *listed]).standing(HEAD, 7)[2] == (*two, Record(7, "3" * 40, "at"))


@pytest.mark.parametrize(
    "listed",
    [[], [_status("lgtm", name="Other check")], [_status(OURS, login="someone")],
     [_status(OURS, login=None)], [_status(write("fine", Record(8, TIP)))], [_status("fine")]],
    ids=["none", "another-name", "another-account", "no-account", "another-number", "no-record"],
)  # fmt: skip
def test_what_is_not_the_workflow_account_s_record_for_this_number_is_no_record(
    listed: list[dict[str, Any]],
) -> None:
    assert _api(listed).standing(HEAD, 7)[1:] == (None, ())


@pytest.mark.parametrize(
    ("pages", "message"),
    [
        (({"statuses": []},), "not a list"),
        (([_status(OURS, state=None)],), "no state"),
        (tuple([_status("x", name="Other")] for _ in range(11)), "more than 10 pages"),
    ],
    ids=["not-a-list", "no-state", "too-long"],
)
def test_a_list_of_statuses_that_cannot_be_read_whole_is_not_no_record(
    pages: tuple[object, ...], message: str
) -> None:
    with pytest.raises(fb.FeedbackError, match=message):
        _api(*pages).standing(HEAD, 7)


def test_a_comparison_gives_what_is_ahead_the_merge_base_and_every_name() -> None:
    reply = {
        "ahead_by": 2,
        "merge_base_commit": {"sha": TIP},
        "files": [{"filename": "b.py", "previous_filename": "a.py"}, {"filename": "c.py"}],
    }
    assert _api(reply).compare(TIP, HEAD) == Compared(2, TIP, ("b.py", "a.py", "c.py"))
    many = {**reply, "files": [{"filename": f"f{n}.py"} for n in range(300)]}
    assert _api(many).compare(TIP, HEAD).files is None  # 300 listed: the list may be cut


@pytest.mark.parametrize(
    "reply",
    [
        [],
        {"ahead_by": "2", "merge_base_commit": {"sha": TIP}, "files": []},
        {"ahead_by": True, "merge_base_commit": {"sha": TIP}, "files": []},
        {"ahead_by": 2, "merge_base_commit": {"sha": "main"}, "files": []},
        {"ahead_by": 2, "merge_base_commit": None, "files": []},
        {"ahead_by": 2, "merge_base_commit": {"sha": TIP}, "files": None},
        {"ahead_by": 2, "merge_base_commit": {"sha": TIP}, "files": [{"filename": ""}]},
        {"ahead_by": 2, "merge_base_commit": {"sha": TIP}, "files": ["a.py"]},
        {"ahead_by": 2, "merge_base_commit": {"sha": TIP},
         "files": [{"filename": "a.py", "previous_filename": 7}]},
    ],
)  # fmt: skip
def test_a_comparison_that_is_not_of_the_documented_shape_is_not_read(reply: object) -> None:
    with pytest.raises(fb.FeedbackError, match="cannot be read"):
        _api(reply).compare(TIP, HEAD)


def test_a_post_names_the_status_and_links_the_run_when_there_is_one() -> None:
    sent: list[tuple[str, object]] = []

    def send(method: str, url: str, token: str, body: object) -> Reply:
        sent.append((url.rsplit("/", 2)[1] + "/" + url.rsplit("/", 1)[1], body))
        return Reply(201, {})

    api = Api("t", "o/r", send=send, budget=quiet())
    api.post(HEAD, "success", OURS, "run")
    api.post(HEAD, "failure", "no", "")
    first = {"state": "success", "context": CONTEXT, "description": OURS, "target_url": "run"}
    second = {"state": "failure", "context": CONTEXT, "description": "no"}
    assert sent == [(f"statuses/{HEAD}", first), (f"statuses/{HEAD}", second)]


GOOD = ["main", "release/1.x", "50%off", "a%2Fb", "x/branches-where-head", "a#b$(x);`y`&z=1", "é",
        "x" * 255, "head", "HEAD/x"]  # fmt: skip
BAD: list[object] = [
    "", " main", "a b", "a\nb", "a..b", "a/../b", "-x", "a?b", "a/", "/a", "a//b", ".a",
    "a.lock", "a~1", "a^", "a:b", "a*", "a[b", "a\\b", "@", "a@{1}", "x" * 256, "a\x7fb",
    "a\x00b", "a/.b", "a.", "a.lock/b", "é" * 128, "HEAD", "a\udcffb", "a\ud800b", None, 7,
]  # fmt: skip


def test_a_branch_name_is_what_git_allows_and_nothing_else() -> None:
    assert [name for name in GOOD if not ref_ok(name)] == []
    assert [name for name in BAD if ref_ok(name)] == []


def _asked(reply: object, status: int = 200) -> tuple[Api, list[str]]:
    """Return the calls answered with ``reply``, and the URLs they asked for."""
    urls: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> Reply:
        urls.append(url)
        return Reply(status, reply)

    return Api("t", "o/r", send=send, budget=quiet()), urls


@pytest.mark.parametrize("name", GOOD)
def test_a_branch_s_tip_is_read_by_its_name_as_one_segment_of_the_path(name: str) -> None:
    """Percent-encoded whole, so a name can never reach another part of the API."""
    api, urls = _asked({"name": name, "commit": {"sha": TIP}})
    assert api.tip(name) == TIP
    [url] = urls
    path = url.removeprefix("https://api.github.com/repos/o/r/branches/")
    assert "/" not in path and "#" not in path and "?" not in path and unquote(path) == name


def test_a_branch_that_is_not_there_has_no_tip_and_any_other_refusal_is_not_that() -> None:
    assert _asked({"message": "Branch not found"}, 404)[0].tip("gone") is None
    with pytest.raises(fb.FeedbackError, match="403") as refused:
        _asked({"message": "no"}, 403)[0].tip("main")
    with pytest.raises(fb.FeedbackError, match="403"):
        _asked({"message": "Branch not found"}, 403)[0].tip("main")
    assert (refused.value.status, refused.value.said) == (403, "no")


@pytest.mark.parametrize("reply", [{"message": "Not Found"}, {}, [], {"message": 7}])
def test_a_404_that_does_not_say_the_branch_is_missing_is_a_failed_read(reply: object) -> None:
    """A repository or a token GitHub cannot see answers 404 too: that is not "gone"."""
    with pytest.raises(fb.FeedbackError, match="404"):
        _asked(reply, 404)[0].tip("main")


def test_a_read_that_failed_without_a_refusal_is_not_a_missing_branch() -> None:
    """A redirect for a renamed branch, or no answer: status 0, never "no such branch"."""

    def send(method: str, url: str, token: str, body: object) -> Reply:
        raise ReviewError("GitHub answered with a redirect")

    with pytest.raises(fb.FeedbackError, match="could not be read") as failed:
        Api("t", "o/r", send=send, budget=quiet()).tip("main")
    assert failed.value.status == 0


@pytest.mark.parametrize(
    "reply",
    [[], {"name": "other", "commit": {"sha": TIP}}, {"name": "main"}, {"commit": {"sha": TIP}},
     {"name": "MAIN", "commit": {"sha": TIP}}, {"name": "main", "commit": {"sha": TIP + "0"}},
     {"name": "main", "commit": {"sha": "main"}}, {"name": "main", "commit": None}],
)  # fmt: skip
def test_a_reply_that_is_not_that_branch_at_a_commit_is_not_read(reply: object) -> None:
    """A renamed branch answers under its new name: that is another branch."""
    with pytest.raises(fb.FeedbackError, match="GitHub's reply"):
        _asked(reply)[0].tip("main")


@pytest.mark.parametrize("name", [n for n in BAD if isinstance(n, str)])
def test_a_name_git_does_not_allow_is_never_asked_about(name: str) -> None:
    api, urls = _asked({"name": name, "commit": {"sha": TIP}})
    with pytest.raises(fb.FeedbackError, match="not one git allows"):
        api.tip(name)
    assert urls == []


def test_a_digest_names_a_base_commit_and_a_branch_together() -> None:
    """Forty hex characters; another commit or another branch is another digest."""
    one = digest(TIP, "main")
    assert re.fullmatch(r"[0-9a-f]{40}", one) and one == digest(TIP, "main")
    assert digest("a" * 40, "main") == "c84d698cd6a28221b2482bead2f4faa03082656f"  # stored: fixed
    assert len({one, digest(HEAD, "main"), digest(TIP, "x"), digest(TIP + "\n", "main")}) == 4
    assert read(write("later", Record(7, one, "at"))) == ("later", Record(7, one, "at"))
