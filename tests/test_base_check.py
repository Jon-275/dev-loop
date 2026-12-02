"""Tests for the Base check status (devloop.base_check).

The identity: a head of a pull request has a record, the newest base that every check
which reads its files from GitHub's recorded base was judged against. The invariant:
``Base check`` is a success on a head only if every such base is contained in the pull
request's base, and no file the pull request changes was changed between the two. The
tests, which run on a merge into the branch's tip, are not covered yet (a known gap).
An event that changes nothing
posts nothing; no record, or a read that failed, is never a success.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from review_helpers import pull

from devloop import base_check as bc
from devloop.base_check import MIXED, judge
from devloop.base_record import CONTEXT, NONE, Api, Record, read, write
from devloop.review import feedback as fb
from devloop.review.github import Reply
from devloop.review.model import BOT_LOGIN


def test_devloop_s_own_texts_fit_beside_the_record() -> None:
    texts = (bc.CONTAINED, bc.MOVED, bc.CHANGED, bc.TOO_MANY, bc.MIXED, bc.UNSETTLED, bc.NO_RECORD)
    for text in texts:
        rec = Record(9_999_999, "d" * 40, "ran" if text in texts[5:] else "tip")
        assert read(write(text, rec)) == (text, rec), text


#: The events on which some check that depends on the base runs: not taken from the code.
RUNS_A_CHECK = ("opened", "synchronize", "reopened", "ready_for_review", "labeled", "unlabeled")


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
    events: list[tuple[str, str, str]] = field(default_factory=list)
    fail: str = ""
    head_repo: str | None = "o/r"
    shared: int = 0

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
        if self.fail and self.fail in url:
            return Reply(403, {"message": "no"})
        if method == "POST":
            assert isinstance(body, dict)
            sha = url.rsplit("/", 1)[1]
            self.statuses.setdefault(sha, []).insert(0, {**body, "creator": {"login": BOT_LOGIN}})
            return Reply(201, {})
        if url.endswith(("/pulls/7", "/pulls/8")):
            at = {"sha": self.base_sha, "repo": {"full_name": "o/r"}}
            return Reply(200, {**pull(self.head, self.head_repo), "base": at})
        if "/branches-where-head" in url:
            return Reply(200, [{"name": "b"}] * self.shared)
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
        self.events.append((action, self.head, self.base_sha))
        if action in RUNS_A_CHECK:
            self.stamps.setdefault(self.head, set()).add(self.base_sha)
        return self.run(action, self.head, self.base_sha, number)

    def run(self, action: str, head: str, base: str, number: int = 7) -> str:
        """Run the job for an event with that payload, now."""
        api = Api("t", "o/r", send=self, sleep=lambda _: None)
        return judge(api, number, action, head, base)[0]

    def push(self, **files: str) -> None:
        """Push a commit: the base GitHub records stays where it was."""
        self.head = self.commit(self.head, **files)
        self.event("synchronize")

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
        world.stamps[world.head] = {world.base_sha}
        world.events.append(("opened", world.head, world.base_sha))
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
    for action, head, base in world.events[:2]:  # a re-run of any earlier job clears nothing
        world.run(action, head, base)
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
    label = ("labeled", world.head, world.base_sha)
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
    world.push(**{"app.py": "new head"})
    assert world.run("labeled", first, side) == "kept" and world.said()[0] == "success"
    assert world.statuses[first][0]["state"] == "failure"  # the mark, on the head it is about
    world.shared, before = 1, world.posts()
    assert world.run("labeled", first, side) == "kept" and world.posts() == before  # a branch's
    world.fail = "/branches-where-head"  # unknown whether one does: the run fails, to be marked
    with pytest.raises(fb.FeedbackError):
        world.run("labeled", first, side)
    with pytest.raises(fb.FeedbackError, match="not an event"):
        world.run("Labeled", first, side)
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
    assert world.said() == ("pending", bc.NO_RECORD)
    world.run(*world.events[0])  # a re-run of #7's first job
    world.retarget("main")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_no_record_is_pending_whoever_else_wrote_one() -> None:
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.head, world.base_sha = world.commit(world.branches["main"], **{"app.py": "m"}), ""
    world.base_sha = world.branches["main"]
    assert world.event("edited") == "posted" and world.said() == ("pending", bc.NO_RECORD)
    forged: dict[str, object] = {"context": CONTEXT, "state": "success"}
    forged["creator"] = {"login": "someone"}
    forged["description"] = write(bc.CONTAINED, Record(7, world.base_sha))
    world.statuses[world.head].insert(0, forged)
    world.event("labeled")  # a check ran, but nothing says what the others ran against
    assert world.said() == ("pending", write(bc.NO_RECORD, Record(7, world.base_sha, "ran")))
    assert world.event("reopened") == "posted"  # not a push: it gives the head no record
    assert world.said() == ("pending", bc.NO_RECORD)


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
    assert world.said() == ("failure", bc.COULD_NOT if action == "edited" else mark)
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
    api = Api("t", "o/r", send=world, sleep=lambda _: None)
    with pytest.raises(fb.FeedbackError):
        judge(api, 7, "edited", world.head, world.base_sha, outputs=str(out))
    assert world.posts() == before and out.read_text(encoding="utf-8") == ""  # no check ran
    world.base, world.base_sha = "side", world.branches["side"]
    with pytest.raises(fb.FeedbackError):
        world.event("labeled")
    assert world.said() == ("failure", write(bc.UNSETTLED, Record(7, world.base_sha, "ran")))
    world.fail = ""
    world.retarget("main")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))
    assert out.read_text(encoding="utf-8") == ""
    judge(api, 7, "edited", world.head, world.base_sha, outputs=str(out))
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
    stale = ("labeled", world.head, world.branches["side"])
    world.push(**{"app.py": "new head"})
    world.fail = "/commits/"
    with pytest.raises(fb.FeedbackError):
        world.run(*stale)
    world.fail = ""
    assert world.said() == ("failure", bc.COULD_NOT)
    assert world.event("edited") == "posted" and world.said()[0] == "success"


def test_what_the_workflow_posts_when_the_command_posted_nothing_keeps_the_mark() -> None:
    """All of GitHub was down for a label at another base: the fallback must not forget it."""
    world = _start()
    world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
    side = world.branches["side"]
    assert bc.fallback(7, "edited", side) == bc.COULD_NOT
    said = bc.fallback(7, "labeled", side)
    assert said == write(bc.UNSETTLED, Record(7, side, "ran"))
    world.stamps[world.head].add(side)  # the review ran there; the job posted nothing
    posted: dict[str, object] = {"context": CONTEXT, "state": "failure", "description": said}
    world.statuses[world.head].insert(0, {**posted, "creator": {"login": BOT_LOGIN}})
    world.event("edited")
    assert world.said() == ("failure", write(MIXED, Record(7, NONE)))


def test_a_mark_this_version_cannot_settle_is_never_passed_over() -> None:
    """An ``at`` mark names no commit to compare: a pass on top of it would bury it."""
    world = _start()
    said = write(bc.UNSETTLED, Record(7, "d" * 40, "at"))
    at: dict[str, object] = {"state": "failure", "context": CONTEXT, "description": said}
    at["creator"] = {"login": BOT_LOGIN}
    world.statuses[world.head].insert(0, at)
    for action in ("labeled", "edited"):
        with pytest.raises(fb.FeedbackError, match="cannot settle"):
            world.event(action)
        assert world.said()[0] == "failure"
    assert (
        Record(7, "d" * 40, "at")
        in Api("t", "o/r", send=world, sleep=lambda _: None).standing(world.head, 7)[2]
    )


def test_a_first_job_that_runs_late_meets_what_ran_in_the_meantime() -> None:
    """No record yet, a review at another base, then the push's own job: not a pass."""
    world = World()
    world.grow("main", **{"app.py": "1"})
    world.grow("main", **{"other.py": "2"})
    world.head = world.commit(world.branches["main"], **{"app.py": "mine"})
    first = ("opened", world.head, world.branches["main"])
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
    assert main(argv) == 2 and "needs GITHUB_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert main([*argv[:-1], "main"]) == 2 and "full commits" in capsys.readouterr().err
    assert main([*argv[:-3], "main", "--base", "b" * 40]) == 2
    with pytest.raises(SystemExit):  # an action devloop does not know is not "no check ran"
        main(["base", "--pr", "7", "--event", "Labeled", "--head", "a" * 40, "--base", "b" * 40])
    capsys.readouterr()
    seen: list[tuple[object, ...]] = []

    def judged(api: Api, *rest: object) -> tuple[str, str, str]:
        seen.append((api.repo, *rest))
        return "posted", "failure", "why"

    monkeypatch.setattr(bc, "judge", judged)
    assert main([*argv, "--run-url", "run", "--repo", "x/y"]) == 0  # a posted failure is 0
    assert seen == [("x/y", 7, "edited", "a" * 40, "b" * 40, "run", str(out))]
    assert "Base check on #7: posted: failure: why" in capsys.readouterr().out

    def broken(*args: object) -> tuple[str, str, str]:
        raise fb.FeedbackError("GitHub said 502")

    monkeypatch.setattr(bc, "judge", broken)
    assert main(argv) == 2
    assert out.read_text(encoding="utf-8") == "result=posted\nresult=could-not-check\n"
    assert "::error title=Base check::could not check: GitHub said 502" in capsys.readouterr().out


