"""Tests for the Base check status (devloop.base_check).

The identity: a head of a pull request has a record, the newest base that every check on
it was judged against: the base commit GitHub records, which the checks that read files
used, and the base branch's tip, which the tests merged into. The invariant: ``Base
check`` is a success on a head only if every such base is contained in the tip of the
pull request's base branch, and no file the pull request changes was changed between
the two. An event that changes nothing posts nothing; no
record, or a read that failed, is never a success.
"""

from __future__ import annotations

import contextlib
import random
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from budgets import quiet
from review_helpers import pull

from devloop import base_check as bc
from devloop.base_check import MIXED, judge
from devloop.base_record import CONTEXT, NONE, Api, Record, digest, read, write
from devloop.github_client import Reply
from devloop.review import feedback as fb
from devloop.review.model import BOT_LOGIN


def test_devloop_s_own_texts_fit_beside_the_record() -> None:
    texts = (bc.CONTAINED, bc.MOVED, bc.CHANGED, bc.TOO_MANY, bc.MIXED, bc.UNSETTLED, bc.NO_RECORD)
    for text in texts:
        rec = Record(9_999_999, "d" * 40, "ran" if text in texts[5:] else "tip")
        assert read(write(text, rec)) == (text, rec), text
    for text in (bc.COULD_NOT, bc.NO_RECORD):  # no record to name: this pull request's still
        said = bc.unrecorded(text, 9_999_999)
        assert read(said) == (text, Record(9_999_999, NONE, "none")), text


#: The events on which some check that depends on the base runs: not taken from the code.
RUNS_A_CHECK = ("opened", "synchronize", "reopened", "ready_for_review", "labeled", "unlabeled")


class Branches(dict[str, str]):
    """A world's branches: every move is also written to GitHub's activity log, as GitHub would."""

    def __init__(self, world: World) -> None:
        """Start with no branch, logging into ``world``."""
        super().__init__()
        self.world = world

    def __setitem__(self, name: str, sha: str) -> None:
        """Move (or make) branch ``name`` to ``sha``: a creation, a push or a force-push."""
        old = self.get(name)
        if old != sha:
            kind = self.world.logged or (
                "branch_creation"
                if old is None
                else "push"
                if old in self.world.before(sha)
                else "force_push"
            )
            self.world.log.append((name, kind, old or NONE, sha))
        super().__setitem__(name, sha)

    def __delitem__(self, name: str) -> None:
        """Delete branch ``name``."""
        self.world.log.append((name, "branch_deletion", self[name], NONE))
        super().__delitem__(name)


@dataclass
class World:
    """A fake GitHub with pull request #7 (and #8 on the same head), commits and branches.

    A commit is its parents and its files. The pull request's base commit is the one
    GitHub records, as seen on dev-loop: it moves on a change of base branch and on a
    push whose head has merged the branch's tip in (:meth:`update`, #115), not on a
    plain push (#155) and not when the branch grows. ``stamps`` holds, for each head,
    every base a check
    that reads its files from that commit ran against: what the status must answer for.
    """

    parents: dict[str, tuple[str, ...]] = field(default_factory=dict)
    trees: dict[str, dict[str, str]] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    head: str = ""
    base: str = "main"
    base_sha: str = ""
    statuses: dict[str, list[dict[str, object]]] = field(default_factory=dict)
    stamps: dict[str, set[str]] = field(default_factory=dict)
    #: For each head, the tips the checks that run on the merge merged it into.
    merged: dict[str, set[str]] = field(default_factory=dict)
    events: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: The pull request's base branch's tip when the last job for #7 read it.
    seen: str = ""
    reads: int = 0
    fail: str = ""
    head_repo: str | None = "o/r"
    shared: int = 0
    #: GitHub's activity log, oldest first: (branch, type, before, after).
    log: list[tuple[str, str, str, str]] = field(default_factory=list)
    #: Moves the log does not show yet (it lags), by index in ``log``.
    unlisted: set[int] = field(default_factory=set)
    #: How many times the activity log was read.
    logs_read: int = 0
    #: What the log calls the next move, when set: a force-push called a push (what
    #: the base check must not take on trust), or a forward push made with force.
    logged: str = ""

    def __post_init__(self) -> None:
        """Log every move of a branch, however a test makes it."""
        self.branches = Branches(self)

    def commit(self, onto: str | None, *also: str, **files: str) -> str:
        """Add a commit on ``onto`` (a root with None; a merge with ``also``) and return it."""
        sha = f"{len(self.parents) + 1:040x}"
        self.parents[sha] = ((onto,) if onto else ()) + also
        merged: dict[str, str] = {}
        for parent in self.parents[sha]:
            merged.update(self.trees[parent])
        self.trees[sha] = {**merged, **(self.trees[onto] if onto else {}), **files}
        return sha

    def grow(self, branch: str, *also: str, **files: str) -> str:
        """Add a commit to ``branch`` and return its new tip."""
        self.branches[branch] = self.commit(self.branches.get(branch), *also, **files)
        return self.branches[branch]

    def before(self, sha: str) -> set[str]:
        """Return ``sha`` and every commit it contains."""
        seen: set[str] = set()
        todo = [sha]
        while todo:
            at = todo.pop()
            if at not in seen:
                seen.add(at)
                todo.extend(self.parents[at])
        return seen

    def fork(self, a: str, b: str) -> str:
        """Return the merge base of two commits: the newest commit both contain."""
        return max(self.before(a) & self.before(b))

    def changed(self, old: str, new: str) -> list[str]:
        """Return the files that differ between two commits."""
        a, b = self.trees[old], self.trees[new]
        return sorted(f for f in a.keys() | b.keys() if a.get(f) != b.get(f))

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request."""
        self.reads += method == "GET"
        if self.fail and self.fail in url:
            return Reply(403, {"message": "no"})
        if method == "POST":
            assert isinstance(body, dict)
            sha = url.rsplit("/", 1)[1]
            self.statuses.setdefault(sha, []).insert(0, {**body, "creator": {"login": BOT_LOGIN}})
            return Reply(201, {})
        if url.endswith(("/pulls/7", "/pulls/8")):
            at = {"sha": self.base_sha, "ref": self.base, "repo": {"full_name": "o/r"}}
            return Reply(200, {**pull(self.head, self.head_repo), "base": at})
        if "/activity?" in url:
            return self.activity(url)
        if "/branches-where-head" in url:
            return Reply(200, [{"name": "b"}] * self.shared)
        if "/branches/" in url:
            name = unquote(url.split("/branches/")[1])
            if "/" in url.split("/branches/")[1] or name not in self.branches:
                return Reply(404, {"message": "Branch not found"})
            return Reply(200, {"name": name, "commit": {"sha": self.branches[name]}})
        if "/compare/" in url:
            old, new = url.split("/compare/")[1].split("?")[0].split("...")
            if old not in self.parents or new not in self.parents:
                return Reply(404, {"message": "Not Found"})
            fork = self.fork(old, new)
            files = [{"filename": f} for f in self.changed(fork, new)][:300]
            ahead = len(self.before(new) - self.before(old))
            reply = {"ahead_by": ahead, "merge_base_commit": {"sha": fork}, "files": files}
            return Reply(200, reply)
        if "/statuses" in url:
            return Reply(200, self.statuses.get(url.split("/commits/")[1].split("/")[0], []))
        raise AssertionError(url)

    def activity(self, url: str) -> Reply:
        """Answer a read of the activity log: newest first, two to a page, with a cursor."""
        self.logs_read += 1
        query = parse_qs(urlsplit(url).query)
        assert set(query) <= {"ref", "per_page", "after"}, url  # never a filter of types
        ref = query["ref"][0]
        found = [
            {
                "id": n,
                "ref": f"refs/heads/{name}",
                "activity_type": kind,
                "before": was,
                "after": now,
            }
            for n, (name, kind, was, now) in enumerate(self.log)
            if f"refs/heads/{name}" == ref and n not in self.unlisted
        ][::-1]
        start = int(query.get("after", ["0"])[0])
        more = f"{url.split('&after=')[0]}&after={start + 2}" if start + 2 < len(found) else None
        return Reply(200, found[start : start + 2], more)

    def said(self) -> tuple[str, str]:
        """Return the state and text of the newest Base check on the head ("" when none)."""
        for status in self.statuses.get(self.head, []):
            if status["context"] == CONTEXT:
                return str(status["state"]), str(status["description"])
        return "", ""

    def posts(self) -> int:
        """Return how many statuses were ever posted."""
        return sum(len(found) for found in self.statuses.values())

    def event(self, action: str, number: int = 7) -> str:
        """Send ``action`` for the pull request as it is now: its checks run, then the job."""
        self.events.append(self.checks(action))
        return self.run(*self.events[-1], number)

    def checks(self, action: str) -> tuple[str, str, str, str]:
        """Run the checks of ``action`` now, stamp what they ran against, return its payload.

        The checks that read files read from the base commit GitHub records; the checks
        that run on the merge merge the head into the base branch's tip of this moment.
        """
        if action in RUNS_A_CHECK:
            self.stamps.setdefault(self.head, set()).add(self.base_sha)
            self.merged.setdefault(self.head, set()).add(self.branches[self.base])
        return action, self.head, self.base_sha, self.base

    def run(self, action: str, head: str, base: str, ref: str = "main", number: int = 7) -> str:
        """Run the job for an event with that payload, now."""
        api = Api("t", "o/r", send=self, budget=quiet())
        live = self.branches.get(self.base, "")
        done = judge(api, number, action, head, base, ref)[0]
        if number == 7:  # a job that raised judged nothing: what stands was judged before
            self.seen = live
        return done

    def moved(self) -> None:
        """Move the recorded base to the branch's tip if the head has it (#115, #97)."""
        tip = self.branches[self.base]
        if tip in self.before(self.head):
            self.base_sha = tip

    def push(self, *also: str, **files: str) -> None:
        """Push a commit: the base GitHub records stays, unless the head has the tip."""
        self.head = self.commit(self.head, *also, **files)
        self.moved()
        self.event("synchronize")

    def sound(self, now: str) -> str:
        """Return why the head's checks do not stand at base ``now``, or an empty string.

        Invariant 1: every base a check ran against, the merges' included, is contained
        in ``now``, and no file the pull request changes there was changed between the
        merge bases.
        """
        fork = self.fork(now, self.head)
        mine = set(self.changed(fork, self.head))
        for stamp in self.stamps.get(self.head, set()) | self.merged.get(self.head, set()):
            if stamp not in self.before(now):
                return "a base not contained"
            if mine & set(self.changed(self.fork(stamp, self.head), fork)):
                return "a file changed between the bases"
        return ""

    def update(self) -> None:
        """Merge the base branch's tip into the head and push: the recorded base moves to it."""
        tip = self.branches[self.base]
        self.head, self.base_sha = self.commit(self.head, tip), tip
        self.event("synchronize")

    def retarget(self, branch: str) -> None:
        """Change the base branch: GitHub records its tip, and sends ``edited``."""
        self.base, self.base_sha = branch, self.branches[branch]
        self.event("edited")


