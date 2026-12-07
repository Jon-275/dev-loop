"""``devloop gate`` against a fake GitHub: the guards, every failed read, and what is posted.

Invariants (devloop.gate.reader). Nothing is posted for a pull request that is closed,
goes into another branch, or is a fork's on a head a branch here also heads. Pending is
posted once, after those guards. Whatever cannot be read ends as a failure, never a pass.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from budgets import quiet

from devloop import base_record, full_run
from devloop.cli import main as cli
from devloop.config import ConfigError, Gate, parse_config
from devloop.gate import reader, rules
from devloop.github_client import Reply
from devloop.review import feedback as fb

BOT = "github-actions[bot]"
HEAD, BASE, MOVED = "a" * 40, "c" * 40, "b" * 40
CONFIG = (
    '[framework]\nversion = "0.1"\n[labels]\nwait_for = ["Alpha review"]\n'
    '[gate]\nchecks = [{ name = "Outside Review", app = 4242 }]\n'
)
#: Strict needs the Alpha review and Review labels statuses and the Outside Review check.
GATE = rules.rules(parse_config(CONFIG))
CHECKS = f"/commits/{HEAD}/check-runs?check_name=Outside%20Review&app_id=4242"
#: The PR size check, bound to the default branch's repository-pr-size.yml (decision 0032).
BOUND = rules.rules(
    parse_config(
        '[framework]\nversion = "0.1"\n[gate]\nchecks = [{ name = "PR size", app = 15368, '
        'workflow = "repository-pr-size.yml", title = "Repository PR size" }]\n'
    )
)
BOUND_CHECKS = f"/commits/{HEAD}/check-runs?check_name=PR%20size&filter=all"
OUTSIDER: dict[str, Any] = {
    "author_association": "CONTRIBUTOR",
    "user": {"login": "stranger", "type": "User"},
}


def _status(context: str, state: str, creator: str = BOT, n: int = 1) -> dict[str, Any]:
    """Return one commit status as the API returns it; a higher ``n`` is newer."""
    return {"context": context, "state": state, "creator": {"login": creator}, "id": n}


def _check(conclusion: str, app: int = 4242) -> dict[str, Any]:
    """Return one finished check run named Outside Review."""
    run = {"name": "Outside Review", "status": "completed", "conclusion": conclusion, "id": 1}
    return {**run, "app": {"id": app}}


def _file(name: str = "docs/a.md", status: str = "modified") -> dict[str, Any]:
    """Return one changed file, as the comparison lists it."""
    return {"filename": name, "status": status}


CORE = _file("src/app/x.py")
PASSED = [_status("Alpha review", "success"), _status("Review labels", "success")]


class Hub:
    """Canned answers of the API for pull request 7 of o/r, and the statuses posted."""

    def __init__(self, files: list[dict[str, Any]], *, fork: bool = False, **pull: object) -> None:
        """Start with a member's open pull request into the default branch."""
        base_repo = {"full_name": "o/r", "default_branch": "main"}
        self.pull: dict[str, Any] = {
            "number": 7,
            "state": "open",
            "base": {"ref": "main", "sha": BASE, "repo": base_repo},
            "head": {"sha": HEAD, "repo": {"full_name": "fork/r" if fork else "o/r"}},
            "user": {"login": "maintainer", "type": "User"},
            "author_association": "OWNER",
            "changed_files": len(files),
            "commits": 2,
            **pull,
        }
        self.files = files
        self.modes = {f["filename"]: "100644" for f in files}
        self.on_default = ["docs/a.md", "docs/README.md"]
        self.compared: object = 2
        self.answers: dict[str, object] = {}
        self.statuses: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []
        self.bound: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self.branch_heads: list[str] = []
        self.posted: list[tuple[str, str, str]] = []
        self.asked: list[str] = []
        self.fail: str | None = None
        self.pull_reads = 0
        self.closings = 0

    def get(self, path: str) -> object:
        """Answer one read."""
        self.asked.append(path)
        if self.fail and self.fail in path:
            raise fb.FeedbackError(f"cannot read {path}")
        for part, answer in self.answers.items():
            if part in path:
                return answer
        page = int(path.rsplit("page=", 1)[-1]) if "page=" in path else 1
        if path == "repos/o/r/pulls/7":
            self.pull_reads += 1
            return self.pull
        if path == f"repos/o/r/compare/{BASE}...{HEAD}?per_page=1&page=1":
            # As the live API answers: every file at once, at most 300, never paged.
            return {"files": self.files[:300], "total_commits": self.compared}
        if path == f"repos/o/r/git/trees/{BASE}?recursive=1":
            tree = [{"path": name, "mode": "100644"} for name in self.on_default]
            return {"tree": tree, "truncated": False}
        if path == f"repos/o/r/git/trees/{HEAD}?recursive=1":
            tree = [{"path": p, "mode": m, "type": "blob"} for p, m in self.modes.items()]
            return {"tree": tree, "truncated": False}
        if path == f"repos/o/r/commits/{HEAD}/statuses?per_page=100&page={page}":
            return self.statuses[(page - 1) * 100 : page * 100]
        if path == f"repos/o/r{CHECKS}&per_page=100&page={page}":
            return {"check_runs": self.checks[(page - 1) * 100 : page * 100]}
        if path == f"repos/o/r{BOUND_CHECKS}&per_page=100&page={page}":
            return {"check_runs": self.bound[(page - 1) * 100 : page * 100]}
        if path == f"repos/o/r/actions/runs?head_sha={HEAD}&per_page=100&page={page}":
            runs = self.runs[(page - 1) * 100 : page * 100]
            return {"workflow_runs": runs, "total_count": len(self.runs)}
        if path == f"repos/o/r/commits/{HEAD}/branches-where-head":
            return [{"name": name} for name in self.branch_heads]
        raise AssertionError(path)

    def post(self, sha: str, state: str, description: str) -> None:
        """Record one status."""
        self.posted.append((sha, state, description))

    def closing(self) -> Hub:
        """Count the turn to the reserve; the fake has one budget for everything."""
        self.closings += 1
        return self

    def run(self, gate: Gate = GATE) -> int:
        """Evaluate the pull request once."""
        return reader.evaluate(self, "o/r", 7, gate)

    @property
    def states(self) -> list[str]:
        """Return the states posted, in order; every one is on the head that was read."""
        assert all(sha == HEAD for sha, _, _ in self.posted)
        return [state for _, state, _ in self.posted]

    @property
    def last(self) -> tuple[str, str]:
        """Return the state and description of the newest status."""
        return self.posted[-1][1:]


def _reviewed(*files: dict[str, Any], fork: bool = False, **pull: object) -> Hub:
    """Return a pull request on whose head every review has passed."""
    hub = Hub(list(files), fork=fork, **pull)
    hub.statuses, hub.checks = list(PASSED), [_check("success")]
    return hub


def test_a_documents_pull_request_ends_green_with_no_review() -> None:
    """Pending first, then success for the light lane."""
    hub = Hub([_file()])
    assert hub.run() == 0
    assert hub.states == ["pending", "success"] and "Light lane" in hub.last[1]


def test_a_documents_pull_request_fails_when_a_blocking_status_failed() -> None:
    """A finding a reviewer did post still needs its label."""
    hub = Hub([_file()])
    hub.statuses = [_status("Review labels", "failure")]
    assert hub.run() == 0
    assert hub.last == ("failure", "Light lane: failed: Review labels")


def test_a_core_pull_request_waits_then_passes_when_the_reviews_are_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Strict: pending, naming each review, until every status and check passed."""
    hub = Hub([CORE])
    assert hub.run() == 0
    waits = "waiting for Alpha review, Review labels, Outside Review"
    assert hub.last == ("pending", f"Strict lane (files other than documents change): {waits}")
    hub.statuses, hub.checks = list(PASSED), [_check("success")]
    hub.posted.clear()
    assert hub.run() == 0
    assert hub.states == ["pending", "success"]
    # The log names every review and where it stands.
    out = capsys.readouterr().out
    assert "- Alpha review: waiting" in out and "- Outside Review: passed" in out


def test_each_status_is_read_under_its_own_name() -> None:
    """One review's status never stands in for another's."""
    hub = _reviewed(CORE)
    hub.statuses = [_status("Alpha review", "failure"), _status("Review labels", "success")]
    hub.run()
    assert hub.last[1].endswith("failed: Alpha review")
    hub.statuses = [_status("Alpha review", "success"), _status("Review labels", "failure")]
    hub.run()
    assert hub.last[1].endswith("failed: Review labels")


def test_a_status_counts_only_from_the_workflow_account_and_a_check_only_from_its_app() -> None:
    """Anyone with write access can post a status; an app can name its check anything."""
    forged = _reviewed(CORE)
    forged.statuses = [_status("Alpha review", "success", creator="someone"), PASSED[1]]
    forged.run()
    assert forged.last[0] == "pending" and forged.last[1].endswith("waiting for Alpha review")
    other_app = _reviewed(CORE)
    other_app.checks = [_check("success", app=7)]
    other_app.run()
    assert other_app.last[0] == "pending" and other_app.last[1].endswith("Outside Review")
    assert any(f"{CHECKS}&per_page=100&page=1" in path for path in other_app.asked)


@pytest.mark.parametrize("broken", ["/compare/", "/git/trees/", "/statuses", "/check-runs"])
def test_whatever_cannot_be_read_is_a_failure_never_a_pass(broken: str) -> None:
    """An error becomes a failure and a failed run, not an older success left standing."""
    hub = _reviewed(CORE)
    hub.fail = broken
    assert hub.run() == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")


@pytest.mark.parametrize("bad", [None, "text", [1, 2], [{"context": None}, 7]])
@pytest.mark.parametrize("where", ["/statuses", "/check-runs", "/compare/", "/git/trees/"])
def test_an_answer_of_the_wrong_shape_is_a_failure_not_a_crash(bad: object, where: str) -> None:
    """Whatever the API sends, the head ends as a failure, never left pending."""
    hub = _reviewed(_file())
    hub.answers[where] = bad
    assert hub.run() == 1
    assert hub.states == ["pending", "failure"]


def test_a_truncated_tree_or_a_tree_with_odd_entries_is_a_failure() -> None:
    """A tree that could not be read whole is not a tree."""
    trees: list[dict[str, Any]] = [
        {"tree": [], "truncated": True},
        {"tree": []},
        {"tree": [1], "truncated": False},
    ]
    for tree in trees:
        hub = Hub([_file()])
        hub.answers["/git/trees/"] = tree
        assert hub.run() == 1
        assert hub.last[0] == "failure"


def test_a_list_that_never_ends_is_a_failure() -> None:
    """More pages than the gate reads is "could not check", not a guess."""
    hub = Hub([_file()])
    hub.statuses = [_status("Review labels", "pending", n=i) for i in range(reader.MAX_PAGES * 100)]
    assert hub.run() == 1
    assert hub.last[0] == "failure"


def test_lists_are_read_to_their_last_page() -> None:
    """The review a head is waiting for is found however many statuses came after it."""
    files = [_file(f"docs/page-{i:03}.md") for i in range(99)] + [CORE, _file("docs/zz.md")]
    hub = _reviewed(*files)
    noise = [_status("Review labels", "pending", n=1000 + i) for i in range(150)]
    hub.statuses = [
        *noise,
        _status("Alpha review", "success", n=5),
        _status("Review labels", "success", n=2000),
    ]
    assert hub.run() == 0
    assert hub.last[0] == "success" and "reviews complete" in hub.last[1]
    assert any("statuses?per_page=100&page=2" in path for path in hub.asked)


def test_the_files_are_read_once_by_the_two_commits_never_by_the_number() -> None:
    """A list read by number belongs to whatever head the pull request has at that moment."""
    hub = Hub([CORE])
    hub.run()
    assert not [path for path in hub.asked if "/pulls/7/files" in path]
    assert len([path for path in hub.asked if f"/compare/{BASE}...{HEAD}" in path]) == 1
    # Only the reviews are read a second time: a run stays cheap.
    assert len([path for path in hub.asked if "/git/trees/" in path]) == 2


def test_a_symbolic_link_under_docs_is_not_a_document() -> None:
    """The kind of file is read from the tree, not guessed from its name."""
    hub = Hub([_file()])
    hub.modes["docs/a.md"] = "120000"
    hub.run()
    assert hub.last[0] == "pending" and "a document that is not a regular file" in hub.last[1]


def test_a_new_document_that_collides_by_case_with_one_on_the_default_branch_is_strict() -> None:
    """The default branch's own paths are read, so the case check is never skipped."""
    hub = Hub([_file("docs/readme.md", "added")])
    hub.run()
    assert hub.last[0] == "pending" and "only by case" in hub.last[1]


