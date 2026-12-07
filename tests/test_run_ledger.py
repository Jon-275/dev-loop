"""The run ledger: what a task has spent, counted from a file only the loop writes."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from devloop.run.ledger import Ledger, LedgerError, Pending, Spent, weighted


def _session(ledger: Ledger, task: str, tokens: int | None, progress: bool) -> int:
    """Append one whole session; return its number."""
    number = ledger.next_number(task)
    ledger.append("start", task, n=number, kind="build")
    ledger.append("end", task, n=number, ended="exited", tokens=tokens, progress=progress)
    return number


def _sealed(path: Path, data: bytes) -> Ledger:
    """Write ``data`` as a ledger the loop sealed, and return a fresh reader of it."""
    path.write_bytes(data)
    Ledger(path)._seal_as(data, None)
    return Ledger(path)


def test_a_new_ledger_has_spent_nothing(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "run" / "ledger.jsonl")
    assert ledger.spent("a") == Spent()
    assert ledger.next_number("a") == 1


def test_sessions_tokens_and_the_no_progress_streak_are_counted_per_task(
    tmp_path: Path,
) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    _session(ledger, "a", 100, True)
    _session(ledger, "b", 900, False)
    _session(ledger, "a", 50, False)
    _session(ledger, "a", 25, False)
    assert ledger.spent("a") == Spent(3, 175, (), 2, "exited")
    assert Ledger(ledger.path).spent("b") == Spent(1, 900, (), 1, "exited")
    assert ledger.next_number("a") == 4


def test_cache_reads_weigh_a_tenth() -> None:
    assert weighted(input_=10, output=20, cache_read=1000, cache_write=5) == 135


def test_a_session_with_no_end_counts_and_its_tokens_are_not_known(tmp_path: Path) -> None:
    """The harness died after the start was on disk: the session still counts."""
    ledger = Ledger(tmp_path / "ledger.jsonl")
    ledger.append("start", "a", n=1, kind="build")
    assert Ledger(ledger.path).spent("a") == Spent(1, 0, (1,), 1, "unknown")


def test_tokens_not_reported_are_not_known_until_the_owner_accepts(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    _session(ledger, "a", None, True)
    _session(ledger, "a", 10, True)
    assert ledger.spent("a").unknown == (1,)
    ledger.append("accept-unknown", "a", n=1)
    assert ledger.spent("a") == Spent(2, 10, (), 0, "exited")


def test_a_count_that_is_not_a_whole_number_is_not_known(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    ledger.append("start", "a", n=1, kind="build")
    ledger.append("end", "a", n=1, ended="exited", tokens=True, progress=True)
    assert ledger.spent("a").unknown == (1,)


def test_a_second_end_for_one_session_makes_the_ledger_unreadable(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    _session(ledger, "a", 900, False)
    ledger.append("end", "a", n=1, ended="exited", tokens=0, progress=True)
    with pytest.raises(LedgerError, match="session 1 of a ends twice"):
        ledger.spent("a")


END = b'{"v": 1, "event": "end", "task": "a", "n": 1}\n'


def test_a_write_cut_short_by_a_crash_is_undone_and_the_ledger_goes_on(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    ledger.append("start", "a", n=1, kind="build")
    whole = path.read_bytes()
    ledger._seal_as(whole, END)
    with path.open("ab") as out:
        out.write(END[:20])
    after = Ledger(path)
    assert after.spent("a") == Spent(1, 0, (1,), 1, "unknown")
    assert path.read_bytes() == whole
    after.append("stop", None, kind="done", reason="r")
    assert [e["event"] for e in Ledger(path).events()] == ["start", "stop"]


def test_bytes_that_are_not_the_announced_write_are_not_a_torn_write(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    ledger.append("start", "a", n=1, kind="build")
    ledger._seal_as(path.read_bytes(), END + END)
    with path.open("ab") as out:
        out.write(b'{"v": 1, "event": "release", "task": "a"}\n')
    with pytest.raises(LedgerError, match="not what the loop last wrote"):
        Ledger(path).events()


@pytest.mark.parametrize(
    ("line", "why"),
    [
        (b"not json", "line 1 is not JSON"),
        (b"[]", "line 1 is not a run event"),
        (b'{"v": 2, "event": "start", "task": "a"}', "line 1 is not a run event"),
        (b'{"v": 1, "event": "forged", "task": "a"}', "line 1 is not a run event"),
        (b'{"v": 1, "event": "stop", "task": 7}', "line 1 is not a run event"),
        (b'{"v": 1, "event": "start", "task": "a", "n": true}', "line 1 is not a run event"),
    ],
)
def test_a_line_that_is_not_an_event_makes_the_ledger_unreadable(
    line: bytes, why: str, tmp_path: Path
) -> None:
    """Never "no sessions": that would hand a task a new budget."""
    with pytest.raises(LedgerError, match=why):
        _sealed(tmp_path / "ledger.jsonl", line + b"\n").spent("a")


def test_any_byte_the_run_did_not_write_stops_it(tmp_path: Path) -> None:
    """A session that appends a forged end, or truncates, is caught at the next read."""
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    _session(ledger, "a", 1_900_000, False)
    with path.open("ab") as out:
        out.write(b'{"v": 1, "event": "accept-unknown", "task": "a", "n": 2}\n')
    for read in (ledger.check, lambda: ledger.spent("a"), lambda: ledger.append("stop", None)):
        with pytest.raises(LedgerError, match="changed under this run"):
            read()
    path.write_bytes(b"")
    with pytest.raises(LedgerError, match="changed under this run"):
        ledger.spent("a")


@pytest.mark.parametrize("change", ["append", "rewrite", "unseal"])
def test_a_ledger_changed_between_runs_stops_the_next(change: str, tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _session(Ledger(path), "a", 1_900_000, False)
    if change == "append":
        with path.open("ab") as out:
            out.write(b'{"v": 1, "event": "accept-unknown", "task": "a", "n": 2}\n')
    elif change == "rewrite":
        path.write_bytes(b"")
    else:
        Ledger(path).seal.unlink()
    with pytest.raises(LedgerError):
        Ledger(path).spent("a")


def test_a_task_waits_until_the_owner_releases_it(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    ledger.append("wait", "a", reason="#3 is tier 1")
    ledger.append("wait", "b", reason="rejected")
    assert ledger.waiting() == {"a": "#3 is tier 1", "b": "rejected"}
    ledger.append("release", "a")
    assert Ledger(ledger.path).waiting() == {"b": "rejected"}


def test_an_unknown_event_is_never_written(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown run event"):
        Ledger(tmp_path / "ledger.jsonl").append("forged", "a")


def test_each_seal_and_the_new_ledger_reach_the_folder_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pending seal's name is on disk before the append, and the final seal's after."""
    ledger = Ledger(tmp_path / "ledger.jsonl")
    calls: list[str] = []
    opened: dict[int, str] = {}
    real_open, real_fsync, real_replace = os.open, os.fsync, os.replace

    def spy_open(path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        """Open as os.open does, remembering which name each descriptor is."""
        handle = real_open(path, flags, mode)
        opened[handle] = Path(path).name
        return handle

    def spy_fsync(handle: int) -> None:
        """Record which name is flushed (each is flushed once: its number can be reused)."""
        calls.append(f"fsync {opened.pop(handle, 'seal.part')}")
        real_fsync(handle)

    def spy_replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        """Record the replace, then do it."""
        calls.append(f"replace {Path(target).name}")
        real_replace(source, target)

    monkeypatch.setattr(os, "open", spy_open)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    monkeypatch.setattr(os, "replace", spy_replace)
    for _ in range(2):  # the first append makes the file, the second does not
        ledger.append("start", "a", n=ledger.next_number("a"), kind="build")
    folder = f"fsync {tmp_path.name}"
    seal = ["fsync seal.part", "replace ledger.jsonl.seal", folder]
    append = ["fsync ledger.jsonl"]
    assert calls == [*seal, *append, folder, *seal] + [*seal, *append, *seal]


def _review(ledger: Ledger, task: str, committed: bool = True) -> int:
    """Append one whole review session that left replies; return its number."""
    number = ledger.next_number(task)
    replies = {"pr": 7, "threads": ["T1", "T2"], "after": f"h{number}", "committed": committed}
    ledger.append("start", task, n=number, kind="review")
    ledger.append("end", task, n=number, ended="exited", tokens=10, progress=True, replies=replies)
    return number


def test_replies_stay_due_until_posted_and_a_later_session_supersedes_them(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    assert ledger.unposted("a") is None
    first = _review(ledger, "a")
    due = Ledger(path).unposted("a")  # read again, as a run after a crash does
    assert due == Pending(first, 7, frozenset({"T1", "T2"}), "h1", True)
    assert ledger.unposted("b") is None
    _session(ledger, "a", 10, True)  # a later session: the first one's replies are dropped
    assert ledger.unposted("a") is None
    second = _review(ledger, "a", committed=False)
    assert ledger.unposted("a") == Pending(second, 7, frozenset({"T1", "T2"}), "h3", False)
    ledger.append("posted", "a", n=second)
    assert Ledger(path).unposted("a") is None
    assert ledger.next_number("a") == second + 1 and ledger.spent("a").sessions == 3


def test_each_thread_s_last_comment_when_handed_is_kept_with_the_replies(tmp_path: Path) -> None:
    """So a reply repeated in a later round is told from one posted before a crash."""
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    last = {"T1": "C9"}  # T2 was handed with no comment read
    replies = {"pr": 7, "threads": ["T1", "T2"], "after": "h", "committed": False, "last": last}
    ledger.append("start", "a", n=1, kind="review")
    ledger.append("end", "a", n=1, ended="exited", tokens=1, progress=True, replies=replies)
    due = Ledger(path).unposted("a")
    assert due == Pending(1, 7, frozenset({"T1", "T2"}), "h", False, {"T1": "C9"})
    assert due.handed == {"T1": "C9", "T2": ""}
    _review(ledger, "a")  # as written before: none kept, so each whole thread is looked at
    again = Ledger(path).unposted("a")
    assert again is not None and again.handed == {"T1": "", "T2": ""}


@pytest.mark.parametrize("last", [{"T3": "C1"}, {"T1": ""}, {"T1": 5}, ["T1"], {"T1": "C" * 201}])
def test_a_last_comment_not_as_the_loop_writes_it_is_never_written(
    last: object, tmp_path: Path
) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    replies = {"pr": 7, "threads": ["T1"], "after": "h", "committed": False, "last": last}
    with pytest.raises(LedgerError, match="not a run event"):
        ledger.append("end", "a", n=1, ended="exited", tokens=1, progress=True, replies=replies)


def test_a_ledger_written_before_replies_were_kept_has_none_due(tmp_path: Path) -> None:
    """A ledger written by an earlier devloop (no ``replies``, no ``posted``) still loads."""
    lines = [
        b'{"event": "start", "kind": "review", "n": 1, "task": "a", "v": 1}',
        b'{"ended": "exited", "event": "end", "n": 1, "progress": true, "task": "a",'
        b' "tokens": 5, "v": 1}',
    ]
    ledger = _sealed(tmp_path / "ledger.jsonl", b"\n".join(lines) + b"\n")
    assert ledger.unposted("a") is None and ledger.spent("a").sessions == 1


@pytest.mark.parametrize(
    "line",
    [
        b'{"event": "end", "n": 1, "task": "a", "v": 1, "replies": {"pr": 7}}',
        b'{"event": "end", "n": 1, "task": "a", "v": 1, "replies": {"pr": 7, "threads": [1],'
        b' "after": "h", "committed": true}}',
        b'{"event": "end", "n": 1, "task": "a", "v": 1, "replies": {"pr": 7, "threads": [],'
        b' "after": "h", "committed": "yes"}}',
        b'{"event": "stop", "task": "a", "v": 1, "replies": {"pr": 7, "threads": [],'
        b' "after": "h", "committed": true}}',
        b'{"event": "posted", "task": "a", "v": 1}',
    ],
)
def test_replies_not_as_the_loop_writes_them_make_the_ledger_unreadable(
    line: bytes, tmp_path: Path
) -> None:
    ledger = _sealed(tmp_path / "ledger.jsonl", line + b"\n")
    with pytest.raises(LedgerError, match="is not a run event"):
        ledger.unposted("a")


def test_a_post_for_a_session_that_left_no_replies_is_never_nothing_due(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    number = _session(ledger, "a", 10, True)
    ledger.append("posted", "a", n=number)
    with pytest.raises(LedgerError, match="session 1 left no replies"):
        ledger.unposted("a")


def test_a_replies_record_the_next_read_would_refuse_is_never_written(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    ledger.append("start", "a", n=1, kind="review")
    before = path.read_bytes()
    replies = {"pr": 7, "threads": ["T" * 201], "after": "h", "committed": False}
    with pytest.raises(LedgerError, match="the end event to append is not a run event"):
        ledger.append("end", "a", n=1, ended="exited", tokens=1, progress=True, replies=replies)
    assert path.read_bytes() == before and Ledger(path).spent("a").sessions == 1


def test_a_release_after_a_wait_about_replies_drops_them_until_recorded(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    number = _review(ledger, "a")
    ledger.append("wait", "a", reason="other", n=number)
    assert ledger.unposted("a") is not None and ledger.released_replies("a") is None
    ledger.append("release", "a")
    assert ledger.unposted("a") is None
    assert ledger.released_replies("a") == Pending(number, 7, frozenset({"T1", "T2"}), "h1", True)
    ledger.append("dropped", "a", n=number, pr=7)
    assert Ledger(path).released_replies("a") is None and Ledger(path).unposted("a") is None


def test_a_release_with_no_wait_about_replies_keeps_them_due(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger.jsonl")
    _review(ledger, "a")
    ledger.append("wait", "a", reason="tier 1")
    ledger.append("release", "a")
    assert ledger.unposted("a") is not None and ledger.released_replies("a") is None


def test_replies_a_wait_holds_without_naming_them_are_held_until_it_is_released(
    tmp_path: Path,
) -> None:
    """Held: due, and the task's open wait does not name their session (posted on release)."""
    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    first = _review(ledger, "a")
    assert ledger.held("a") is None  # no wait: due, posted by the next run
    ledger.append("wait", "a", reason="its branch conflicts with the base")
    due = Pending(first, 7, frozenset({"T1", "T2"}), "h1", True)
    assert Ledger(path).held("a") == due and ledger.unposted("a") == due
    ledger.append("release", "a")
    assert ledger.held("a") is None and ledger.unposted("a") == due
    ledger.append("wait", "a", reason="its replies", n=first)  # names them: a release drops
    assert ledger.held("a") is None
    ledger.append("release", "a")
    ledger.append("dropped", "a", n=first, pr=7)
    second = _review(ledger, "a")  # a later session supersedes: the newest's replies
    ledger.append("wait", "a", reason="tier 1")
    assert ledger.held("a") == Pending(second, 7, frozenset({"T1", "T2"}), f"h{second}", True)
    assert ledger.held("b") is None


def test_a_wait_that_names_the_replies_then_another_wait_holds_none(tmp_path: Path) -> None:
    """The first wait still names them: a release drops them, as ``released_replies`` says."""
    ledger = Ledger(tmp_path / "ledger.jsonl")
    number = _review(ledger, "a")
    ledger.append("wait", "a", reason="its replies", n=number)
    ledger.append("wait", "a", reason="tier 1")
    assert ledger.held("a") is None
    ledger.append("release", "a")
    assert ledger.released_replies("a") is not None and ledger.held("a") is None