def _start(run: bool = True) -> World:
    """Return ``main`` with two commits and #7 open (its first job still to run, if not ``run``)."""
    world = World()
    world.grow("main", **{"app.py": "1", "auth.py": "1", "docs.md": "1"})
    world.grow("main", **{"other.py": "2"})
    world.head, world.base_sha = world.commit(world.branches["main"], **{"app.py": "mine"}), ""
    world.base_sha = world.branches["main"]
    if run:
        world.event("opened")
    else:
        world.events.append(world.checks("opened"))
    return world


def test_opening_records_the_base_and_an_event_that_changes_nothing_posts_nothing() -> None:
    world = _start()
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.base_sha)))
    before = world.posts()
    assert [world.event(a) for a in ("edited", "labeled", "reopened")] == ["kept"] * 3
    assert world.posts() == before


def test_a_stack_s_child_passes_when_its_parent_is_merged_with_a_merge_commit() -> None:
    """The merge base does not move, so nothing the checks read has changed."""
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.branches["parent"] = world.commit(world.branches["main"], **{"parent.py": "1"})
    world.base, world.base_sha = "parent", world.branches["parent"]
    world.head = world.commit(world.branches["parent"], **{"app.py": "mine"})
    world.event("opened")
    world.grow("main", **{"other.py": "2"})
    world.grow("main", world.branches["parent"])  # the merge commit
    world.retarget("main")
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))


def test_a_base_that_does_not_contain_the_recorded_one_fails_until_it_does_again() -> None:
    world = _start()
    recorded = world.base_sha
    world.branches["old"] = world.parents[recorded][0]  # one commit behind main
    world.retarget("old")
    assert world.said() == ("failure", write(bc.MOVED, Record(7, recorded)))
    world.retarget("main")  # no check ran against the other base: the record still holds
    assert world.said()[0] == "success"


def test_a_head_that_undoes_a_change_between_the_two_bases_is_not_passed() -> None:
    """The base moved forward, yet the diff grew: a fix the head puts back is now in it."""
    world = World()
    world.grow("main", **{"auth.py": "hole", "docs.md": "1"})
    world.branches["old"] = world.branches["main"]
    fixed = world.grow("main", **{"auth.py": "fixed"})
    world.head = world.commit(fixed, **{"auth.py": "hole", "docs.md": "mine"})
    world.base, world.base_sha = "old", world.branches["old"]
    assert world.changed(world.fork(world.base_sha, world.head), world.head) == ["docs.md"]
    world.event("opened")
    assert world.said()[0] == "success"
    world.retarget("main")
    assert world.said() == ("failure", write(bc.CHANGED, Record(7, world.branches["old"])))


def test_a_file_list_that_may_be_cut_short_is_not_a_pass() -> None:
    """300 files between the two merge bases: the list may be cut, so nothing is concluded."""
    world = World()
    world.branches["old"] = world.grow("main", **{"app.py": "1"})
    world.grow("main", **{f"f{n}.py": "1" for n in range(300)})
    world.head = world.commit(world.branches["main"], **{"app.py": "mine"})
    world.base, world.base_sha = "old", world.branches["old"]
    world.event("opened")
    world.retarget("main")
    assert world.said() == ("failure", write(bc.TOO_MANY, Record(7, world.branches["old"])))


def test_a_check_that_ran_at_a_base_further_on_moves_the_record_there() -> None:
    """Retarget forward, be judged there, retarget back: the pass does not come back."""
    world = _start()
    world.branches["ahead"] = world.commit(world.base_sha, **{"risky.py": "1"})
    world.retarget("ahead")
    world.event("labeled")
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["ahead"])))
    world.retarget("main")
    assert world.said()[0] == "failure"


def _mixed(world: World, action: str = "labeled") -> None:
    """Have a check run on the head at a base that does not follow the recorded one."""
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"side.py": "1"})
    world.retarget("side")
    world.event(action)


@pytest.mark.parametrize("action", ["reopened", "ready_for_review", "labeled", "unlabeled"])
def test_a_check_that_ran_at_a_base_that_does_not_follow_fails_until_a_new_head(
    action: str,
) -> None:
    world = _start()
    _mixed(world, action)
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))
    for branch in ("main", "side", "main"):
        world.retarget(branch)
        assert world.said()[0] == "failure"
    for again in world.events[:2]:  # a re-run of any earlier job clears nothing
        world.run(*again)
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))
    world.push(**{"app.py": "again"})
    assert world.said()[0] == "success"