def test_a_list_shorter_than_the_pull_request_reports_is_not_complete() -> None:
    """The count the pull request reports is the one the list must reach."""
    short = Hub([_file()], changed_files=2)
    short.run()
    assert short.last[0] == "pending" and "not complete" in short.last[1]
    # The comparison lists at most 300 files: a longer change falls short of its count.
    long = Hub([_file(f"docs/page-{i:03}.md") for i in range(301)])
    assert long.run() == 0
    assert long.last[0] == "pending" and "not complete" in long.last[1]


@pytest.mark.parametrize(("compared", "reported"), [(3, 2), (1, 2), (None, None), (True, 1)])
def test_a_comparison_that_is_not_the_pull_requests_is_not_complete(
    compared: object, reported: object
) -> None:
    """Another base, or a count that is not a number: strict and flagged, never light."""
    hub = Hub([_file()], commits=reported)
    hub.compared = compared
    assert hub.run() == 0
    assert hub.last[0] == "pending" and "not complete" in hub.last[1]
    outsider = _reviewed(_file(), commits=reported, **OUTSIDER)
    outsider.compared = compared
    assert outsider.run() == 0
    assert outsider.last[0] == "failure" and "Not judged" in outsider.last[1]


# --- the guards: when nothing is posted ------------------------------------------------


@pytest.mark.parametrize("state", ["closed", "merged"])
def test_a_pull_request_that_is_not_open_gets_no_status(state: str) -> None:
    """Nothing is posted on a commit nobody is asking to merge."""
    hub = Hub([_file()], state=state)
    assert hub.run() == 0
    assert hub.posted == [] and hub.asked == ["repos/o/r/pulls/7"]


def test_only_a_pull_request_into_the_default_branch_is_judged() -> None:
    """The default branch is the repository's own, whatever it is called."""
    repo = {"full_name": "o/r", "default_branch": "trunk"}
    other = Hub([_file()], base={"ref": "main", "sha": BASE, "repo": repo})
    assert other.run() == 0
    assert other.posted == [] and other.asked == ["repos/o/r/pulls/7"]
    into = Hub([_file()], base={"ref": "trunk", "sha": BASE, "repo": repo})
    assert into.run() == 0
    assert into.states == ["pending", "success"]