def test_after_any_history_a_pass_means_every_check_ran_at_a_base_now_contained() -> None:
    """Pushes, retargets, labels, bases that grow, pushes back; jobs late, repeated, failing."""
    texts: set[str] = set()
    for seed in range(400):
        rng = random.Random(seed)
        world = _start(run=seed % 3 > 0)  # in a third, the first job waits in the queue
        heads: list[str] = [world.head]
        late: list[tuple[str, str, str]] = world.events[:1] if seed % 3 == 0 else []
        world.branches["side"] = world.commit(world.parents[world.base_sha][0], **{"s.py": "1"})
        world.branches["ahead"] = world.commit(world.base_sha, **{"auth.py": "2"})
        world.branches["old"] = world.parents[world.base_sha][0]  # main, one commit ago
        for _ in range(rng.randrange(1, 16)):
            act = rng.randrange(9)
            if act == 0:
                world.push(**{rng.choice(["app.py", "auth.py", "other.py"]): rng.choice("123")})
                heads.append(world.head)
            elif act == 1:
                world.retarget(rng.choice(["main", "side", "ahead", "old"]))
            elif act == 2:
                world.event(rng.choice(bc.EVENTS))
            elif act == 3:
                world.grow(rng.choice(["main", "ahead"]), **{rng.choice(["auth.py", "x.py"]): "9"})
            elif act == 4 and rng.random() < 0.5:  # "Update branch"
                world.update()
                heads.append(world.head)
            elif act == 4:  # a push back to an earlier head: every check runs again
                world.head = rng.choice(heads)
                world.event("synchronize")
            elif act == 5:  # a late run, or a re-run, of an earlier job
                world.run(*(late.pop(0) if late else rng.choice(world.events)))
            elif act == 6:  # a job that fails on a read: what it knew must not be lost
                world.fail = rng.choice(["/compare/", "/commits/", "/pulls/7"])
                try:
                    world.event(rng.choice(bc.EVENTS))
                except fb.FeedbackError:
                    pass
                world.fail = ""
            elif act == 7:  # the checks run, the job waits in the queue
                action = rng.choice(bc.EVENTS)
                if action in RUNS_A_CHECK:
                    world.stamps.setdefault(world.head, set()).add(world.base_sha)
                world.events.append((action, world.head, world.base_sha))
                late.append(world.events[-1])
            else:
                world.event("edited")  # settles whatever an earlier job left
                before, standing = world.posts(), world.said()
                world.event("edited")  # nothing changed since: nothing is posted
                assert (world.posts(), world.said()) == (before, standing), f"{seed}"
            state, said = world.said()
            found = read(said)
            texts.add(found[0] if found else said)
            if state != "success" or late:
                continue  # a job still in the queue has not said what its checks ran against
            assert found is not None and found[1] == Record(7, world.base_sha)
            fork = world.fork(world.base_sha, world.head)
            mine = set(world.changed(fork, world.head))
            for stamp in world.stamps[world.head]:
                assert stamp in world.before(world.base_sha), f"{seed}: a base not contained"
                moved = world.changed(world.fork(stamp, world.head), fork)
                assert not mine & set(moved), f"{seed}: a file changed between the bases"
    assert texts >= {bc.CONTAINED, bc.MOVED, bc.CHANGED, MIXED, bc.UNSETTLED, bc.NO_RECORD}