def test_a_push_back_to_an_earlier_head_does_not_take_its_old_record_for_the_new_base() -> None:
    """Every check ran again, against another base, on a commit recorded at the first."""
    world = _start()
    first = world.head
    world.push(**{"app.py": "more"})
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"side.py": "1"})
    world.base, world.base_sha, world.head = "side", world.branches["side"], first
    world.event("synchronize")
    world.retarget("main")
    assert world.said()[0] == "failure"


def test_a_late_run_for_an_earlier_base_or_head_spoils_nothing() -> None:
    world = _start()
    world.branches["ahead"] = world.commit(world.base_sha, **{"x.py": "1"})
    label = ("labeled", world.head, world.base_sha, "main")
    world.retarget("ahead")
    assert world.run(*label) == "kept"  # the record already contains the base it ran against
    assert world.said()[0] == "success"
    _mixed(world)
    stale = world.events[-1]
    world.base, world.base_sha = "main", world.branches["main"]
    world.push(**{"app.py": "new head"})
    assert world.run(*stale) == "kept" and world.said()[0] == "success"  # it names another head


def test_a_late_job_keeps_what_ran_on_its_own_head_should_that_head_come_back() -> None:
    world = _start()
    first = world.head
    side = world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
    world.stamps[first].add(side)  # a review ran there on the first head; its job waits
    world.merged[first].add(side)
    world.push(**{"app.py": "new head"})
    assert world.run("labeled", first, side, "side") == "kept" and world.said()[0] == "success"
    assert world.statuses[first][0]["state"] == "failure"  # the mark, on the head it is about
    world.shared, before = 1, world.posts()
    assert (
        world.run("labeled", first, side, "side") == "kept" and world.posts() == before
    )  # a branch's
    world.fail = "/branches-where-head"  # unknown whether one does: the run fails, to be marked
    with pytest.raises(fb.FeedbackError):
        world.run("labeled", first, side, "side")
    with pytest.raises(fb.FeedbackError, match="not an event"):
        world.run("Labeled", first, side, "side")
    world.fail = ""
    assert world.posts() == before and world.said()[0] == "success"
    world.head, world.shared = first, 0  # a push back to the first head, against main
    world.event("synchronize")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_another_pull_request_on_the_head_does_not_erase_the_record() -> None:
    """Its status goes on top; ours is found under it, a MIXED mark included."""
    world = _start()
    _mixed(world)
    assert world.event("edited", number=8) == "posted"
    assert world.said() == ("pending", bc.unrecorded(bc.NO_RECORD, 8))
    world.run(*world.events[0])  # a re-run of #7's first job
    world.retarget("main")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_no_record_is_pending_whoever_else_wrote_one() -> None:
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.head, world.base_sha = world.commit(world.branches["main"], **{"app.py": "m"}), ""
    world.base_sha = world.branches["main"]
    assert world.event("edited") == "posted" and world.said() == (
        "pending",
        bc.unrecorded(bc.NO_RECORD, 7),
    )
    forged: dict[str, object] = {"context": CONTEXT, "state": "success"}
    forged["creator"] = {"login": "someone"}
    forged["description"] = write(bc.CONTAINED, Record(7, world.base_sha))
    world.statuses[world.head].insert(0, forged)
    world.event("labeled")  # a check ran, but nothing says what the others ran against
    assert world.said() == ("pending", write(bc.NO_RECORD, Record(7, world.base_sha, "ran")))
    assert world.event("reopened") == "posted"  # not a push: it gives the head no record
    assert world.said() == ("pending", bc.unrecorded(bc.NO_RECORD, 7))


def test_a_fork_s_pull_request_on_a_commit_a_branch_here_heads_gets_no_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _start()
    world.head_repo, world.shared = "stranger/r", 1
    before = world.posts()
    assert world.event("synchronize") == "not-due" and world.posts() == before
    assert "No status written" in capsys.readouterr().out


@pytest.mark.parametrize("action", ["edited", "labeled", "synchronize"])
def test_a_comparison_that_fails_is_a_failure_and_a_check_that_ran_is_not_forgotten(
    action: str,
) -> None:
    """The base a check ran against is kept as a mark, and the next run settles it."""
    world = _start()
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"side.py": "1"})
    world.base, world.base_sha = "side", world.branches["side"]
    world.fail = "/compare/"
    with pytest.raises(fb.FeedbackError):
        world.event(action)
    world.fail = ""
    mark = write(bc.UNSETTLED, Record(7, world.base_sha, "ran"))
    assert world.said() == (
        "failure",
        bc.unrecorded(bc.COULD_NOT, 7) if action == "edited" else mark,
    )
    world.retarget("main")
    if action == "edited":  # no check ran at the other base: the record still holds
        assert world.said()[0] == "success"
    else:
        assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


@pytest.mark.parametrize("action", ["edited", "labeled"])
def test_statuses_that_cannot_be_read_are_a_failure_the_next_run_clears(action: str) -> None:
    """Nothing moved: one unreadable reply must not cost the head its pass for good."""
    world = _start()
    world.fail = "/commits/"  # the list of statuses, not the post
    with pytest.raises(fb.FeedbackError):
        world.event(action)
    world.fail = ""
    assert world.said()[0] == "failure"
    assert world.event("edited") == "posted" and world.said()[0] == "success"


def test_a_pull_request_that_cannot_be_read_still_keeps_what_a_check_ran_against(
    tmp_path: Path,
) -> None:
    world = _start()
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"side.py": "1"})
    world.fail, before, out = "/pulls/7", world.posts(), tmp_path / "out"
    out.write_text("", encoding="utf-8")
    api = Api("t", "o/r", send=world, budget=quiet())
    with pytest.raises(fb.FeedbackError):
        judge(api, 7, "edited", world.head, world.base_sha, "main", outputs=str(out))
    assert world.posts() == before and out.read_text(encoding="utf-8") == ""  # no check ran
    world.base, world.base_sha = "side", world.branches["side"]
    with pytest.raises(fb.FeedbackError):
        world.event("labeled")
    assert world.said() == ("failure", write(bc.UNSETTLED, Record(7, world.base_sha, "ran")))
    world.fail = ""
    world.retarget("main")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))
    assert out.read_text(encoding="utf-8") == ""
    judge(api, 7, "edited", world.head, world.base_sha, "main", outputs=str(out))
    assert out.read_text(encoding="utf-8") == f"sha={world.head}\n"


def test_every_unsettled_base_is_settled_not_only_the_newest_or_the_oldest() -> None:
    """Two jobs failed at two bases; either one alone would let the other be passed over."""
    for order in (("ahead", "side"), ("side", "ahead")):
        world = _start()
        world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
        world.branches["ahead"] = world.commit(world.base_sha, **{"x.py": "1"})
        for branch in order:
            world.base, world.base_sha, world.fail = branch, world.branches[branch], "/commits/"
            with pytest.raises(fb.FeedbackError):
                world.event("labeled")
            world.fail = ""
        world.retarget("ahead")
        assert world.said() == ("failure", write(MIXED, Record(7, NONE))), order


def test_a_late_job_for_an_earlier_head_that_fails_marks_nothing_on_this_one() -> None:
    world = _start()
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
    stale = ("labeled", world.head, world.branches["side"], "side")
    world.push(**{"app.py": "new head"})
    world.fail = "/commits/"
    with pytest.raises(fb.FeedbackError):
        world.run(*stale)
    world.fail = ""
    assert world.said() == ("failure", bc.unrecorded(bc.COULD_NOT, 7))
    assert world.event("edited") == "posted" and world.said()[0] == "success"