@pytest.mark.parametrize("author", [OUTSIDER, {"author_association": "COLLABORATOR"}])
def test_a_forks_pull_request_on_a_head_a_branch_here_also_has_gets_no_status(
    author: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """A status belongs to a commit: a fork must not move the ones on a branch's head."""
    hub = Hub([_file()], fork=True, **author)
    hub.branch_heads = ["feat/a-branch-here"]
    assert hub.run() == 0
    assert hub.posted == []
    assert "::notice title=Merge gate::No status written for pull request #7" in (
        capsys.readouterr().out
    )


def test_a_fork_whose_head_no_branch_here_has_is_judged_and_a_branch_here_needs_no_read() -> None:
    """The guard is the status guard's: only a fork costs the read of the branches."""
    fork = Hub([_file()], fork=True, **OUTSIDER)
    assert fork.run() == 0
    assert fork.states == ["pending", "success"]
    here = Hub([_file()], author_association="NONE", user={"login": "helper[bot]", "type": "Bot"})
    here.branch_heads = ["feat/its-own-branch"]
    assert here.run() == 0
    assert here.states == ["pending", "success"]
    assert not [path for path in here.asked if "branches-where-head" in path]


def test_a_forks_head_whose_branches_cannot_be_read_ends_as_a_failure() -> None:
    """Could not check is a failure on the head; pending is never written before the guard."""
    for answer in (None, {"not": "a list"}):
        hub = Hub([_file()], fork=True, **OUTSIDER)
        hub.fail = None if answer else "/branches-where-head"
        hub.answers = {"/branches-where-head": answer} if answer else {}
        assert hub.run() == 1
        assert hub.states == ["failure"]


@pytest.mark.parametrize("head", [None, {"repo": {"full_name": "o/r"}}, {"sha": 7}, {"sha": ""}])
def test_a_pull_request_with_no_head_commit_is_an_error_with_no_status(head: object) -> None:
    """There is no commit to post on: the failed run is all there is."""
    hub = Hub([_file()], head=head)
    with pytest.raises(fb.FeedbackError, match="names no head commit"):
        hub.run()
    assert hub.posted == []


MISSING = object()
REPO = {"full_name": "o/r", "default_branch": "main"}


@pytest.mark.parametrize("value", [MISSING, None, 7, "", ["open"]])
@pytest.mark.parametrize("key", ["state", "base.ref", "base.repo.default_branch"])
@pytest.mark.parametrize("otherwise", [{}, {"state": "closed"}, {"base.ref": "release"}])
def test_a_first_read_without_a_key_it_judges_by_is_could_not_check(
    key: str, value: object, otherwise: dict[str, str]
) -> None:
    """Not "nothing is due": a status that never arrives must show as a failure and a failed run.

    Even when another key says the pull request is closed or goes into another branch.
    """
    hub = Hub([_file()], base={"ref": "main", "sha": BASE, "repo": dict(REPO)})
    for path, new in ({**otherwise, key: value}).items():
        record = hub.pull
        *parents, last = path.split(".")
        for part in parents:
            record = record[part]
        if new is MISSING:
            del record[last]
        else:
            record[last] = new
    assert hub.run() == 1
    assert hub.states == ["failure"] and hub.asked == ["repos/o/r/pulls/7"]


@pytest.mark.parametrize("base", [None, "main", {"ref": "main", "sha": BASE, "repo": "o/r"}])
def test_a_first_read_whose_base_is_not_a_record_is_could_not_check(base: object) -> None:
    """A base of the wrong shape names no branch at all."""
    hub = Hub([_file()], base=base)
    assert hub.run() == 1
    assert hub.states == ["failure"]


@pytest.mark.parametrize("head", [MISSING, None, {}, {"sha": None}, {"sha": 7}, {"sha": ""}])
def test_a_second_read_without_a_head_commit_is_could_not_check_not_a_moved_head(
    head: object,
) -> None:
    """Only a record that names another commit says the head moved."""

    class Second(Hub):
        """Answers the pull request without a usable head from its second read on."""

        def get(self, path: str) -> object:
            """Return the record with its head replaced, or removed, after the first read."""
            answer = super().get(path)
            if not path.endswith("/pulls/7") or self.pull_reads < 2:
                return answer
            rest = {key: value for key, value in self.pull.items() if key != "head"}
            return rest if head is MISSING else {**rest, "head": head}

    hub = Second([_file()])
    assert hub.run() == 1
    assert hub.states == ["pending", "failure"]


def test_pending_is_written_once_and_only_after_the_guards() -> None:
    """The reads before the first status are the pull request and, for a fork, the branches."""

    class Noting(Hub):
        """Notes what had been read when each status was posted."""

        def post(self, sha: str, state: str, description: str) -> None:
            """Record the status with the reads made so far in place of its description."""
            super().post(sha, state, " ".join(self.asked))

    hub = Noting([CORE], fork=True, **OUTSIDER)
    assert hub.run() == 0
    assert hub.states == ["pending", "pending"]  # the marker, then the verdict "waiting for"
    assert hub.last[1].count("/statuses") == 1
    read_first = f"repos/o/r/pulls/7 repos/o/r/commits/{HEAD}/branches-where-head"
    assert hub.posted[0][2] == read_first


# --- who the author is, and a head that moves ------------------------------------------


def test_an_outside_authors_change_to_a_control_file_fails_through_the_whole_gate() -> None:
    """Who the author is reaches the verdict: a stranger is never judged as a member."""
    hub = _reviewed(_file("devloop.toml"), **OUTSIDER)
    assert hub.run() == 0
    assert hub.last[0] == "failure" and "Not judged (control files change)" in hub.last[1]
    assert _reviewed(_file("devloop.toml")).run() == 0


def test_an_outside_authors_core_pull_request_waits_for_a_check_that_really_ran() -> None:
    """Skipped by the app is not reviewed by the app."""
    hub = _reviewed(CORE, **OUTSIDER)
    hub.checks = [_check("skipped")]
    hub.run()
    assert hub.last[0] == "pending"
    member = _reviewed(CORE)
    member.checks = [_check("skipped")]
    member.run()
    assert member.last[0] == "success"


def test_a_head_that_moved_while_the_gate_was_reading_gets_no_verdict() -> None:
    """The new head's own run judges it."""

    class Moving(Hub):
        """A pull request whose head is another commit from its second read on."""

        def get(self, path: str) -> object:
            """Answer a different head once the pull request has been read."""
            answer = super().get(path)
            moved = path.endswith("/pulls/7") and self.pull_reads > 1
            return {**self.pull, "head": {"sha": MOVED}} if moved else answer

    hub = Moving([_file()])
    assert hub.run() == 0
    assert hub.states == ["pending"]


def test_a_verdict_that_changed_while_it_was_posted_is_posted_again() -> None:
    """A slow run does not leave its older answer over a newer one."""

    class Arrives(Hub):
        """The reviews arrive just after the first verdict was posted."""

        def post(self, sha: str, state: str, description: str) -> None:
            """Record the status; once the first verdict is out, the reviews land."""
            super().post(sha, state, description)
            if state == "pending" and "waiting" in description:
                self.statuses, self.checks = list(PASSED), [_check("success")]

    hub = Arrives([CORE])
    assert hub.run() == 0
    assert hub.states == ["pending", "pending", "success"]


def test_an_unexpected_error_ends_as_a_failure_and_prints_its_kind_not_its_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only devloop's own errors are quoted: another error's text may hold what was read."""
    hub = Hub([_file()])
    hub.pull["changed_files"] = "s3cret"
    assert hub.run() == 1
    assert hub.states == ["pending", "failure"]
    assert capsys.readouterr().err.strip() == "devloop gate: could not check: ValueError"
    odd = Hub([CORE])
    odd.answers["/check-runs"] = []
    assert odd.run() == 1
    assert "FeedbackError: an answer from the API is not a record" in capsys.readouterr().err

    class Broken(Hub):
        """Answers the second read of the pull request with something that is not a record."""

        def get(self, path: str) -> object:
            """Return a list where a record is expected, from the second read on."""
            answer = super().get(path)
            return ["not", "a", "record"] if self.pull_reads > 1 and "/pulls/" in path else answer

    again = Broken([_file()])
    assert again.run() == 1
    assert again.states == ["pending", "failure"]


BAD: dict[str, tuple[object, ...]] = {
    "filename": (MISSING, None, 7, "", ["docs/a.md"]),
    "status": (MISSING, None, 1),
    "previous_filename": (7, ["docs/b.md"], {"a": 1}),
}


@pytest.mark.parametrize(("key", "value"), [(k, v) for k, bad in BAD.items() for v in bad])
def test_a_changed_file_whose_name_or_kind_is_not_text_is_could_not_check(
    key: str, value: object, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record is refused where it is read: the rules only ever see text."""
    entry = {"filename": "docs/a.md", "status": "renamed", "previous_filename": "docs/b.md"}
    hub = Hub([entry])
    hub.files = [{k: v for k, v in {**entry, key: value}.items() if v is not MISSING}]
    assert hub.run() == 1
    assert hub.states == ["pending", "failure"]
    assert "a changed file's name or kind of change is not text" in capsys.readouterr().err


# --- the API client and the command ----------------------------------------------------


def test_the_client_posts_the_gates_own_status_and_refuses_an_error_answer() -> None:
    """One context, a short description, the run's link; a refusal is an error after retries."""
    sent: list[tuple[str, str, str, object]] = []
    answers = [Reply(200, {"ok": True}), Reply(201, {})]

    def send(method: str, url: str, token: str, body: object = None) -> Reply:
        """Record one request and answer the next canned reply."""
        sent.append((method, url, token, body))
        return answers.pop(0)

    waits: list[float] = []
    api = reader.Api(
        "t0ken", "o/r", "May merge", "https://run/1", send=send, budget=quiet(waits.append)
    )
    assert api.get("repos/o/r/pulls/7") == {"ok": True}
    api.post(HEAD, "success", "x" * 200)
    assert sent[0] == ("GET", "https://api.github.com/repos/o/r/pulls/7", "t0ken", None)
    assert sent[1][:3] == ("POST", f"https://api.github.com/repos/o/r/statuses/{HEAD}", "t0ken")
    assert sent[1][3] == {
        "state": "success",
        "context": "May merge",
        "description": "x" * 140,
        "target_url": "https://run/1",
    }
    answers += [Reply(201, {})]
    reader.Api("t0ken", "o/r", "May merge", send=send, budget=quiet(waits.append)).post(
        HEAD, "pending", "x"
    )
    assert sent[2][3] == {"state": "pending", "context": "May merge", "description": "x"}
    # A server error is retried twice, then it is an error; a refusal is one at once.
    answers += [Reply(503, None)] * 3 + [Reply(403, None)]
    for _ in range(2):
        with pytest.raises(fb.FeedbackError) as caught:
            api.get("repos/o/r/pulls/7?secret=1")
        assert "t0ken" not in str(caught.value) and "secret=1" not in str(caught.value)
    assert waits == [15.0, 30.0] and answers == []


def _project(tmp_path: Path, text: str = CONFIG) -> list[str]:
    """Write a devloop.toml and return the command line that runs the gate there."""
    (tmp_path / "devloop.toml").write_text(text, encoding="utf-8")
    return ["gate", "--root", str(tmp_path), "--repo", "o/r", "--pr", "7", "--run-url", "u"]


def test_the_command_judges_with_the_rules_of_the_folder_it_runs_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The token, the repository, the number and the default branch's [gate] reach the gate."""
    seen: list[object] = []

    def evaluate(*args: object, outputs: str) -> int:
        """Record what the gate was called with."""
        seen.extend([*args, outputs])
        return 0

    monkeypatch.setattr(reader, "evaluate", evaluate)
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    text = CONFIG + 'context = "May merge"\ncontrol = ["tools/**"]\n'
    assert cli(_project(tmp_path, text)) == 0
    expected = rules.rules(parse_config(text))
    api, out = reader.Api("t0ken", "o/r", "May merge", "u"), str(tmp_path / "out")
    assert seen == [api, "o/r", 7, expected, out]
    assert "tools/**" in expected.control
    # The workflow reads the status's name to report a run that broke.
    assert (tmp_path / "out").read_text() == "context=May merge\n"


def test_a_pull_request_that_cannot_be_read_is_a_failed_run_with_no_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first read failing leaves exit code 1 and the reason, never a pass."""
    hub = Hub([_file()])
    hub.fail = "/pulls/7"
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    monkeypatch.setattr(reader, "Api", lambda *args: hub)
    assert cli(_project(tmp_path)) == 1
    assert hub.posted == []
    err = capsys.readouterr()
    assert "devloop gate: could not check: cannot read repos/o/r/pulls/7" in err.err
    assert "t0ken" not in err.out + err.err


def test_the_command_cannot_start_without_a_token_a_repository_or_valid_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit code 2, and nothing is read from GitHub."""
    monkeypatch.setattr(reader, "evaluate", lambda *args: pytest.fail("the gate ran"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    args = _project(tmp_path)
    assert cli(args) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    assert cli([*args[:4], "not a repository", *args[5:]]) == 2
    assert cli([*args[:6], "0"]) == 2
    assert cli(_project(tmp_path, CONFIG + "bogus = 1\n")) == 2
    assert "unknown key gate.bogus" in capsys.readouterr().err
    (tmp_path / "devloop.toml").unlink()
    assert cli(args) == 2


@pytest.mark.parametrize("context", ["Merge\\ngate", "x" * 101])
def test_the_status_name_is_one_short_line(context: str) -> None:
    """It is written to the workflow's outputs and into a log command."""
    with pytest.raises(ConfigError, match=r"gate\.context must be one line"):
        parse_config(f'[framework]\nversion = "0.1"\n[gate]\ncontext = "{context}"\n')


def test_the_head_judged_is_written_to_the_outputs_before_a_later_read_can_fail(
    tmp_path: Path,
) -> None:
    """The workflow reports a run that broke on the head this run judged, not an older one."""
    out = tmp_path / "out"
    for broken in ("/branches-where-head", "/compare/", "/statuses"):
        out.write_text("", encoding="utf-8")
        hub = Hub([CORE], fork=True, **OUTSIDER)
        hub.fail = broken
        assert reader.evaluate(hub, "o/r", 7, GATE, outputs=str(out)) == 1
        assert out.read_text(encoding="utf-8") == f"sha={HEAD}\n"
    # A head that is not a commit id is never written: it would be read as more outputs.
    odd = Hub([_file()], head={"sha": HEAD + "\nposted=true", "repo": {"full_name": "o/r"}})
    out.write_text("", encoding="utf-8")
    with pytest.raises(fb.FeedbackError, match="names no head commit"):
        reader.evaluate(odd, "o/r", 7, GATE, outputs=str(out))
    assert out.read_text(encoding="utf-8") == "" and odd.posted == []


def test_a_workflow_that_expects_another_status_name_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The workflow reports a broken run under its own name, so the two must agree."""
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    args = _project(tmp_path)
    monkeypatch.setattr(reader, "evaluate", lambda *args, **more: pytest.fail("the gate ran"))
    assert cli([*args, "--context", "Second gate"]) == 2
    assert capsys.readouterr().err == (
        "devloop gate: the workflow's context is 'Second gate' but gate.context in "
        "devloop.toml is 'Merge gate'; make them the same\n"
    )
    assert not out.exists() or out.read_text(encoding="utf-8") == ""
    # An empty name is a name: a caller that forwards an unset input must not skip the check.
    assert cli([*args, "--context", ""]) == 2
    assert "the workflow's context is ''" in capsys.readouterr().err
    # A name that starts with a dash is read as the name, as the workflow passes it.
    dashed = _project(tmp_path, CONFIG + 'context = "--second"\n')
    assert cli([*dashed, "--context=--other"]) == 2
    assert "is '--other' but gate.context in devloop.toml is '--second'" in capsys.readouterr().err
    _project(tmp_path)
    # The same name, and no name at all (a caller of an older workflow), both start.
    ran: list[str] = []

    def evaluate(*args: object, **more: object) -> int:
        """Record that the gate ran."""
        ran.append("ran")
        return 0

    monkeypatch.setattr(reader, "evaluate", evaluate)
    assert cli([*args, "--context", "Merge gate"]) == 0
    assert cli(args) == 0
    assert ran == ["ran", "ran"]


def test_settings_or_outputs_that_cannot_be_read_or_written_are_start_up_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """One line and exit code 2, as for an invalid devloop.toml: never a traceback."""
    monkeypatch.setattr(reader, "evaluate", lambda *args, **more: pytest.fail("the gate ran"))
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    args = _project(tmp_path)
    # GITHUB_OUTPUT in a folder that does not exist.
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "none" / "out"))
    assert cli(args) == 2
    assert capsys.readouterr().err == "devloop gate: GITHUB_OUTPUT could not be written\n"
    monkeypatch.delenv("GITHUB_OUTPUT")
    # A devloop.toml that is not UTF-8, then one that is a folder.
    (tmp_path / "devloop.toml").write_bytes(b'[framework]\nversion = "\xff\xfe"\n')
    assert cli(args) == 2
    assert capsys.readouterr().err == "devloop gate: devloop.toml could not be read\n"
    (tmp_path / "devloop.toml").unlink()
    (tmp_path / "devloop.toml").mkdir()
    assert cli(args) == 2
    assert capsys.readouterr().err == "devloop gate: devloop.toml could not be read\n"


# The request budget (docs/cost.md, "GitHub API reads per run"). The workflow token has an
# hourly limit and every reply starts a run, so a change that adds a read must show here.

COST = (Path(__file__).resolve().parents[2] / "docs" / "cost.md").read_text(encoding="utf-8")
LANE_READS = [
    "repos/o/r/pulls/7",
    f"repos/o/r/compare/{BASE}...{HEAD}?per_page=1&page=1",
    f"repos/o/r/git/trees/{HEAD}?recursive=1",
    f"repos/o/r/git/trees/{BASE}?recursive=1",
]
STATUSES = f"repos/o/r/commits/{HEAD}/statuses?per_page=100&page=1"
CHECK_RUNS = f"repos/o/r{CHECKS}&per_page=100&page=1"
BUDGET = "the budget is {} (docs/cost.md, 'GitHub API reads per run'); update both if it is needed"


def test_a_light_lane_evaluation_makes_ten_reads() -> None:
    """The light lane reads what the strict lane reads: a check it cannot read is a failure.

    Its verdict does not use the check runs, but the read stays: an unreadable review is
    "could not check" in either lane (test_whatever_cannot_be_read_is_a_failure_never_a_pass).
    """
    hub = Hub([_file()])
    assert hub.run() == 0 and hub.last[0] == "success"
    # Twice: the reviews and the head are read again after the verdict is posted.
    expected = [*LANE_READS, *[STATUSES, CHECK_RUNS, "repos/o/r/pulls/7"] * 2]
    assert hub.asked == expected, f"{len(hub.asked)} reads; " + BUDGET.format(len(expected))
    assert len(hub.posted) == 2
    assert "| `devloop gate`, light lane, one check | 10 | 0 | 2 | 12 |" in COST


def test_a_strict_lane_evaluation_with_two_statuses_and_one_check_makes_ten_reads() -> None:
    """One listing answers every status; each check name is one more read per pass."""
    hub = _reviewed(CORE)
    assert hub.run() == 0 and hub.last[0] == "success"
    expected = [*LANE_READS, *[STATUSES, CHECK_RUNS, "repos/o/r/pulls/7"] * 2]
    assert hub.asked == expected, f"{len(hub.asked)} reads; " + BUDGET.format(len(expected))
    assert len(GATE.statuses) == 2 and len(GATE.checks) == 1 and len(hub.posted) == 2
    assert "| `devloop gate`, strict lane, two statuses and one check | 10 | 0 | 2 | 12 |" in COST


# --- the full-run requirement (gate.full_workflow) ------------------------------------
#
# In the strict lane with gate.full_workflow set, the gate passes only when a run of that
# workflow, started by workflow_dispatch from the default branch at a commit the branch
# contains, with the default branch's copy of the workflow file, names this pull request,
# its head and the tree of its current test merge, and its bind and test jobs passed. A
# Full checks status proves nothing. A push or a move of the default branch changes the
# head or the tree, so an earlier run stops counting. A run whose test ended without
# passing is never started again by the gate, and no more than MAX_FULL_STARTS runs are
# started for one head and tree.

MERGE, TREE, OTHER = "d" * 40, "e" * 40, "f" * 40
PATH = ".github/workflows/pr-full-checks.yml"
TITLE = full_run.title(7, HEAD, TREE)
FULL_CONFIG = (
    '[framework]\nversion = "0.1"\n[labels]\nwait_for = ["Alpha review"]\n'
    '[gate]\nchecks = [{ name = "Outside Review", app = 4242 }]\n'
    'full_workflow = "pr-full-checks.yml"\n'
)
FULL_GATE = rules.rules(parse_config(FULL_CONFIG))
BLOB, OLD_BLOB = "4" * 40, "5" * 40
#: The jobs' total_count is as many jobs as the run has; or the answer has none.
LISTED, ABSENT = object(), object()


class FullHub(Hub):
    """The reader's fake GitHub, with a test merge and the full-checks workflow's runs."""

    def __init__(self, files: list[dict[str, Any]], **pull: object) -> None:
        """Start with a reviewed pull request whose test merge is MERGE with tree TREE."""
        super().__init__(files)
        self.pull.update({"mergeable": True, "merge_commit_sha": MERGE, **pull})
        self.pull["created_at"] = "2026-12-01T00:00:00Z"
        self.statuses, self.checks = list(PASSED), [_check("success")]
        self.runs: list[dict[str, object]] = []
        self.jobs: list[dict[str, Any]] = [
            {
                "name": "full / Bind the run to the pull request",
                "status": "completed",
                "conclusion": "success",
            },
            {"name": "full / Every check", "status": "completed", "conclusion": "success"},
            {"name": "full / Wake the merge gate", "status": "completed", "conclusion": "failure"},
        ]
        self.short: set[int] = set()  # pages of jobs answered empty
        self.total: object = LISTED  # the jobs' total_count
        self.on_main: dict[str, object] = {}  # a commit's comparison status with main
        self.comparison: object = LISTED  # or the whole answer to every comparison
        self.blobs: dict[str, str] = {}
        self.parents = ["c" * 40, HEAD]
        self.made: object = "2026-12-02T00:00:00Z"
        self.later: list[dict[str, Any]] = []
        self.slept: list[float] = []

    def get(self, path: str) -> object:
        """Answer the full-run reads, then the reader's usual ones."""
        if self.fail and self.fail in path:
            raise fb.FeedbackError(f"cannot read {path}")
        if path == "repos/o/r/pulls/7" and self.later and self.pull_reads:
            self.pull_reads += 1
            self.pull = {**self.pull, **self.later.pop(0)}
            return self.pull
        if path == f"repos/o/r/git/commits/{MERGE}":
            self.asked.append(path)
            parents = [{"sha": p} for p in self.parents]
            committer = {} if self.made is ABSENT else {"date": self.made}
            return {"tree": {"sha": TREE}, "parents": parents, "committer": committer}
        if path.startswith("repos/o/r/actions/workflows/pr-full-checks.yml/runs?"):
            self.asked.append(path)
            page = int(path.rsplit("page=", 1)[1])
            return {"workflow_runs": self.runs[(page - 1) * 100 : page * 100]}
        if path.startswith("repos/o/r/compare/main..."):
            self.asked.append(path)
            sha, _, query = path.rsplit("...", 1)[1].partition("?")
            assert query == "per_page=1&page=1", path
            if self.comparison is not LISTED:
                return self.comparison
            return {"status": self.on_main.get(sha, "behind")}
        if path.startswith("repos/o/r/contents/.github/workflows/pr-full-checks.yml?ref="):
            self.asked.append(path)
            return {"sha": self.blobs.get(path.rsplit("=", 1)[1], BLOB)}
        if "/jobs?" in path:
            self.asked.append(path)
            assert path.count("per_page=100") == 1, path
            page = int(path.rsplit("page=", 1)[1]) if "&page=" in path else 1
            listed = [] if page in self.short else self.jobs[(page - 1) * 100 : page * 100]
            total = len(self.jobs) if self.total is LISTED else self.total
            return {"jobs": listed} if total is ABSENT else {"total_count": total, "jobs": listed}
        return super().get(path)

    def run_full(self, outputs: Path | None = None) -> int:
        """Evaluate with the full-run requirement on."""
        out = str(outputs or "")
        return reader.evaluate(self, "o/r", 7, FULL_GATE, outputs=out, sleep=self.slept.append)


def _api_run(**changed: object) -> dict[str, object]:
    """Return one run of the full-checks workflow as the API lists it."""
    run: dict[str, object] = {
        "id": 99,
        "display_title": TITLE,
        "path": PATH,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": "9" * 40,
        "created_at": "2026-12-03T00:00:00Z",
        "status": "completed",
        "conclusion": "failure",  # the wake job failed: the run's own ending is not read
    }
    return run | changed


def test_with_no_run_the_gate_waits_and_asks_for_one(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    assert hub.run_full(out) == 0
    assert hub.last == (
        "pending",
        "Strict lane (files other than documents change): waiting for Full checks",
    )
    written = out.read_text(encoding="utf-8")
    assert (
        "full_start=true\nfull_workflow=pr-full-checks.yml\n"
        f"full_pr=7\nfull_head={HEAD}\nfull_merge={MERGE}\nfull_tree={TREE}\n" in written
    )
    listing = next(path for path in hub.asked if "/runs?" in path)
    assert "created=%3E%3D2026-12-01T00%3A00%3A00Z" in listing


def test_a_verified_run_passes_even_when_a_later_job_failed(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    assert hub.run_full(out) == 0
    assert hub.last[0] == "success" and "full_start" not in out.read_text(encoding="utf-8")


def test_the_full_checks_line_is_printed_once(capsys: pytest.CaptureFixture[str]) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.run_full()
    assert capsys.readouterr().out.count("- Full checks:") == 1


def test_a_forged_full_checks_status_proves_nothing() -> None:
    hub = FullHub([CORE])
    hub.statuses = [*PASSED, _status("Full checks", "success")]
    for forged in (_api_run(path=".github/workflows/mine.yml"), _api_run(event="push")):
        hub.runs = [forged]
        hub.run_full()
        assert hub.last[0] == "pending"
    hub.runs = [_api_run()]
    hub.on_main = {"9" * 40: "diverged"}  # a run from a commit main does not contain
    hub.run_full()
    assert hub.last[0] == "pending"


def test_a_run_of_an_older_copy_of_the_workflow_does_not_count() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.blobs = {"9" * 40: OLD_BLOB}
    hub.run_full()
    assert hub.last[0] == "pending"
    assert any("contents/.github/workflows/pr-full-checks.yml?ref=main" in p for p in hub.asked)


def test_a_workflow_file_that_cannot_be_read_is_could_not_check() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.fail = "contents/"
    assert hub.run_full() == 1 and hub.last[0] == "failure"


def test_a_failed_test_job_fails_the_gate_and_only_a_failed_bind_is_stale() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.jobs[1] = {**hub.jobs[1], "conclusion": "failure"}
    hub.run_full()
    assert hub.last[0] == "failure" and "Full checks" in hub.last[1]
    hub.jobs[0] = {**hub.jobs[0], "conclusion": "failure"}
    hub.jobs[1] = {**hub.jobs[1], "conclusion": "skipped"}
    hub.run_full()
    assert hub.last[0] == "pending"


def test_starts_are_bounded_by_every_run_named_for_the_head_verified_or_not(
    tmp_path: Path,
) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run(id=1, path="x.yml"), _api_run(id=2, path="x.yml")]
    hub.run_full(out)
    assert hub.last[0] == "failure" and "full_start" not in out.read_text(encoding="utf-8")


def test_runs_that_name_nothing_stop_the_gate_only_when_none_names_anything(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run(id=1, display_title="PR full checks"), _api_run(id=2, display_title="x")]
    assert hub.run_full() == 1 and hub.last[0] == "failure"
    assert "names what it tested" in capsys.readouterr().err


def test_another_pull_request_s_run_or_a_mistyped_dispatch_is_no_business_of_this_one(
    tmp_path: Path,
) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [
        _api_run(id=3, display_title=full_run.title(8, OTHER, TREE)),
        _api_run(id=2, display_title="Full checks: PR 7 at mistyped"),
        _api_run(id=1, display_title="manual run"),
    ]
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start=true" in out.read_text(encoding="utf-8")


def test_a_run_with_no_jobs_yet_waits_and_a_finished_one_without_them_is_not_a_pass(
    tmp_path: Path,
) -> None:
    """A run held by its concurrency group lists no jobs; so does one cancelled pending."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run(status="queued", conclusion=None)]
    hub.jobs = []
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start" not in out.read_text(encoding="utf-8")
    hub.runs = [_api_run(conclusion="cancelled")]
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start=true" in out.read_text(encoding="utf-8")
    hub.runs = [_api_run(id=1, conclusion="cancelled"), _api_run(id=2, conclusion="failure")]
    hub.run_full()
    assert hub.last[0] == "failure"  # two starts that never ran: the bound is reached


def test_the_jobs_are_found_by_their_exact_names_and_one_running_waits() -> None:
    extra = FullHub([CORE])
    extra.runs = [_api_run()]
    extra.jobs.append({"name": "full / Every check summary", "status": "completed"})
    extra.run_full()
    assert extra.last[0] == "success"  # a job that only starts with the name is not it
    twice = FullHub([CORE])
    twice.runs = [_api_run()]
    twice.jobs.append(dict(twice.jobs[1]))
    assert twice.run_full() == 1  # two test jobs cannot be told apart
    rerun = FullHub([CORE])
    rerun.runs = [_api_run(status="in_progress")]
    rerun.jobs[1] = {**rerun.jobs[1], "status": "in_progress"}  # its earlier ending stands
    rerun.run_full()
    assert rerun.last[0] == "pending"


def test_runs_are_read_past_the_first_page_and_too_many_is_could_not_check() -> None:
    hub = FullHub([CORE])
    other = full_run.title(8, HEAD, TREE)
    hub.runs = [_api_run(id=n, display_title=other) for n in range(150)] + [_api_run(id=500)]
    hub.jobs[1] = {**hub.jobs[1], "conclusion": "failure"}
    hub.run_full()
    assert hub.last[0] == "failure"  # the failed run on page 2 was found
    hub.runs = [_api_run(id=n, display_title=other) for n in range(1000)]  # all GitHub lists
    assert hub.run_full() == 1  # a full tenth page: GitHub lists no more


@pytest.mark.parametrize(
    ("pull", "state"),
    [
        ({"mergeable": None}, "pending"),
        ({"mergeable": False}, "failure"),
        ({"merge_commit_sha": None}, "pending"),
    ],
)
def test_no_test_merge_means_no_run(pull: dict[str, Any], state: str, tmp_path: Path) -> None:
    hub, out = FullHub([CORE], **pull), tmp_path / "out"
    hub.run_full(out)
    assert hub.last[0] == state and "full_start" not in out.read_text(encoding="utf-8")
    assert not any("actions/workflows" in path for path in hub.asked)


def test_a_test_merge_github_has_not_computed_yet_is_read_again(tmp_path: Path) -> None:
    hub, out = FullHub([CORE], mergeable=None), tmp_path / "out"
    hub.later = [{"mergeable": None}, {"mergeable": True}, {}, {}, {}]
    hub.run_full(out)
    assert hub.slept[:2] == list(reader.MERGEABLE_WAITS[:2])
    assert "full_start=true" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("parents", [["c" * 40, OTHER], [HEAD]], ids=["head", "one"])
def test_a_test_merge_of_another_head_or_base_is_waited_out(
    parents: list[str], tmp_path: Path
) -> None:
    """GitHub's merge_commit_sha can lag a push or a move of the base."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.parents = parents
    hub.run_full(out)
    assert hub.last[0] == "pending" and "full_start" not in out.read_text(encoding="utf-8")


def test_a_fork_s_head_fails_with_how_to_go_on() -> None:
    hub = FullHub([CORE], head={"sha": HEAD, "repo": {"full_name": "fork/r"}})
    hub.run_full()
    assert hub.last[0] == "failure"


def test_nothing_is_read_or_started_before_the_reviews_pass_or_in_the_light_lane(
    tmp_path: Path,
) -> None:
    waiting, out = FullHub([CORE]), tmp_path / "out"
    waiting.statuses = []
    waiting.run_full(out)
    assert waiting.last[0] == "pending" and "Full checks" not in waiting.last[1]
    light = FullHub([_file()])
    light.run_full()
    assert light.last[0] == "success"
    for hub in (waiting, light):
        assert not any("actions/" in path for path in hub.asked)
    assert "full_start" not in out.read_text(encoding="utf-8")


def test_without_full_workflow_the_gate_is_as_before() -> None:
    hub = FullHub([CORE])
    assert hub.run() == 0 and hub.last[0] == "success"
    assert not any("actions/" in path for path in hub.asked)


def test_the_second_pass_judges_from_the_pull_request_read_again(tmp_path: Path) -> None:
    """A test merge still unknown after the waits is judged again from the fresh read."""
    hub, out = FullHub([CORE], mergeable=None), tmp_path / "out"
    waits = len(reader.MERGEABLE_WAITS)
    hub.later = [{"mergeable": None}] * waits + [{"mergeable": True}] + [{"mergeable": None}] * 9
    hub.run_full(out)
    assert "full_start=true" in out.read_text(encoding="utf-8")


def test_the_test_merge_is_read_again_within_the_first_pass(tmp_path: Path) -> None:
    """The first pass already judges the test merge GitHub has just computed."""
    hub, out = FullHub([CORE], mergeable=None), tmp_path / "out"
    hub.later = [{"mergeable": True}] * 10
    hub.run_full(out)
    assert hub.slept == [reader.MERGEABLE_WAITS[0]]  # one wait, then judged from that read
    assert "full_start=true" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "shown",
    [
        full_run.title(7, HEAD, OTHER),  # a parseable name with the wrong tree
        full_run.title(7, HEAD, MERGE),  # the merge commit in place of the tree
        full_run.title(7, HEAD, TREE) + " (nightly)",  # an unrelated suffix
    ],
    ids=["wrong-tree", "merge-for-tree", "suffix"],
)
def test_runs_for_this_head_that_never_count_stop_the_gate_after_the_bound(
    shown: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """However the run-name is wrong, starting runs that never count is bounded."""
    one, out = FullHub([CORE]), tmp_path / "out"
    one.runs = [_api_run(id=1, display_title=shown)]
    assert one.run_full(out) == 0 and "full_start=true" in out.read_text(encoding="utf-8")
    two = FullHub([CORE])
    two.runs = [_api_run(id=2, display_title=shown), _api_run(id=1, display_title=shown)]
    assert two.run_full() == 1 and two.last[0] == "failure"
    assert full_run.RUN_NAME in capsys.readouterr().err


def test_runs_for_this_head_before_its_test_merge_was_made_do_not_count(
    tmp_path: Path,
) -> None:
    """A move of the default branch makes a new test merge: earlier runs are its past."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.made = "2026-12-03T12:00:00Z"
    old = full_run.title(7, HEAD, OTHER)
    hub.runs = [
        _api_run(id=n, display_title=old, created_at="2026-12-02T10:00:00Z") for n in (1, 2)
    ]
    assert hub.run_full(out) == 0 and "full_start=true" in out.read_text(encoding="utf-8")


def test_one_run_whose_name_does_not_parse_does_not_stop_the_gate(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run(id=1, display_title="PR full checks")]
    assert hub.run_full(out) == 0 and "full_start=true" in out.read_text(encoding="utf-8")


def test_only_finished_runs_count_toward_the_bound(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    shown = full_run.title(7, HEAD, OTHER)
    hub.runs = [
        _api_run(id=2, display_title=shown, status="queued", conclusion=None),
        _api_run(id=1, display_title=shown),
    ]
    assert hub.run_full(out) == 0 and "full_start=true" in out.read_text(encoding="utf-8")


def test_a_base_that_moved_since_the_last_push_still_passes_a_verified_run() -> None:
    """GitHub keeps base.sha at the base of the last push; the test merge has the new tip."""
    hub = FullHub([CORE])
    hub.parents = ["5" * 40, HEAD]  # the default branch's tip now, not the pull's base.sha
    hub.runs = [_api_run()]
    hub.run_full()
    assert hub.last[0] == "success"


def test_runs_named_for_this_exact_tree_count_even_from_before_the_test_merge() -> None:
    hub = FullHub([CORE])
    hub.made = "2026-12-03T12:00:00Z"
    hub.jobs[0] = {**hub.jobs[0], "conclusion": "failure"}  # both stale: their bind failed
    hub.jobs[1] = {**hub.jobs[1], "conclusion": "skipped"}
    hub.runs = [_api_run(id=n, created_at="2026-12-02T10:00:00Z") for n in (1, 2)]
    hub.run_full()
    assert hub.last[0] == "failure"  # two starts already: the bound, not a third


def test_runs_for_another_head_of_this_pull_request_do_not_count(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    other = full_run.title(7, OTHER, TREE)
    hub.runs = [_api_run(id=n, display_title=other) for n in (1, 2)]
    assert hub.run_full(out) == 0 and "full_start=true" in out.read_text(encoding="utf-8")


def test_named_runs_that_are_never_verified_stop_the_gate_with_the_run_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run(id=n, path=".github/workflows/old.yml") for n in (1, 2)]
    assert hub.run_full() == 1
    assert full_run.RUN_NAME in capsys.readouterr().err


# --- every page of a run's jobs, and runs of another workflow path ---------------------


def _filled(hub: FullHub, before: int, after: int = 0) -> None:
    """Put ``before`` other jobs ahead of the bind, test and wake jobs, and ``after`` behind."""
    filler = {"name": "full / shard", "status": "completed", "conclusion": "success"}
    hub.jobs = [*[filler] * before, *hub.jobs, *[filler] * after]


def _job_pages(hub: FullHub) -> list[int]:
    """Return the pages of a run's jobs that the gate read, in order."""
    return [int(p.rsplit("page=", 1)[1]) for p in hub.asked if "/jobs?" in p]


@pytest.mark.parametrize(
    ("before", "after", "pages"),
    [(0, 0, [1]), (96, 0, [1]), (97, 0, [1, 2]), (99, 0, [1, 2]), (99, 99, [1, 2, 3])],
    ids=["three", "99-jobs", "100-jobs", "test-on-page-2", "201-jobs"],
)
def test_every_page_of_a_run_s_jobs_is_read_before_a_job_is_missing(
    before: int, after: int, pages: list[int], tmp_path: Path
) -> None:
    """A run with more than 100 jobs is judged by its real bind and test jobs."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    _filled(hub, before, after)
    assert hub.run_full(out) == 0
    assert hub.last[0] == "success" and "full_start" not in out.read_text(encoding="utf-8")
    assert _job_pages(hub)[: len(pages)] == pages and max(_job_pages(hub)) == pages[-1]
    assert all("filter=latest" in p for p in hub.asked if "/jobs?" in p)


def test_a_test_job_still_running_on_a_later_page_waits(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run(status="in_progress", conclusion=None)]
    _filled(hub, 99)
    hub.jobs[100] = {**hub.jobs[100], "status": "in_progress", "conclusion": None}
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start" not in out.read_text(encoding="utf-8")


def test_two_bind_jobs_on_two_pages_are_could_not_check() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    _filled(hub, 99)
    hub.jobs.insert(0, dict(hub.jobs[99]))  # a second bind on page 1; the first is on page 2
    assert hub.jobs[0]["name"] == f"full / {reader.BIND_JOB}"
    assert hub.run_full() == 1 and hub.last[0] == "failure"


def test_a_page_of_jobs_that_cannot_be_read_is_could_not_check_never_missing(
    tmp_path: Path,
) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    _filled(hub, 99)
    hub.fail = "jobs?filter=latest&per_page=100&page=2"
    assert hub.run_full(out) == 1 and hub.last[0] == "failure"
    assert "full_start" not in out.read_text(encoding="utf-8")


def test_more_pages_of_jobs_than_the_gate_reads_is_could_not_check() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    _filled(hub, 0, reader.MAX_PAGES * 100)
    assert hub.run_full() == 1 and hub.last[0] == "failure"


OLD_PATH, OLD_SHA = ".github/workflows/full-checks-before-rename.yml", "8" * 40


def test_a_run_of_an_old_workflow_path_gets_no_read_and_still_counts(tmp_path: Path) -> None:
    """A renamed workflow's old run can never be verified: reading it can only fail."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run(id=5, path=OLD_PATH, head_sha=OLD_SHA)]
    hub.fail = f"ref={OLD_SHA}"  # the configured file does not exist at its commit
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start=true" in out.read_text(encoding="utf-8")
    assert not [p for p in hub.asked if OLD_SHA in p or "/runs/5/" in p or "contents/" in p]


def test_an_old_path_run_beside_a_verified_run_leaves_the_pass_standing() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run(id=5, path=OLD_PATH, head_sha=OLD_SHA), _api_run()]
    hub.fail = f"ref={OLD_SHA}"
    assert hub.run_full() == 0 and hub.last[0] == "success"
    assert {p for p in hub.asked if "/jobs?" in p or "contents/" in p} == {
        "repos/o/r/actions/runs/99/jobs?filter=latest&per_page=100&page=1",
        f"repos/o/r/contents/{PATH}?ref=main",
        f"repos/o/r/contents/{PATH}?ref={'9' * 40}",
    }


@pytest.mark.parametrize(
    "other",
    [OLD_PATH, PATH + "@refs/heads/main", PATH.upper(), "x/" + PATH, PATH.rsplit("/", 1)[1]],
    ids=["old-name", "suffix", "case", "prefix", "base-name"],
)
def test_only_the_exact_configured_path_is_read_as_the_workflow(other: str) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run(path=other, head_sha=OLD_SHA)]
    assert rules.of_workflow(other, PATH) is False
    assert hub.run_full() == 0 and hub.last[0] == "pending"
    assert not [p for p in hub.asked if OLD_SHA in p or "/jobs?" in p or "contents/" in p]


def test_old_path_runs_count_toward_the_bound_and_the_message_says_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run(id=n, path=OLD_PATH, head_sha=OLD_SHA) for n in (1, 2)]
    hub.fail = f"ref={OLD_SHA}"
    assert hub.run_full() == 1 and hub.last[0] == "failure"
    assert "any workflow path" in capsys.readouterr().err


def test_old_path_runs_still_running_count_toward_the_bound(tmp_path: Path) -> None:
    """Named for this exact tree, they count by their name alone, finished or not."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [
        _api_run(id=n, path=OLD_PATH, head_sha=OLD_SHA, status="in_progress", conclusion=None)
        for n in (1, 2)
    ]
    assert hub.run_full(out) == 1 and hub.last[0] == "failure"
    assert "full_start" not in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "missing",
    [{"id": None}, {"id": "5"}, {"head_sha": None}, {"head_sha": "not-a-commit"}],
    ids=["no-id", "text-id", "no-commit", "bad-commit"],
)
def test_a_run_named_for_this_tree_with_no_id_or_commit_is_could_not_check_on_any_path(
    missing: dict[str, object], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A malformed listing is never a start, whatever path the run names."""
    for where in (OLD_PATH, PATH):
        hub, out = FullHub([CORE]), tmp_path / "out"
        hub.runs = [_api_run(path=where, **missing)]
        assert hub.run_full(out) == 1 and hub.last[0] == "failure"
        assert "full_start" not in out.read_text(encoding="utf-8")
        assert "a full run has no id or commit" in capsys.readouterr().err


def test_a_short_page_of_jobs_below_their_total_count_is_could_not_check(
    tmp_path: Path,
) -> None:
    """Page 2 answers no jobs although total_count says two more: never "missing"."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    _filled(hub, 99)
    hub.short = {2}
    assert hub.run_full(out) == 1 and hub.last[0] == "failure"
    assert "full_start" not in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "total", [4, 2, "3", None, True], ids=["more", "fewer", "text", "null", "bool"]
)
def test_a_jobs_total_count_that_is_not_the_number_listed_is_could_not_check(
    total: object,
) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.total = total  # three jobs are listed
    assert hub.run_full() == 1 and hub.last[0] == "failure"


def test_a_true_total_count_is_not_the_number_one() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.jobs, hub.total = hub.jobs[:1], True  # one job listed
    assert hub.run_full() == 1 and hub.last[0] == "failure"


def test_a_jobs_answer_without_a_total_count_is_read_by_its_pages() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    _filled(hub, 99)
    hub.total = ABSENT
    assert hub.run_full() == 0 and hub.last[0] == "success"


# --- the comparison with main, the jobs' names and the test merge's date ----------------

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


@pytest.mark.parametrize(("status", "state"), [("behind", "success"), ("identical", "success")])
def test_a_run_whose_commit_main_contains_counts(status: str, state: str) -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.on_main = {"9" * 40: status}
    assert hub.run_full() == 0 and hub.last[0] == state


@pytest.mark.parametrize("status", ["ahead", "diverged"])
def test_a_run_whose_commit_main_does_not_contain_is_not_verified(
    status: str, tmp_path: Path
) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    hub.on_main = {"9" * 40: status}
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start=true" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "weird"},
        {"status": "Behind"},
        {"status": None},
        {"status": 3},
        {},
        [],
        None,
        "behind",
    ],
    ids=["unknown", "case", "null", "number", "no-status", "list", "none", "text"],
)
def test_a_comparison_that_is_not_an_answer_is_could_not_check_never_not_contained(
    answer: object, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Never "not on main", which starts a run and later says it did not finish cleanly."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    hub.comparison = answer
    assert hub.run_full(out) == 1 and hub.last[0] == "failure"
    assert "full_start" not in out.read_text(encoding="utf-8")
    assert "comparison of a full run's commit" in capsys.readouterr().err


def test_the_comparison_asks_for_one_commit_and_one_file() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.run_full()
    asked = [p for p in hub.asked if p.startswith("repos/o/r/compare/main...")]
    assert asked and set(asked) == {f"repos/o/r/compare/main...{'9' * 40}?per_page=1&page=1"}


@pytest.mark.parametrize(
    "name",
    [
        "Every check",
        "full / Every check",
        "PR / full / Every check",
        "a / b / Every check",
        "a / b / c / Every check",
        "a/b / Every check",
    ],
)
def test_the_test_job_is_named_by_the_last_part_of_its_name(name: str) -> None:
    """The run passes only when the renamed job is found: a job not found is missing."""
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    hub.jobs[1] = {**hub.jobs[1], "name": name, "conclusion": "success"}
    assert hub.run_full() == 0 and hub.last[0] == "success"


def test_the_bind_job_is_named_by_the_last_part_of_its_name_through_nested_calls() -> None:
    hub = FullHub([CORE])
    hub.runs = [_api_run()]
    for job in hub.jobs:
        job["name"] = "PR / " + job["name"]  # full / ... called from another caller
    assert hub.run_full() == 0 and hub.last[0] == "success"


@pytest.mark.parametrize(
    "name",
    [
        "full / Not Every check",
        "Not Every check",
        "x/Every check",
        "full / every check",
        "full / Every check (1)",
        "full / Every checks",
        "full / Every check ",
        "full /  Every check",
    ],
)
def test_a_job_whose_name_only_ends_like_the_test_job_is_not_it(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    beside = FullHub([CORE])
    beside.runs = [_api_run()]
    beside.jobs.append({"name": name, "status": "completed", "conclusion": "failure"})
    assert beside.run_full() == 0 and beside.last[0] == "success"  # not a second test job
    alone = FullHub([CORE])
    alone.runs = [_api_run()]
    alone.jobs[1] = {"name": name, "status": "completed", "conclusion": "success"}
    capsys.readouterr()
    assert alone.run_full() == 0 and alone.last[0] == "failure"  # never a pass
    assert "full checks missing (run 99)" in capsys.readouterr().out


def test_a_job_whose_name_only_ends_like_the_bind_job_is_not_it(tmp_path: Path) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run()]
    hub.jobs[0] = {**hub.jobs[0], "name": "full / Not Bind the run to the pull request"}
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start=true" in out.read_text(encoding="utf-8")


def test_the_reader_s_job_names_are_full_checks_yml_s() -> None:
    """The two names are a contract with every project that calls full-checks.yml."""
    text = (WORKFLOWS / "full-checks.yml").read_text(encoding="utf-8")
    jobs: dict[str, Any] = yaml.safe_load(text)["jobs"]
    assert (jobs["bind"]["name"], jobs["test"]["name"]) == (reader.BIND_JOB, reader.TEST_JOB)
    assert " / " not in reader.BIND_JOB and " / " not in reader.TEST_JOB


@pytest.mark.parametrize(
    "made",
    [
        "",
        None,
        ABSENT,
        3,
        "2026-12-03",
        "2026-12-03T12:00:00+00:00",
        "2026-12-03 12:00:00Z",
        "2026-12-03T12:00:00.5Z",
        "2026-12-03T12:00:00Z ",
        "2026-12-03T12:00:00",
        "\u0662\u0660\u0662\u0666-12-03T12:00:00Z",
    ],
    ids=[
        "empty",
        "null",
        "absent",
        "number",
        "day",
        "offset",
        "space",
        "fraction",
        "trailing",
        "no-z",
        "other-digits",
    ],
)
def test_a_test_merge_without_a_date_in_github_s_form_is_could_not_check(
    made: object, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no date every finished run of the head counted, and starts stopped early."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.made = made
    assert hub.run_full(out) == 1 and hub.last[0] == "failure"
    assert "full_start" not in out.read_text(encoding="utf-8")
    assert "test merge has no commit date" in capsys.readouterr().err


@pytest.mark.parametrize("created", [None, "", "x", "2026-12-03T00:00:00+00:00"])
def test_a_finished_run_for_this_head_without_a_creation_time_is_could_not_check(
    created: object, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [_api_run(display_title=full_run.title(7, HEAD, OTHER), created_at=created)]
    assert hub.run_full(out) == 1 and hub.last[0] == "failure"
    assert "full_start" not in out.read_text(encoding="utf-8")
    assert "has no creation time" in capsys.readouterr().err


def test_a_creation_time_is_not_asked_of_runs_the_bound_never_counts(tmp_path: Path) -> None:
    """Another pull request's run, or one still running, cannot stop this gate."""
    hub, out = FullHub([CORE]), tmp_path / "out"
    hub.runs = [
        _api_run(id=1, display_title=full_run.title(8, HEAD, TREE), created_at=None),
        _api_run(
            id=2,
            display_title=full_run.title(7, HEAD, OTHER),
            status="queued",
            conclusion=None,
            created_at=None,
        ),
    ]
    assert hub.run_full(out) == 0
    assert hub.last[0] == "pending" and "full_start=true" in out.read_text(encoding="utf-8")


def test_a_run_created_as_the_test_merge_was_made_counts_and_one_a_second_before_does_not(
    tmp_path: Path,
) -> None:
    shown = full_run.title(7, HEAD, OTHER)
    at, before = "2026-12-03T12:00:00Z", "2026-12-03T11:59:59Z"
    counted = FullHub([CORE])
    counted.made = at
    counted.runs = [_api_run(id=n, display_title=shown, created_at=at) for n in (1, 2)]
    assert counted.run_full() == 1 and counted.last[0] == "failure"  # the bound is reached
    early, out = FullHub([CORE]), tmp_path / "out"
    early.made = at
    early.runs = [
        _api_run(id=1, display_title=shown, created_at=at),
        _api_run(id=2, display_title=shown, created_at=before),
    ]
    assert early.run_full(out) == 0 and "full_start=true" in out.read_text(encoding="utf-8")


# A bound check: where its check run came from (decision 0032) ------------------------


def _bound_check(n: int = 1, app: int = 15368, conclusion: str = "success") -> dict[str, Any]:
    """Return check run ``n`` named PR size, as the API lists it, in check suite ``100 + n``."""
    return {
        "id": n,
        "name": "PR size",
        "app": {"id": app},
        "head_sha": HEAD,
        "check_suite": {"id": 100 + n},
        "status": "completed",
        "conclusion": conclusion,
    }


def _trusted_run(n: int = 1) -> dict[str, Any]:
    """Return the default branch's run of repository-pr-size.yml for pull request 7."""
    return {
        "id": 9000 + n,
        "check_suite_id": 100 + n,
        "path": ".github/workflows/repository-pr-size.yml",
        "event": "pull_request_target",
        "head_sha": HEAD,
        "display_title": "Repository PR size #7",
        "status": "completed",
        "referenced_workflows": [
            {"path": "o/r/.github/workflows/gate.yml@x", "ref": "refs/heads/main"}
        ],
    }


def _measured(*files: dict[str, Any]) -> Hub:
    """Return a pull request whose head the trusted size check measured."""
    hub = Hub(list(files) or [CORE])
    hub.statuses = [_status("Review labels", "success")]
    hub.bound, hub.runs = [_bound_check()], [_trusted_run()]
    return hub


def test_a_bound_check_passes_from_the_default_branch_s_workflow() -> None:
    """Every check run of the name is read, from any app, with every attempt."""
    hub = _measured()
    assert hub.run(BOUND) == 0
    assert hub.last[0] == "success"
    reads = [path for path in hub.asked if "/check-runs?" in path]
    assert reads and all("filter=all" in path and "app_id" not in path for path in reads)


def test_a_check_run_of_the_name_from_another_app_fails_the_gate() -> None:
    """A Greptile-made "PR size" is seen, so it cannot hide beside the trusted one."""
    hub = _measured()
    hub.bound.append(_bound_check(2, app=867647))
    assert hub.run(BOUND) == 0
    assert hub.last == (
        "failure",
        "Strict lane (files other than documents change): failed: PR size",
    )


def test_a_forged_check_fails_and_a_missing_one_waits_in_the_light_lane() -> None:
    """A documents-only pull request is not a way round the check."""
    forged = _measured(_file())
    forged.bound.append(_bound_check(2, app=867647))
    assert forged.run(BOUND) == 0
    assert forged.last == ("failure", "Light lane: failed: PR size")
    waiting = _measured(_file())
    waiting.bound, waiting.runs = [], []
    assert waiting.run(BOUND) == 0
    assert waiting.last == ("pending", "Light lane: waiting for PR size")


def test_workflow_runs_that_do_not_end_are_could_not_check() -> None:
    """A full last page of runs may hide the run a check came from."""
    hub = _measured()
    hub.runs = [_trusted_run(i) for i in range(1, reader.MAX_PAGES * 100 + 1)]
    assert hub.run(BOUND) == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")


def test_workflow_runs_short_of_their_total_count_are_could_not_check() -> None:
    """A last page that ends early may hide a run: the read is whole or could not check."""
    hub = _measured()
    hub.answers["/actions/runs?"] = {"workflow_runs": [_trusted_run()], "total_count": 2}
    assert hub.run(BOUND) == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")


class Starting(Hub):
    """A hub on which a new run of the workflow starts as soon as the runs are listed."""

    def get(self, path: str) -> object:
        """Answer one read; after the workflow runs are listed, run 2 and its check appear."""
        answer = super().get(path)
        if "/actions/runs?" in path and len(self.runs) == 1:
            self.runs.append(_trusted_run(2))
            self.bound.append({**_bound_check(2), "status": "in_progress", "conclusion": None})
        return answer


def test_a_run_that_starts_while_the_gate_reads_is_never_could_not_check() -> None:
    """Check runs are read before workflow runs, so every check run read has its run.

    A run started between the two reads would otherwise show a check run whose suite
    has no workflow run, and the gate would fail the head as could not check.
    """
    hub = Starting([CORE])
    hub.statuses = [_status("Review labels", "success")]
    hub.bound, hub.runs = [_bound_check()], [_trusted_run()]
    assert hub.run(BOUND) == 0
    # The first pass judged before run 2 started; the second waits for it.
    assert hub.states == ["pending", "success", "pending"]
    assert hub.last[1].endswith("waiting for PR size")


class Refused(Hub):
    """A hub that refuses the workflow runs read with HTTP ``status`` (403: no scope)."""

    status = 403

    def get(self, path: str) -> object:
        """Answer one read; the workflow runs are refused with ``status``."""
        if "/actions/runs?" in path:
            refused = fb.FeedbackError(f"GitHub refused GET {path} ({self.status})")
            refused.status = self.status
            raise refused
        return super().get(path)


class Broken(Refused):
    """A hub on which the workflow runs read fails with a server error."""

    status = 500


def test_only_a_403_on_the_runs_read_names_actions_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Another failure is could not check with its own reason, not a missing scope."""
    hub = Broken([CORE])
    hub.statuses = [_status("Review labels", "success")]
    hub.bound, hub.runs = [_bound_check()], [_trusted_run()]
    assert hub.run(BOUND) == 1
    assert hub.last[0] == "failure"
    err = capsys.readouterr().err
    assert "(500)" in err and "actions: read" not in err


def test_runs_refused_for_want_of_actions_read_are_could_not_check_and_say_so(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A caller that grants no ``actions: read`` learns what to grant; never a pass."""
    hub = Refused([CORE])
    hub.statuses = [_status("Review labels", "success")]
    hub.bound, hub.runs = [_bound_check()], [_trusted_run()]
    assert hub.run(BOUND) == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")
    assert "actions: read" in capsys.readouterr().err


def test_check_runs_short_of_their_total_count_are_could_not_check() -> None:
    """A short last page of check runs may hide a forged one: whole, or could not check."""
    hub = _measured()
    hub.answers["/check-runs?check_name=PR%20size"] = {
        "check_runs": [_bound_check()],
        "total_count": 2,
    }
    assert hub.run(BOUND) == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")


def test_a_check_run_whose_suite_has_no_run_is_could_not_check() -> None:
    """The Actions app's check run with no workflow run on the head is not judged."""
    hub = _measured()
    hub.runs = []
    assert hub.run(BOUND) == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")


@pytest.mark.parametrize(
    "missing", ["path", "event", "head_sha", "display_title", "referenced_workflows", "status"]
)
def test_a_run_missing_a_field_is_could_not_check(missing: str) -> None:
    """Never a pass, and never a guess about what the run was."""
    hub = _measured()
    del hub.runs[0][missing]
    assert hub.run(BOUND) == 1
    assert hub.last[0] == "failure"


# --- Base check (gate.base_check, decision 0033) ------------------------------------------
#
# With gate.base_check on, both lanes also need the base job's newest run for this pull
# request to have passed, with none still going, and this pull request's Base check to be
# a success recorded at the default branch's tip, read after everything else.

TIP = "9" * 40
BASE_JOB_NAME = "base / Base check run"
BASE_GATE = rules.rules(
    parse_config(
        '[framework]\nversion = "0.1"\n[gate]\nbase_check = true\nchecks = [{ name = '
        f'"{BASE_JOB_NAME}", app = 15368, workflow = "base-trusted.yml", '
        'title = "Base status" }]\n'
    )
)
UNBOUND_GATE = rules.rules(
    parse_config(
        '[framework]\nversion = "0.1"\n[gate]\nbase_check = true\n'
        f'checks = [{{ name = "{BASE_JOB_NAME}", app = 15368 }}]\n'
    )
)
JOB_RUNS = f"/commits/{HEAD}/check-runs?check_name=base%20%2F%20Base%20check%20run"
BRANCH = "repos/o/r/branches/main"


def _base_status(state: str = "success", tip: str = TIP, pr: int = 7) -> dict[str, Any]:
    """Return the base job's Base check status, recorded at ``tip`` for pull request ``pr``."""
    said = base_record.write("this head's checks ran", base_record.Record(pr, tip))
    return {**_status("Base check", state, n=50), "description": said}


class BaseHub(Hub):
    """A pull request whose base job ran for it, from the default branch, and passed."""

    def __init__(self, files: list[dict[str, Any]]) -> None:
        """Start with every review passed, the base job's run and its Base check status."""
        super().__init__(files)
        self.statuses = [_status("Review labels", "success"), _base_status()]
        self.job = [{**_bound_check(), "name": BASE_JOB_NAME}]
        run = _trusted_run()
        run["path"], run["display_title"] = ".github/workflows/base-trusted.yml", "Base status #7"
        self.runs = [run]
        self.tip: object = {"name": "main", "commit": {"sha": TIP}}
        self.job_checks: list[dict[str, Any]] = []

    def get(self, path: str) -> object:
        """Answer the base job's check runs and the default branch's tip too."""
        if path == BRANCH and not (self.fail and self.fail in path):
            self.asked.append(path)
            return self.tip
        if JOB_RUNS in path and "filter=all" in path:
            self.asked.append(path)
            return {"check_runs": self.job, "total_count": len(self.job)}
        if JOB_RUNS in path and "app_id=15368" in path:
            self.asked.append(path)
            return {"check_runs": self.job_checks}
        return super().get(path)


def test_base_check_at_the_tip_and_a_passed_base_job_pass_and_the_tip_is_read_last() -> None:
    hub = BaseHub([CORE])
    assert hub.run(BASE_GATE) == 0
    assert hub.last == (
        "success",
        "Strict lane (files other than documents change): reviews complete",
    )
    passes = [path for path in hub.asked if path != "repos/o/r/pulls/7"][-8:]
    assert passes[3] == BRANCH and passes[7] == BRANCH  # last in each pass: read fresh twice


def test_base_check_at_an_older_tip_waits_and_the_log_says_what_to_do(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hub = BaseHub([CORE])
    hub.statuses[-1] = _base_status(tip="8" * 40)
    assert hub.run(BASE_GATE) == 0
    assert hub.last[0] == "pending" and hub.last[1].endswith("waiting for Base check")
    assert "- Base check: waiting (Base check judged base 8888888" in capsys.readouterr().out


def test_base_check_failed_fails_the_light_lane_too() -> None:
    hub = BaseHub([_file()])
    hub.statuses[-1] = _base_status("failure")
    assert hub.run(BASE_GATE) == 0
    assert hub.last == ("failure", "Light lane: failed: Base check")
    missing = BaseHub([_file()])
    missing.statuses = [_status("Review labels", "success"), _base_status(pr=8)]
    assert missing.run(BASE_GATE) == 0
    assert missing.last == ("pending", "Light lane: waiting for Base check")


@pytest.mark.parametrize(
    "tip",
    [
        {"name": "other", "commit": {"sha": TIP}},
        {"name": "main", "commit": {"sha": "zz"}},
        {"name": "main"},
        [],
    ],
)
def test_a_tip_that_is_not_the_default_branch_s_commit_is_could_not_check(tip: object) -> None:
    hub = BaseHub([CORE])
    hub.tip = tip
    assert hub.run(BASE_GATE) == 1
    assert hub.last == ("failure", "The merge gate could not check this head; re-run it")


def test_a_tip_that_cannot_be_read_is_could_not_check() -> None:
    hub = BaseHub([CORE])
    hub.fail = BRANCH
    assert hub.run(BASE_GATE) == 1
    assert hub.last[0] == "failure"


def test_a_base_job_run_still_queued_keeps_the_gate_waiting() -> None:
    """A run waiting its turn may have no check run yet: its workflow run shows it."""
    hub = BaseHub([CORE])
    queued = {**hub.runs[0], "id": 9002, "check_suite_id": 102, "status": "queued"}
    hub.runs.append(queued)
    assert hub.run(BASE_GATE) == 0
    assert hub.last == (
        "pending",
        "Strict lane (files other than documents change): waiting for base / Base check run",
    )


def test_the_run_whose_last_job_is_this_gate_does_not_keep_it_waiting() -> None:
    """Its base job has ended, though the run is still going while the gate reads."""
    hub = BaseHub([CORE])
    hub.runs[0]["status"] = "in_progress"
    assert hub.run(BASE_GATE) == 0
    assert hub.last[0] == "success"


@pytest.mark.parametrize(("conclusion", "state"), [("skipped", "pending"), ("failure", "failure")])
def test_an_unbound_base_job_passes_only_on_success_even_for_a_trusted_author(
    conclusion: str, state: str
) -> None:
    """A skipped base job measured nothing, whoever wrote the pull request: in either lane."""
    for files in ([CORE], [_file()]):
        hub = BaseHub(files)
        hub.job_checks = [{**_bound_check(conclusion=conclusion), "name": BASE_JOB_NAME}]
        assert hub.run(UNBOUND_GATE) == 0
        assert hub.last[0] == state, files
    hub.job_checks = [{**_bound_check(), "name": BASE_JOB_NAME}]
    hub.posted.clear()
    assert hub.run(UNBOUND_GATE) == 0 and hub.last[0] == "success"