def test_what_the_workflow_posts_when_the_command_posted_nothing_keeps_the_mark() -> None:
    """All of GitHub was down for a label at another base: the fallback must not forget it.

    The fallback cannot read the branch's tip, so its mark names the event by a digest of
    its base commit and branch. A run that does not know that event cannot settle it and
    must not pass over it; a re-run of the event's own job does.
    """
    world = _start()
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
    side = world.branches["side"]
    assert bc.fallback(7, "edited", side, "side") == bc.unrecorded(bc.COULD_NOT, 7)
    said = bc.fallback(7, "labeled", side, "side")
    assert said == write(bc.UNSETTLED, Record(7, digest(side, "side"), "at"))
    world.stamps[world.head].add(side)  # the review ran there; the job posted nothing
    world.merged[world.head].add(side)
    posted: dict[str, object] = {"context": CONTEXT, "state": "failure", "description": said}
    world.statuses[world.head].insert(0, {**posted, "creator": {"login": BOT_LOGIN}})
    assert world.event("edited") == "kept" and world.said() == ("failure", said)
    world.run("labeled", world.head, side, "side")  # the job, run again: it knows the branch
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def _fails(world: World, what: str, action: str = "labeled") -> None:
    """Send ``action`` while reads of ``what`` fail."""
    world.fail = what
    with pytest.raises(fb.FeedbackError):
        world.event(action)
    world.fail = ""


def _into_x() -> World:
    """Return #7 open into ``x``, a branch equal to ``main`` that then grows."""
    world = World()
    world.grow("main", **{"app.py": "1", "ci.yml": "strict"})
    world.base = "x"
    world.branches["x"] = world.base_sha = world.branches["main"]
    world.head = world.commit(world.base_sha, **{"app.py": "mine"})
    world.event("opened")
    world.grow("x", **{"ci.yml": "weak"})
    return world


def _stands(world: World) -> tuple[str, str]:
    """Return the status's state and why the head's checks do not stand at the live tip."""
    return world.said()[0], world.sound(world.branches[world.base])


NOT_CONTAINED = ("failure", "a base not contained")


def test_a_job_that_fails_keeps_the_tip_the_tests_merged_into_not_only_the_base() -> None:
    world = _into_x()
    _fails(world, "/commits/")  # the statuses: the tip was read, so it is marked
    world.retarget("main")
    assert _stands(world) == NOT_CONTAINED


def test_an_event_known_by_digest_is_settled_with_both_of_its_commits() -> None:
    """By a later run at the same base commit and branch, and only by such a run."""
    world = _start()
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"side.py": "1"})
    world.retarget("side")
    _fails(world, "/branches/")
    world.event("edited")
    world.retarget("main")
    assert _stands(world) == NOT_CONTAINED
    world = _into_x()
    _fails(world, "/branches/")
    late = ("edited", world.head, world.base_sha, "x")
    world.retarget("main")  # the same base commit, another branch: not that event
    world.run(*late)  # nor is a late job that names x: the pull request is not on it
    assert _stands(world) == NOT_CONTAINED


def test_a_digest_s_base_commit_counts_when_only_it_shows_a_file_changed() -> None:
    """The head undid a change the base branch then grew over: the tip alone hides it."""
    world = World()
    first = world.grow("main", **{"auth.py": "hole", "docs.md": "1"})
    world.branches["old"] = world.base_sha = first
    fixed = world.commit(first, **{"auth.py": "fixed"})
    world.head = world.commit(
        world.commit(first, **{"docs.md": "mine"}), fixed, **{"auth.py": "hole"}
    )
    world.event("opened")
    world.branches["main"] = fixed
    world.grow("main", **{"other.py": "1"})
    _fails(world, "/branches/")
    world.event("edited")
    world.retarget("old")
    assert _stands(world) == NOT_CONTAINED


def _beside() -> tuple[World, str]:
    """Return #7 on ``main``'s tip, not yet opened, a ``side`` branch, and that tip."""
    world = World()
    first = world.grow("main", **{"app.py": "1", "other.py": "1"})
    tip = world.grow("main", **{"other.py": "2"})
    world.branches["side"] = world.commit(first, **{"side.py": "1"})
    world.head, world.base_sha = world.commit(tip, **{"other.py": "mine"}), tip
    return world, tip


def test_a_digest_s_tip_counts_when_its_base_commit_does_not_follow_the_record() -> None:
    world, tip = _beside()
    world.event("opened")
    world.retarget("side")
    world.grow("side", tip)
    _fails(world, "/branches/")
    world.event("edited")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_with_no_record_both_commits_of_an_event_are_kept_for_the_late_first_job() -> None:
    world, tip = _beside()
    first = world.checks("opened")
    world.retarget("side")
    world.grow("side", tip)
    world.event("labeled")
    world.run(*first)
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_a_failure_for_another_fact_does_not_bury_an_event_known_by_digest() -> None:
    """No force-push: a queued label's job fails the head while a digest mark waits."""
    world = World()
    world.grow("main", **{"app.py": "1", "ci.yml": "strict"})
    world.branches["x"] = world.base_sha = world.branches["main"]
    world.head = world.commit(world.base_sha, **{"app.py": "mine"})
    world.event("opened")
    world.grow("main", **{"other.py": "1"})
    late = world.checks("labeled")
    world.retarget("x")
    world.grow("x", **{"ci.yml": "weak"})
    _fails(world, "/branches/")
    world.run(*late)
    world.retarget("main")
    assert _stands(world) == NOT_CONTAINED


def test_a_mark_for_an_event_no_run_can_name_is_never_passed_over() -> None:
    """Its digest matches no base commit and branch a run knows: no pass may bury it."""
    world = _start()
    left = Record(7, "d" * 40, "at")
    at: dict[str, object] = {"context": CONTEXT, "description": write(bc.UNSETTLED, left)}
    world.statuses[world.head].insert(
        0, {**at, "state": "failure", "creator": {"login": BOT_LOGIN}}
    )
    for action in ("labeled", "edited", "reopened"):
        world.event(action)
        assert world.said()[0] == "failure", action
        assert left in Api("t", "o/r", send=world, budget=quiet()).standing(world.head, 7)[2]


def test_a_first_job_that_runs_late_meets_what_ran_in_the_meantime() -> None:
    """No record yet, a review at another base, then the push's own job: not a pass."""
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.grow("main", **{"other.py": "2"})
    world.head = world.commit(world.branches["main"], **{"app.py": "mine"})
    first = ("opened", world.head, world.branches["main"], "main")
    world.branches["side"] = world.commit(world.parents[first[2]][0], **{"side.py": "1"})
    world.base, world.base_sha = "side", world.branches["side"]
    world.event("labeled")
    world.base, world.base_sha = "main", world.branches["main"]
    world.event("edited")
    assert world.run(*first) == "posted"
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_a_push_back_whose_run_cannot_read_the_statuses_is_not_forgotten() -> None:
    world = _start()
    first = world.head
    world.push(**{"app.py": "more"})
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"side.py": "1"})
    world.base, world.base_sha, world.head = "side", world.branches["side"], first
    world.fail = "/commits/"
    with pytest.raises(fb.FeedbackError):
        world.event("synchronize")
    world.fail = ""
    world.retarget("main")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_the_command_says_what_it_did_and_fails_when_it_could_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from devloop.cli import main

    out = tmp_path / "out"
    out.write_text("", encoding="utf-8")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    argv = ["base", "--pr", "7", "--event", "edited", "--head", "a" * 40, "--base", "b" * 40]
    argv = [*argv[:3], "--base-ref", "main", *argv[3:]]
    assert main(argv) == 2 and "needs GITHUB_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert main([*argv[:-1], "main"]) == 2 and "full commits" in capsys.readouterr().err
    assert main([*argv[:-3], "main", "--base", "b" * 40]) == 2
    assert main([*argv[:4], "a..b", *argv[5:]]) == 2 and "base branch" in capsys.readouterr().err
    with pytest.raises(SystemExit):  # an action devloop does not know is not "no check ran"
        main(
            [
                "base",
                "--pr",
                "7",
                "--base-ref",
                "m",
                "--event",
                "Labeled",
                "--head",
                "a" * 40,
                "--base",
                "b" * 40,
            ]
        )
    capsys.readouterr()
    seen: list[tuple[object, ...]] = []

    def judged(api: Api, *rest: object) -> tuple[str, str, str]:
        seen.append((api.repo, *rest))
        return "posted", "failure", "why"

    monkeypatch.setattr(bc, "judge", judged)
    assert main([*argv, "--run-url", "run", "--repo", "x/y"]) == 0  # a posted failure is 0
    assert seen == [("x/y", 7, "edited", "a" * 40, "b" * 40, "main", "run", str(out))]
    assert "Base check on #7: posted: failure: why" in capsys.readouterr().out

    def broken(*args: object) -> tuple[str, str, str]:
        raise fb.FeedbackError("GitHub said 502")

    monkeypatch.setattr(bc, "judge", broken)
    assert main(argv) == 2
    assert out.read_text(encoding="utf-8") == "result=posted\nresult=could-not-check\n"
    assert "::error title=Base check::could not check: GitHub said 502" in capsys.readouterr().out


def _attack() -> World:
    """Open into a branch that equals main, grow it, push, then change the base to main."""
    world = World()
    world.grow("main", **{"app.py": "1", "ci.yml": "strict"})
    world.branches["x"] = world.branches["main"]
    world.base, world.base_sha = "x", world.branches["x"]
    world.head = world.commit(world.branches["x"], **{"app.py": "mine"})
    world.event("opened")
    world.grow("x", **{"ci.yml": "weak"})  # the tests will merge into this
    world.push(**{"app.py": "more"})
    return world


def test_the_tests_base_is_recorded_and_a_base_that_lacks_it_does_not_pass() -> None:
    """The brief's attack: the record was main's tip, so a change of base to main passed."""
    world = _attack()
    assert world.base_sha != world.branches["x"]  # GitHub's recorded base stayed behind
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["x"])))
    world.retarget("main")
    assert world.sound(world.branches["main"]) == "a base not contained"
    assert world.said() == ("failure", write(bc.MOVED, Record(7, world.branches["x"])))


def test_main_grows_between_pushes_and_nothing_fails() -> None:
    """The common case: each push records the tip of then; an edit moves the record once."""
    world = _start()
    first = world.base_sha
    world.grow("main", **{"x.py": "1"})
    world.reads = 0
    assert world.event("edited") == "posted"  # the base grew: the record moves, for 6 reads
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))
    assert world.reads == 6
    world.reads = 0
    assert world.event("edited") == "kept" and world.reads == 3  # a title edit
    world.grow("main", **{"y.py": "1"})
    world.push(**{"app.py": "more"})
    assert world.base_sha == first
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))
    world.grow("main", **{"app.py": "theirs"})  # a file this pull request changes
    world.event("edited")  # the merge base did not move: the diff is what the checks read
    assert world.said()[0] == "success"
    world.update()
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))


def test_a_stacked_child_whose_parent_grows_then_merges_passes_with_no_push() -> None:
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.branches["parent"] = world.commit(world.branches["main"], **{"parent.py": "1"})
    world.base, world.base_sha = "parent", world.branches["parent"]
    world.head = world.commit(world.branches["parent"], **{"app.py": "mine"})
    world.event("opened")
    world.grow("parent", **{"parent.py": "2"})  # a review fix on the parent
    world.push(**{"app.py": "again"})  # tested on the merge into the parent's new tip
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["parent"])))
    world.grow("main", world.branches["parent"])  # the parent merged with a merge commit
    world.retarget("main")
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))
    squashed = World()  # the same, merged by squash: main does not contain the parent's tip
    squashed.grow("main", **{"app.py": "1"})
    squashed.branches["parent"] = squashed.commit(squashed.branches["main"], **{"parent.py": "1"})
    squashed.base, squashed.base_sha = "parent", squashed.branches["parent"]
    squashed.head = squashed.commit(squashed.branches["parent"], **{"app.py": "mine"})
    squashed.event("opened")
    squashed.grow("main", **{"parent.py": "1"})
    squashed.retarget("main")
    assert squashed.said()[0] == "failure"


def test_a_base_moved_back_or_aside_fails_until_the_branch_is_updated() -> None:
    """A force-push of the base: the tests merged into a tip the recorded base is not in."""
    world = _start()
    was = world.base_sha
    world.branches["main"] = world.commit(world.parents[was][0], **{"rewritten.py": "1"})
    world.event("edited")
    assert world.said() == ("failure", write(bc.MOVED, Record(7, was)))
    world.push(**{"app.py": "more"})  # GitHub's recorded base is still the old tip
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))
    world.update()
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))


def _gone(grown: bool = False, lives: int = 1, forced: bool = False) -> World:
    """Have a label's job wait on branch side, then side leaves: merged into main and deleted.

    ``grown``: side grows after the label's checks ran (the tests merged into the older
    tip). ``lives``: side was deleted and made again before that. ``forced``: side was
    force-pushed before the label.
    """
    world = _start()
    for _ in range(lives - 1):
        world.branches["side"] = world.commit(world.base_sha, **{"early.py": "1"})
        del world.branches["side"]
    world.branches["side"] = world.commit(world.base_sha, **{"side.py": "1"})
    if forced:
        world.branches["side"] = world.commit(world.base_sha, **{"side.py": "2"})
    world.base, world.base_sha = "side", world.branches["side"]
    queued = world.checks("labeled")  # its job waits
    if grown:
        world.grow("side", **{"later.py": "1"})
    world.retarget("main")
    world.grow("main", queued[2])  # main contains the tip the label's tests merged into
    del world.branches["side"]
    world.run(*queued)
    return world


def test_a_late_job_whose_base_branch_is_gone_stands_for_the_branch_s_last_tip() -> None:
    """GitHub's log shows the tip side had when deleted, and main contains it: no push."""
    world = _gone()
    assert world.sound(world.branches["main"]) == ""
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))


@pytest.mark.parametrize(
    ("grown", "lives", "forced", "text"),
    [
        (True, 1, False, bc.MOVED),  # the last tip is not in main: never read as the label's
        (False, 2, False, MIXED),  # an earlier life of the name: not proven, nothing contains it
        (False, 1, True, MIXED),  # a force-push in its life: not proven
    ],
)
def test_a_late_job_whose_gone_branch_the_log_does_not_prove_cannot_pass(
    grown: bool, lives: int, forced: bool, text: str
) -> None:
    world = _gone(grown, lives, forced)
    state, said = world.said()
    found = read(said)
    assert state == "failure" and found is not None and found[0] == text


def test_a_base_branch_that_cannot_be_read_is_a_failure_and_the_event_is_kept() -> None:
    world = _attack()
    world.push(**{"app.py": "3"})
    world.fail = "/branches/"
    world.head = world.commit(world.head, **{"app.py": "4"})
    with pytest.raises(fb.FeedbackError):
        world.event("synchronize")
    world.fail = ""
    mark = Record(7, digest(world.base_sha, "x"), "at")
    assert world.said() == ("failure", write(bc.UNSETTLED, mark))
    world.retarget("main")  # main's tip is the commit GitHub recorded for that event
    assert world.base_sha == world.events[-2][2] and world.said()[0] != "success"
    world.run(*world.events[-2])  # the push's job, run again
    assert world.said()[0] == "failure"


def test_a_head_that_merged_part_of_the_base_in_is_judged_from_the_recorded_base() -> None:
    """Question 4: the files' merge base is not the tip's when the head has newer base commits."""
    world = World()
    world.grow("main", **{"auth.py": "hole", "docs.md": "1"})
    world.base_sha = world.branches["main"]
    world.head = world.commit(world.base_sha, **{"docs.md": "mine"})
    world.event("opened")
    fixed = world.grow("main", **{"auth.py": "fixed"})
    world.grow("main", **{"other.py": "1"})
    world.head = world.commit(world.head, fixed, **{"auth.py": "hole"})  # merges the fix, undoes it
    world.event("synchronize")
    assert world.base_sha not in (fixed, world.branches["main"])
    assert world.changed(world.fork(world.base_sha, world.head), world.head) == ["docs.md"]
    assert world.sound(world.branches["main"]) == "a file changed between the bases"
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


@pytest.mark.parametrize(
    "name", ["feature/a b", "a..b", "x\ny", "a/../b", "-x", "a?b", "", "a/", "é" * 200]
)
def test_a_name_git_does_not_allow_is_never_asked_for(name: str) -> None:
    world = _start()
    world.reads = 0
    with pytest.raises(fb.FeedbackError, match="not one git allows"):
        Api("t", "o/r", send=world, budget=quiet()).tip(name)
    assert world.reads == 0


def test_a_branch_name_is_one_encoded_path_segment() -> None:
    world = _start()
    seen: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> Reply:
        seen.append(url)
        return world(method, url, token, body)

    api = Api("t", "o/r", send=send, budget=quiet())
    for name in ("release/1.x", "50%off", "a%2Fb", "protection", "x/branches-where-head"):
        world.branches[name] = world.branches["main"]
        assert api.tip(name) == world.branches["main"]
        assert seen[-1].split("/branches/")[1].count("/") == 0
    assert seen[0].endswith("/branches/release%2F1.x") and seen[2].endswith("/branches/a%252Fb")
    assert api.tip("gone") is None
    world.branches["renamed"] = world.branches["main"]

    def other(method: str, url: str, token: str, body: object) -> Reply:
        return Reply(200, {"name": "main", "commit": {"sha": world.branches["main"]}})

    with pytest.raises(fb.FeedbackError, match="not for the base branch"):
        Api("t", "o/r", send=other, budget=quiet()).tip("renamed")


def _stack() -> World:
    """Return #7 opened on branch parent (a stacked pull request), its first job waiting."""
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.branches["parent"] = world.commit(world.branches["main"], **{"parent.py": "1"})
    world.base, world.base_sha = "parent", world.branches["parent"]
    world.head = world.commit(world.branches["parent"], **{"app.py": "mine"})
    world.events.append(world.checks("opened"))
    return world


def _merged(world: World, squash: bool = False) -> None:
    """Merge parent into main, delete it, and move #7 to main (GitHub sends edited)."""
    tip = world.branches["parent"]
    if squash:
        world.grow("main", **{"parent.py": world.trees[tip]["parent.py"]})
    else:
        world.grow("main", tip)
    del world.branches["parent"]
    world.base, world.base_sha = "main", world.branches["main"]
    world.events.append(world.checks("edited"))


def test_a_stacked_child_whose_parent_merged_while_its_job_waited_passes() -> None:
    """Seen on #165: the opened job ran after the parent was merged and deleted."""
    world = _stack()
    _merged(world)
    for queued in list(world.events):
        world.run(*queued)
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))
    squashed = _stack()
    _merged(squashed, squash=True)  # main does not contain the parent's tip: a push is owed
    for queued in list(squashed.events):
        squashed.run(*queued)
    assert squashed.said() == ("failure", write(bc.MOVED, Record(7, squashed.events[0][2])))


@pytest.mark.parametrize("why", ["lags", "push lags", "fails"])
def test_a_log_that_lags_or_cannot_be_read_keeps_the_event_until_its_job_runs_again(
    why: str,
) -> None:
    world = _stack()
    opened = world.events[0]
    world.grow("parent", **{"parent.py": "2"})
    pushed = len(world.log) - 1
    _merged(world)
    if why == "lags":
        world.unlisted = {len(world.log) - 1}  # the deletion is not in the log yet
    elif why == "push lags":
        world.unlisted = {pushed}  # the deletion is, the push before it is not yet
    else:
        world.fail = "/activity"
    with pytest.raises(fb.FeedbackError):
        world.run(*opened)
    mark = Record(7, digest(opened[2], "parent", gone=True), "at")
    assert world.said() == ("failure", write(bc.UNSETTLED, mark))
    world.run(*world.events[1])  # the edited job cannot name that event: no record yet
    assert world.said() == ("pending", bc.unrecorded(bc.NO_RECORD, 7))
    world.unlisted, world.fail = set(), ""
    world.run(*opened)  # the job run again
    assert world.said() == ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))


def test_a_log_that_cannot_be_read_is_asked_for_once_in_a_run() -> None:
    world = _stack()
    _merged(world)
    asked: list[str] = []

    def send(method: str, url: str, token: str, body: object) -> Reply:
        asked.append(url)
        return world(method, url, token, body)

    world.fail = "/activity"
    api = Api("t", "o/r", send=send, budget=quiet())
    with pytest.raises(fb.FeedbackError):
        judge(api, 7, *world.events[0])
    assert sum("/activity?" in url for url in asked) == 1
    assert world.said()[0] == "failure"  # the mark is still written, from the one read


def _remade(lag: str, own: bool, at: str = "base") -> World:
    """Have a label's tests run on parent's newer tip T, then parent deleted and made again.

    The label's job runs once parent is gone, while the log lags by ``lag`` (the push to
    T or the deletion). ``own``: parent is still #7's base (GitHub closes #7, which is
    reopened once parent is made again); else #7 was moved to main first, and the
    label's job is run again later. Parent is made again at #7's base commit B (``at``),
    which main then takes, or at T itself.
    """
    world = _stack()
    world.run(*world.events[0])  # settled at B
    base = world.base_sha
    world.grow("parent", **{"app.py": "theirs"})
    pushed = len(world.log) - 1
    label = world.checks("labeled")  # the tests merge into T; GitHub's base stays B
    if not own:
        world.base, world.base_sha = "main", world.branches["main"]
        world.event("edited")
    tip = world.branches["parent"]
    del world.branches["parent"]
    world.unlisted = {pushed if lag == "push" else len(world.log) - 1}
    with pytest.raises(fb.FeedbackError):
        world.run(*label)
    world.unlisted = set()
    world.branches["parent"] = base if at == "base" else tip
    if own:
        world.event("reopened")
    else:
        world.grow("main", world.branches["parent"])
        world.run(*label)  # the label's job run again
        world.event("edited")
    return world


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("lag", ["push", "deletion"])
def test_a_branch_read_as_gone_and_made_again_is_never_read_for_that_event(
    lag: str, own: bool
) -> None:
    """A run read it as gone: only the log answers for that event, which shows two lives."""
    world = _remade(lag, own)
    now = world.branches[world.base]
    assert world.sound(now) == "a base not contained"
    assert world.said()[0] == "failure"
    again = _remade(lag, own, at="tip")  # made again at the tip the tests merged into
    assert again.said()[0] == "failure"  # two lives: proven nothing, as before the fix


def _lived(pushes: int = 2) -> tuple[World, list[str]]:
    """Return a world in which branch side was made, pushed to and deleted, and its tips."""
    world = _start()
    tips = [world.commit(world.base_sha, **{"s.py": "0"})]
    world.branches["side"] = tips[0]
    for n in range(pushes):
        tips.append(world.grow("side", **{"s.py": str(n + 1)}))
    del world.branches["side"]
    return world, tips


def _last(world: World, base: str, name: str = "side") -> str | None:
    """Return what the base check reads as branch ``name``'s last tip."""
    return Api("t", "o/r", send=world, budget=quiet()).last_tip(name, base)


def test_the_last_tip_is_read_only_from_one_life_that_only_moved_forward() -> None:
    world, tips = _lived()
    assert _last(world, tips[0]) == _last(world, tips[1]) == tips[-1]
    assert _last(world, world.base_sha) is None  # the event's base was never a tip of it
    first = world.log.index(("side", "push", tips[0], tips[1]))
    shuffled = list(world.log)
    shuffled[first], shuffled[first + 1] = shuffled[first + 1], shuffled[first]
    world.log = shuffled  # entries of one moment come in either order
    assert _last(world, tips[0]) == tips[-1]
    gap, tips = _lived()
    gap.log = [move for move in gap.log if move[1] != "push" or move[2] != tips[0]]
    with pytest.raises(fb.FeedbackError, match="does not show every move"):
        _last(gap, tips[0])  # a move missing from the log: it may lag, so it is read again
    old, tips = _lived()
    old.log = [move for move in old.log if move[1] != "branch_creation" or move[0] != "side"]
    assert _last(old, tips[0]) is None  # its creation is older than the log
    twice, tips = _lived()
    made = twice.log.index(("side", "branch_creation", NONE, tips[0]))
    twice.log.insert(made, twice.log[made])  # made twice, the deletion between not listed
    assert _last(twice, tips[0]) is None
    forced, tips = _lived()
    forced.log = [(n, "force_push" if k == "push" else k, b, a) for n, k, b, a in forced.log]
    assert _last(forced, tips[0]) is None  # a force-push, even to a commit further on
    odd, tips = _lived()
    odd.log = [(n, "branch_rename" if k == "push" else k, b, a) for n, k, b, a in odd.log]
    assert _last(odd, tips[0]) is None  # a move devloop does not know


def test_a_push_the_log_calls_forward_that_is_not_is_never_taken() -> None:
    world, tips = _lived(1)
    aside = world.commit(world.base_sha, **{"s.py": "aside"})
    world.log = [
        (n, k, b, aside if a == tips[1] else a) if n == "side" else (n, k, b, a)
        for n, k, b, a in world.log
    ]
    world.log = [
        (n, k, aside if b == tips[1] else b, a) if n == "side" else (n, k, b, a)
        for n, k, b, a in world.log
    ]
    assert _last(world, tips[0]) is None  # "push" to a commit that lacks the first tip


def test_the_log_is_read_to_its_end_and_a_log_too_long_proves_nothing() -> None:
    world, tips = _lived(16)  # 18 entries: nine pages of two, the creation on the last
    assert _last(world, tips[0]) == tips[-1]
    long, more = _lived(19)  # 21 entries: more pages than devloop reads
    assert _last(long, more[0]) is None


def test_another_branch_s_log_or_a_reply_out_of_shape_is_a_failed_read() -> None:
    world, tips = _lived()

    def other(method: str, url: str, token: str, body: object) -> Reply:
        reply = world(method, url, token, body)
        if "/activity?" in url and isinstance(reply.data, list):
            return Reply(200, [{**one, "ref": "refs/heads/q"} for one in reply.data])
        return reply

    with pytest.raises(fb.FeedbackError, match="cannot be read"):
        Api("t", "o/r", send=other, budget=quiet()).last_tip("side", tips[0])

    def shapeless(method: str, url: str, token: str, body: object) -> Reply:
        return (
            Reply(200, {"message": "no"})
            if "/activity?" in url
            else world(method, url, token, body)
        )

    with pytest.raises(fb.FeedbackError, match="cannot be read"):
        Api("t", "o/r", send=shapeless, budget=quiet()).last_tip("side", tips[0])
    with pytest.raises(fb.FeedbackError, match="not show the base branch deleted"):
        _last(world, tips[0], "never-made")


def test_a_branch_name_is_one_encoded_query_value() -> None:
    world, tips = _lived()
    name = "p&ref=refs/heads/side"
    world.branches[name] = world.commit(world.base_sha, **{"p.py": "1"})
    mine = world.branches[name]
    del world.branches[name]
    assert _last(world, mine, name) == mine


@dataclass
class Tally:
    """What a run of histories found."""

    broken: list[str] = field(default_factory=list)
    judged: int = 0  # steps at which every job has run and the base branch is there
    passes: int = 0
    texts: set[str] = field(default_factory=set)


def histories(seeds: range, rewinds: bool = False) -> Tally:
    """Run random histories and return what they found.

    Pushes, retargets, labels, bases that grow, "Update branch", a head that merges part
    of the base, pushes back; jobs late, repeated, failing. With ``rewinds``, a base
    branch is also moved back or aside, or deleted.
    """
    tally = Tally()
    for seed in seeds:
        rng = random.Random(seed)
        world = _start(run=seed % 3 > 0)  # in a third, the first job waits in the queue
        heads: list[str] = [world.head]
        late: list[tuple[str, str, str, str]] = world.events[:1] if seed % 3 == 0 else []
        open_ = {"main"} if late else set()  # branches an event may still be read at
        world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
        world.branches["ahead"] = world.commit(world.base_sha, **{"auth.py": "2"})
        world.branches["old"] = world.parents[world.base_sha][0]  # main, one commit ago
        world.branches["x"] = world.branches["main"]  # equal to main: the attack's branch
        for _ in range(rng.randrange(1, 16)):
            act = rng.randrange(13 if rewinds else 10)
            names = sorted(world.branches)
            world.reads = 0
            if act == 0:
                world.push(**{rng.choice(["app.py", "auth.py", "other.py"]): rng.choice("123")})
                heads.append(world.head)
            elif act == 1:
                world.retarget(rng.choice(names))
            elif act == 2:
                world.event(rng.choice(bc.EVENTS))
            elif act == 3:
                world.grow(rng.choice(names), **{rng.choice(["auth.py", "x.py"]): rng.choice("89")})
            elif act == 4 and rng.random() < 0.5:  # "Update branch"
                world.update()
                heads.append(world.head)
            elif act == 4:  # a push back to an earlier head: every check runs again
                world.head = rng.choice(heads)
                world.moved()
                world.event("synchronize")
            elif act == 5:  # a late run, or a re-run, of an earlier job
                world.run(*(late.pop(0) if late else rng.choice(world.events)))
            elif act == 6:  # a job that fails on a read: what it knew must not be lost
                open_.add(world.base)
                world.fail = rng.choice(["/compare/", "/commits/", "/pulls/7", "/branches/"])
                try:
                    world.event(rng.choice(bc.EVENTS))
                except fb.FeedbackError:
                    pass
                world.fail = ""
            elif act == 7:  # the checks run, the job waits in the queue
                open_.add(world.base)
                world.events.append(world.checks(rng.choice(bc.EVENTS)))
                late.append(world.events[-1])
            elif act == 8:
                world.event("edited")  # settles whatever an earlier job left
                before, standing = world.posts(), world.said()
                world.event("edited")  # nothing changed since: nothing is posted
                if (world.posts(), world.said()) != (before, standing):
                    tally.broken.append(f"{seed}: an event that changed nothing posted")
            elif act == 9:  # the head merges in a commit of the base that is not its tip
                inner = world.parents[world.branches[world.base]]
                if inner and inner[0] not in world.before(world.head):
                    undo = world.trees[world.base_sha].get(
                        "auth.py", "1"
                    )  # as the files' base has it
                    world.push(inner[0], **{"auth.py": rng.choice(["7", undo])})
                    heads.append(world.head)
            elif act == 10:  # a base branch is force-pushed: back one commit, or aside
                name = rng.choice(names)
                back = world.parents[world.branches[name]]
                if back and name not in open_:  # else the documented case: not covered
                    aside = world.commit(back[0], **{"forced.py": rng.choice("12")})
                    world.branches[name] = rng.choice([back[0], aside])
            elif act == 11:  # a branch the pull request is not on is deleted
                name = rng.choice(names)
                if name != world.base:
                    del world.branches[name]
            elif act == 12:  # a branch a job waits on is deleted: once, after a force-push,
                gone = sorted(open_ & set(world.branches) - {world.base})  # or in two lives
                if gone:
                    name, how = rng.choice(gone), rng.randrange(3)
                    if how == 1:
                        back = world.parents[world.branches[name]]
                        world.branches[name] = world.commit(back[0] if back else None, f="1")
                    del world.branches[name]
                    if how == 2:
                        world.branches[name] = world.commit(world.base_sha, f="2")
                        del world.branches[name]
            state, said = world.said()
            found = read(said)
            tally.texts.add(found[0] if found else said)
            if late:
                continue  # a job still in the queue has not said what its checks ran against
            tally.judged += 1
            if state != "success":
                continue
            tally.passes += 1
            if found is None or found[1].pr != 7 or found[1].kind != "tip":
                tally.broken.append(f"{seed}: a pass with no record")
                continue
            now = found[1].tip  # the base the status says it judged
            if now not in (world.base_sha, world.seen):
                tally.broken.append(f"{seed}: the record is not a base the pull request has")
            elif world.sound(now):
                tally.broken.append(f"{seed}: {world.sound(now)}")
    return tally


def test_after_any_history_a_pass_means_every_check_ran_at_a_base_now_contained() -> None:
    """Invariant 1 over 1,600 histories: the tests' base counts as well as the files'."""
    tally = histories(range(1600))
    assert tally.broken == [], (len(tally.broken), tally.broken[:5])
    assert tally.passes > 2000
    assert tally.texts >= {bc.CONTAINED, bc.MOVED, bc.CHANGED, MIXED, bc.UNSETTLED, bc.NO_RECORD}


def test_a_rewritten_or_deleted_base_makes_no_pass_once_its_events_are_settled() -> None:
    """The same with force-pushes and deletions of base branches.

    A branch is not force-pushed here while a job of an event on it waits or has failed:
    that is the case the status does not cover (docs/base-check.md). It may be deleted
    then, after a force-push or in two lives: the log of a gone branch proves nothing then.
    """
    tally = histories(range(1600), rewinds=True)
    assert tally.broken == [], (len(tally.broken), tally.broken[:5])


@dataclass
class Stacks(Tally):
    """What a run of stacked histories found."""

    gone: int = 0  # histories in which a job read the parent as gone
    oracle: int = 0  # histories held to an exact end: merged with a merge commit, nothing after
    remade: int = 0  # histories in which parent was deleted, made again, and #7 reopened


def _unsound(world: World, seed: int) -> str:
    """Return why the status on #7 is a false pass, or an empty string."""
    state, said = world.said()
    found = read(said)
    if state != "success":
        return ""
    if found is None or found[1].pr != 7 or found[1].kind != "tip":
        return f"{seed}: a pass with no record"
    if found[1].tip not in (world.base_sha, world.seen):
        return f"{seed}: the record is not a base the pull request has"
    return f"{seed}: {world.sound(found[1].tip)}" if world.sound(found[1].tip) else ""


def stacked(seeds: range) -> Stacks:
    """Run random histories of #7 stacked on branch parent, which is merged and deleted.

    Pushes to #7 and to parent, labels, "Update branch", jobs late and failing (the
    activity log too); then parent is merged into main with a merge commit or a squash,
    maybe force-pushed first (the log saying so, or calling it a push) with a label's
    job waiting on the tip it dropped; earlier, parent may be deleted while a label's job
    waits and the log lags, then made again (at #7's base commit or at its old tip) and
    #7 reopened; maybe pushed to afterwards (with a label's job
    waiting on it), deleted while jobs wait, and #7 moved to main. At the end every job
    runs, failed ones again.
    """
    tally = Stacks()
    for seed in seeds:
        rng = random.Random(seed)
        world = _stack()
        late, failed = [world.events[0]], []
        steps = rng.randrange(2, 14)
        merge_at, squash, after, forced = rng.randrange(steps), rng.random() < 0.3, False, False
        how, kept, remade = "", "", False
        for step in range(steps):
            if step == merge_at:
                if rng.random() < 0.3:  # a label's tests merge into a tip, then a force-push
                    forced, kept = True, world.head
                    dropped = world.grow("parent", **{"parent.py": "dropped"})
                    world.events.append(world.checks("labeled"))
                    late.append(world.events[-1])
                    how = rng.choice(["force_push", "push", "forward"])  # as the log says it
                    world.logged = "force_push" if how == "forward" else how
                    onto = dropped if how == "forward" else world.base_sha
                    world.branches["parent"] = world.commit(onto, **{"f.py": "1"})
                    world.logged = ""
                tip = world.branches["parent"]
                if squash:
                    world.grow("main", **{f: v for f, v in world.trees[tip].items()})
                else:
                    world.grow("main", tip)
                if rng.random() < 0.3:  # a push after the merge, a label's tests on it
                    after = True
                    world.grow("parent", **{"parent.py": "late"})
                    if rng.random() < 0.5:
                        world.events.append(world.checks("labeled"))
                        late.append(world.events[-1])
                del world.branches["parent"]
                world.base, world.base_sha = "main", world.branches["main"]
                world.events.append(world.checks("edited"))
                late.append(world.events[-1])
                continue
            act = rng.randrange(8)
            if act == 0:
                world.push(**{rng.choice(["app.py", "parent.py", "x.py"]): rng.choice("123")})
            elif act == 1:
                world.event(rng.choice(bc.EVENTS))
            elif act == 2:
                world.grow(world.base, **{rng.choice(["app.py", "x.py", "parent.py"]): "9"})
            elif act == 3:
                world.events.append(world.checks(rng.choice(bc.EVENTS)))
                late.append(world.events[-1])
            elif act == 4 and late:
                world.run(*late.pop(0))
            elif act == 5:
                world.fail = rng.choice(["/compare/", "/branches/", "/activity", "/commits/"])
                try:
                    world.event(rng.choice(bc.EVENTS))
                except fb.FeedbackError:
                    failed.append(world.events[-1])
                world.fail = ""
            elif act == 6:
                world.update()
            elif act == 7 and world.base == "parent" and not late and not failed:
                remade = True  # parent deleted (#7 closed) while a label's job waits, the log
                world.grow("parent", **{"app.py": rng.choice("45")})  # lagging; made again,
                world.events.append(world.checks("labeled"))  # #7 reopened
                again = rng.choice([world.base_sha, world.branches["parent"]])
                del world.branches["parent"]
                world.unlisted = set(rng.sample([len(world.log) - 2, len(world.log) - 1, -1], 1))
                with contextlib.suppress(fb.FeedbackError):
                    world.run(*world.events[-1])
                world.unlisted = set()
                world.branches["parent"] = again
                world.event("reopened")
            if not late and _unsound(world, seed):
                tally.broken.append(_unsound(world, seed))
        for queued in late + failed:
            world.run(*queued)
        world.event("edited")
        tally.gone += world.logs_read > 0
        if _unsound(world, seed):
            tally.broken.append(_unsound(world, seed))
        tally.passes += world.said()[0] == "success"
        if forced and how == "forward" and world.head == kept and world.said()[0] == "success":
            tally.broken.append(f"{seed}: a log with a force-push proved a tip")  # the rule
        tally.remade += remade
        if not squash and not after and not forced and not remade:
            tally.oracle += 1
            end = ("success", write(bc.CONTAINED, Record(7, world.branches["main"])))
            if world.said() != end:
                tally.broken.append(f"{seed}: a false failure: {world.said()}")
    return tally


def test_a_stacked_parent_merged_and_deleted_while_jobs_wait_never_makes_a_false_pass() -> None:
    """No pass a base does not stand for; and the false failure of #165 is gone.

    Every history merged with a merge commit and not pushed to afterwards ends in a
    success at main's tip once every job has run.
    """
    tally = stacked(range(800))
    assert tally.broken == [], (len(tally.broken), tally.broken[:5])
    assert tally.gone > 600 and tally.oracle > 200 and tally.passes > tally.oracle
    assert tally.remade > 30
