"""Tests for posting the Council review status (devloop.council_status).

The invariant: the status on a pull request's head is the verdict of a report on that
head, or pending while a required tier has none, or success where no council is needed.
Where a council is needed, CI leaves a verdict already on the head. A change that cannot
be read is not judged: the run fails, CI says so on the head unless a verdict stands
there, and a maintainer's post writes nothing. With no head, nothing is posted.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from budgets import quiet
from review_helpers import pull

from devloop.config import Config
from devloop.council import Rules, parse_card
from devloop.council_report import parse_report
from devloop.council_status import CONTEXT, COULD_NOT_CHECK, Api, publish
from devloop.github_client import Reply
from devloop.review import feedback as fb

HEAD = "a" * 40
#: The base branch's commit the pull request names, and the merge base GitHub answers.
BASE, MERGE = "c" * 40, "d" * 40
CARD = (
    '---\nname: architect\ntitle: Architect\nsummoned_by: ["**"]\ntiers: [1, 2]\n'
    "reviewer: core\n---\nMandate: m\nChecks: c\nSeverity anchors: s\nProof methods: p\n"
)
CARDS = {"architect": parse_card(CARD, "architect")}
CONFIG = Config.default(version="0.6")
TIERED = replace(CONFIG, tiers={1: ("src/*",), 3: ("docs/*",)})


def _report(pr: int = 7, head: str = HEAD, verdict: str = "safe", base: str = MERGE) -> str:
    """Return a report's text; ``base`` empty leaves the key out, as older reports did."""
    named = f'base: "{base}"\n' if base else ""
    return (
        f'---\npr: {pr}\nhead: "{head}"\ntier: 1\nreviewers: ["core"]\n'
        f'verdict: "{verdict}"\nfindings: {{"P0": 0, "P1": 0, "P2": 0, "P3": 0}}\n'
        f"{named}---\n"
    )


class Fake:
    """A fake GitHub with one pull request (#7); records every status posted."""

    def __init__(
        self,
        files: list[str],
        current: str | None = None,
        fail: str = "",
        said: str | None = None,
        renamed: dict[str, str] | None = None,
    ) -> None:
        """Answer with ``files`` as the change, ``current`` as the head's status.

        Unless ``said``, that status is a council's verdict for #7 at tier 1.
        """
        self.files, self.current, self.fail = files, current, fail
        counts = f"P0 0, P1 0, P2 0, P3 0 [#7 base {MERGE} tier 1]"
        self.said = f"{'not ' * (current == 'failure')}safe: {counts}" if said is None else said
        self.renamed = renamed or {}
        self.posted: list[dict[str, Any]] = []
        #: What each read of the pull request answers, in turn (the last one repeats),
        #: the branches of this repository headed by its commit, and every GET made.
        self.pulls: list[dict[str, object]] = [pull(HEAD)]
        self.shared: list[dict[str, str]] = []
        self.gets: list[str] = []
        #: When set, the comparison's files answered as they are, and the head's status as it is.
        self.listing: list[object] | None = None
        #: What the pull request reports (files: as many as are listed, unless set), what
        #: the comparison covers, and when set the whole reply to the comparison.
        self.commits: object = 1
        self.changed_files: object = None
        self.total_commits: object = 1
        self.merge_base: object = {"sha": MERGE}
        self.raw_compare: object | None = None
        self.raw_status: dict[str, object] | None = None
        #: When set, the whole reply to the read of the head's statuses.
        self.raw_reply: object | None = None
        #: The replies that name the default branch's tip, and compare a commit with it.
        self.tip: object = {"sha": "b" * 40}
        self.compare: object = None

    def __call__(self, method: str, url: str, token: str, body: object) -> Reply:
        """Answer one request."""
        if self.fail and self.fail in url:
            return Reply(403, {"message": "no"})
        if method == "POST":
            assert isinstance(body, dict) and url.endswith(f"/statuses/{HEAD}")
            self.posted.append(body)
            return Reply(201, {})
        self.gets.append(url)
        if url.endswith("/commits/HEAD"):
            return Reply(200, self.tip)
        if f"/compare/{BASE}..." in url:
            return Reply(200, self._compared())
        if "/compare/" in url:
            return Reply(200, self.compare)
        if url.endswith("/pulls/7"):
            record = dict(self.pulls.pop(0) if len(self.pulls) > 1 else self.pulls[0])
            base = record["base"]
            assert isinstance(base, dict)
            record["base"] = {"sha": BASE, **base}
            record.setdefault("commits", self.commits)
            listed = len(self.listing if self.listing is not None else self.files)
            record.setdefault(
                "changed_files", listed if self.changed_files is None else self.changed_files
            )
            return Reply(200, record)
        if url.endswith(f"/commits/{HEAD}/branches-where-head"):
            return Reply(200, self.shared)
        if f"/commits/{HEAD}/status" in url:
            if self.raw_reply is not None:
                return Reply(200, self.raw_reply)
            status = self.raw_status or {
                "context": CONTEXT,
                "state": self.current,
                "description": self.said,
            }
            found = [status] if self.current else []
            return Reply(200, {"statuses": found, "total_count": len(found)})
        raise AssertionError(f"unexpected {method} {url}")

    def _compared(self) -> object:
        """Return the comparison of the pull request's two commits."""
        if self.raw_compare is not None:
            return self.raw_compare
        listed: list[object] = [
            {"filename": f, **({"previous_filename": self.renamed[f]} if f in self.renamed else {})}
            for f in self.files
        ]
        return {
            "total_commits": self.total_commits,
            "merge_base_commit": self.merge_base,
            "files": self.listing if self.listing is not None else listed,
        }


def _publish(fake: Fake, text: str | None, config: Config = TIERED) -> str:
    """Publish for #7 against ``fake`` and return the state it decided ("" when not due)."""
    api = Api("t", "o/r", send=fake, budget=quiet())
    report = parse_report(text) if text is not None else None
    verdict = publish(api, 7, lambda: Rules(config, CARDS, "Rules: fixed"), report, "run")
    return verdict.state if verdict is not None else ""


def test_a_safe_report_on_the_head_is_posted_as_success() -> None:
    """The maintainer's report becomes the head's status."""
    fake = Fake(["src/app.py"])
    assert _publish(fake, _report()) == "success"
    assert [(p["state"], p["context"]) for p in fake.posted] == [("success", CONTEXT)]
    assert fake.posted[0]["target_url"] == "run"


def test_ci_marks_a_required_tier_pending_and_a_tier_without_one_passed() -> None:
    """With no report, a tier-1 head waits; a docs-only head needs no council."""
    tier1, tier3 = Fake(["src/app.py"]), Fake(["docs/a.md"])
    assert _publish(tier1, None) == "pending"
    assert _publish(tier3, None) == "success"
    assert "not required" in tier3.posted[0]["description"]


@pytest.mark.parametrize("existing", ["success", "failure"])
def test_ci_never_overwrites_a_verdict_already_on_the_head(existing: str) -> None:
    """A maintainer's verdict on this exact head stands; CI posts nothing over it."""
    fake = Fake(["src/app.py"], current=existing)
    assert _publish(fake, None) == existing
    assert fake.posted == []


def test_ci_replaces_its_own_pending_and_a_report_replaces_anything() -> None:
    """Pending is CI's own; a maintainer's report is posted whatever stands."""
    pending = Fake(["src/app.py"], current="pending")
    assert _publish(pending, None) == "pending" and len(pending.posted) == 1
    old = Fake(["src/app.py"], current="success")
    assert _publish(old, _report(verdict="not safe")) == "failure"
    assert old.posted[0]["state"] == "failure"


def test_a_report_for_another_pull_request_or_commit_is_posted_as_pending() -> None:
    """The status says why it is not judged."""
    other_pr, old_head = Fake(["src/app.py"]), Fake(["src/app.py"])
    assert _publish(other_pr, _report(pr=8)) == "pending"
    assert _publish(old_head, _report(head="b" * 40)) == "pending"
    assert "#8" in other_pr.posted[0]["description"]


def _outputs(tmp_path: Path) -> tuple[str, Any]:
    """Return a ``$GITHUB_OUTPUT`` path, and a function that reads what was written to it."""
    path = tmp_path / "output"
    path.write_text("", encoding="utf-8")
    return str(path), lambda: dict(line.split("=", 1) for line in path.read_text().splitlines())


def _run(fake: Fake, text: str | None, outputs: str = "", config: Config = TIERED) -> str:
    """Publish for #7 with ``$GITHUB_OUTPUT`` at ``outputs``; return the state decided."""
    api = Api("t", "o/r", send=fake, budget=quiet())
    report = parse_report(text) if text is not None else None
    verdict = publish(api, 7, lambda: Rules(config, CARDS, "Rules: fixed"), report, "run", outputs)
    return verdict.state if verdict is not None else ""


def test_a_head_that_cannot_be_read_gets_no_status(tmp_path: Path) -> None:
    """With no head there is no commit to report on: the run fails and writes nothing."""
    fake = Fake(["src/app.py"], fail="/pulls/7")
    outputs, read = _outputs(tmp_path)
    with pytest.raises(fb.FeedbackError):
        _run(fake, None, outputs)
    assert fake.posted == [] and read() == {}


@pytest.mark.parametrize("part", ["/compare/", "/commits/"])
def test_ci_that_cannot_check_a_head_says_so_on_it(tmp_path: Path, part: str) -> None:
    """Not judged is never a pass and never silence: the head gets a failure that says why.

    The run still fails, and the workflow is told a status was written.
    """
    fake = Fake(["src/app.py"], fail=part)
    outputs, read = _outputs(tmp_path)
    with pytest.raises(fb.FeedbackError):
        _run(fake, None, outputs)
    assert [(p["state"], p["description"]) for p in fake.posted] == [("failure", COULD_NOT_CHECK)]
    assert read() == {"sha": HEAD, "result": "could-not-check"}


@pytest.mark.parametrize(
    "files",
    [[], [{"status": "modified"}], [{"filename": ""}], [{"filename": 7}], ["src/app.py"], [None]],
    ids=["none", "no-name", "empty-name", "not-text", "not-a-record", "null"],
)
def test_a_file_list_that_is_empty_or_malformed_is_not_judged(files: list[object]) -> None:
    """An empty list is tier 2 by default, which would pass where only tier 1 is required."""
    fake = Fake(["src/app.py"])
    fake.listing = files
    with pytest.raises(fb.FeedbackError, match="no changed file|no file name"):
        _publish(fake, None, replace(TIERED, council=replace(TIERED.council, require_status=(1,))))
    assert [(p["state"], p["description"]) for p in fake.posted] == [("failure", COULD_NOT_CHECK)]


def test_a_status_with_no_state_is_not_judged() -> None:
    fake = Fake(["src/app.py"], current="success")
    fake.raw_status = {"context": CONTEXT, "description": "safe"}
    with pytest.raises(fb.FeedbackError, match="no state"):
        _publish(fake, None)
    assert [p["state"] for p in fake.posted] == ["failure"]


@pytest.mark.parametrize("said", [COULD_NOT_CHECK, "Council review could not run; re-run the job"])
def test_ci_judges_again_a_head_it_could_not_check_before(said: str) -> None:
    """Its own failure is not a council's verdict: kept, it would stay for ever."""
    fake = Fake(["src/app.py"], current="failure", said=said)
    assert _publish(fake, None) == "pending"
    assert [p["state"] for p in fake.posted] == ["pending"]
    docs = Fake(["docs/a.md"], current="failure", said=said)
    assert _publish(docs, None) == "success"


@pytest.mark.parametrize("reply", [{"statuses": None}, {"statuses": "x"}, {}, [], "no"])
def test_a_reply_that_is_not_a_list_of_statuses_is_not_judged(reply: object) -> None:
    """Read as "no status", a verdict standing on the head would be replaced by pending."""
    fake = Fake(["src/app.py"], current="success")
    fake.raw_reply = reply
    with pytest.raises(fb.FeedbackError, match="statuses is not a list"):
        _publish(fake, None)
    assert [p["state"] for p in fake.posted] == ["failure"]


@pytest.mark.parametrize("state", ["success", "failure"])
def test_ci_that_cannot_check_leaves_a_verdict_that_stands_on_the_head(
    tmp_path: Path, state: str
) -> None:
    """One failed read must not cost a head its council verdict: the run fails, no more."""
    fake = Fake(["src/app.py"], current=state, fail="/compare/")
    outputs, read = _outputs(tmp_path)
    with pytest.raises(fb.FeedbackError):
        _run(fake, None, outputs)
    assert fake.posted == []
    assert read() == {"sha": HEAD, "result": "could-not-check"}


@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("success", "tier 2: council review not required"),
        ("failure", "Council review could not run; re-run the job"),
        ("failure", COULD_NOT_CHECK),
        ("pending", "no council report for aaaaaaa (tier 1)"),
    ],
    ids=["ci-pass", "could-not-run", "could-not-check", "pending"],
)
def test_ci_that_cannot_check_replaces_a_status_that_is_not_a_verdict(
    state: str, said: str
) -> None:
    """Only a verdict is left standing: CI's own stale pass must not outlive a failed read."""
    fake = Fake(["src/app.py"], current=state, said=said, fail="/compare/")
    with pytest.raises(fb.FeedbackError):
        _publish(fake, None)
    assert [(p["state"], p["description"]) for p in fake.posted] == [("failure", COULD_NOT_CHECK)]


def test_ci_s_failure_links_to_its_run() -> None:
    fake = Fake(["src/app.py"], fail="/compare/")
    with pytest.raises(fb.FeedbackError):
        _publish(fake, None)
    assert fake.posted[0]["target_url"] == "run"


@pytest.mark.parametrize("text", [None, "report"])
def test_a_status_that_could_not_be_posted_is_not_reported_as_posted(
    tmp_path: Path, text: str | None
) -> None:
    """The workflow hears "posted" only after the post: its last step reports the rest."""
    fake = Fake(["src/app.py"], fail="/statuses/")
    outputs, read = _outputs(tmp_path)
    with pytest.raises(fb.FeedbackError):
        _run(fake, _report() if text else None, outputs)
    assert read() == {"sha": HEAD}


def test_the_command_tells_the_workflow_through_github_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``devloop council report --post`` hands ``$GITHUB_OUTPUT`` to ``publish``."""
    from devloop import council_status
    from devloop.council import main
    from devloop.council_report import Verdict

    seen: list[str] = []

    def publish_spy(*args: object) -> Verdict:
        seen.append(str(args[-1]))
        return Verdict("pending", "no report")

    root = tmp_path / "repo"
    (root / "devloop" / "council").mkdir(parents=True)
    (root / "devloop.toml").write_text('[framework]\nversion = "0.6"\n', encoding="utf-8")
    (root / "devloop" / "council" / "architect.md").write_text(CARD, encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setattr(council_status, "publish", publish_spy)
    assert main(["report", "--root", str(root), "--post", "--pr", "7", "--repo", "o/r"]) == 1
    assert seen == [str(tmp_path / "out")]


def test_a_maintainer_s_post_that_cannot_check_posts_nothing() -> None:
    """The status on the head stays as it was: never a new pass, and no CI failure in its name."""
    fake = Fake(["src/app.py"], fail="/compare/")
    with pytest.raises(fb.FeedbackError):
        _publish(fake, _report())
    assert fake.posted == []


def test_the_workflow_is_told_what_was_done(tmp_path: Path) -> None:
    """The head as soon as it is known, then one result: the job passes on that, not on a code."""
    outputs, read = _outputs(tmp_path)
    assert _run(Fake(["src/app.py"]), None, outputs) == "pending"
    assert read() == {"sha": HEAD, "result": "posted"}
    outputs, read = _outputs(tmp_path)
    kept = Fake(["src/app.py"], current="success")
    assert _run(kept, None, outputs) == "success" and kept.posted == []
    assert read() == {"sha": HEAD, "result": "kept"}
    outputs, read = _outputs(tmp_path)
    assert _run(_fork(shared=1), None, outputs) == ""
    assert read() == {"sha": HEAD, "result": "not-due"}


def test_posting_needs_the_pull_request_and_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--post`` without ``--pr``, or with no token and no gh, cannot run (exit 2)."""
    from devloop.council import main

    root = tmp_path / "repo"
    (root / "devloop" / "council").mkdir(parents=True)
    (root / "devloop.toml").write_text('[framework]\nversion = "0.6"\n', encoding="utf-8")
    (root / "devloop" / "council" / "architect.md").write_text(CARD, encoding="utf-8")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "no-gh"))
    base = ["report", "--root", str(root), "--post"]
    assert main(base) == 2
    assert "--post needs --pr" in capsys.readouterr().err
    assert main([*base, "--pr", "7", "--repo", "o/r"]) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err
    assert main(["report", "--root", str(root), "--paths", "a.py"]) == 2
    assert "--report is needed" in capsys.readouterr().err


def test_a_post_of_a_report_with_no_base_asks_github_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Refused first: no token or repository lookup, no Api, nothing posted (decision 0034)."""
    import argparse

    from devloop import council_status

    asked: list[object] = []

    def ask(*args: object, **kwargs: object) -> str:
        """Record a lookup or an Api made: none may be."""
        asked.append(args)
        return "x/y"

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr(council_status, "_gh", ask)
    monkeypatch.setattr(council_status, "Api", ask)
    report = tmp_path / "review-pr7.md"
    report.write_text(_report(base=""), encoding="utf-8")
    args = argparse.Namespace(pr=7, repo=None, report=report, run_url="")
    assert council_status.cli(args, tmp_path) == 2
    err = capsys.readouterr().err
    assert "the report names no `base`, so it cannot be posted" in err
    assert "do not take it from a plan run now" in err
    assert asked == []


def test_a_failed_github_read_fails_the_run_so_it_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing posted is exit 2, never the exit 1 that pending gives."""
    from devloop import council_status
    from devloop.council import main

    def broken(*args: object, **kwargs: object) -> None:
        raise fb.FeedbackError("GitHub said 502")

    root = tmp_path / "repo"
    (root / "devloop" / "council").mkdir(parents=True)
    (root / "devloop.toml").write_text('[framework]\nversion = "0.6"\n', encoding="utf-8")
    (root / "devloop" / "council" / "architect.md").write_text(CARD, encoding="utf-8")
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(council_status, "publish", broken)
    argv = ["report", "--root", str(root), "--post", "--pr", "7", "--repo", "o/r"]
    assert main(argv) == 2


def test_ci_re_judges_its_own_not_required_pass() -> None:
    """CI's own "not required" success is not a council verdict, so it is never kept."""
    said = "tier 2: council review not required"
    fake = Fake(["src/app.py"], current="success", said=said)
    assert _publish(fake, None) == "pending"
    assert fake.posted[0]["state"] == "pending"


def test_a_renamed_file_is_tiered_by_where_it_came_from_too() -> None:
    """Moving tier-1 code out of a tier-1 path keeps the change tier 1."""
    fake = Fake(["docs/payments.md"], renamed={"docs/payments.md": "src/payments.py"})
    assert _publish(fake, None) == "pending"


FORK = "stranger/r"


def _fork(head_repo: str | None = FORK, shared: int = 0) -> Fake:
    """Return the fake for a fork's pull request whose head ``shared`` branches here head."""
    fake = Fake(["docs/a.md"])
    fake.pulls = [pull(HEAD, head_repo)]
    fake.shared = [{"name": f"branch-{n}"} for n in range(shared)]
    return fake


@pytest.mark.parametrize("head_repo", [FORK, None], ids=["fork", "deleted-fork"])
@pytest.mark.parametrize("text", [None, _report()], ids=["ci", "report"])
def test_a_fork_whose_head_is_a_branch_head_here_gets_no_council_status(
    capsys: pytest.CaptureFixture[str], head_repo: str | None, text: str | None
) -> None:
    """Neither CI's "not required" pass nor a report's verdict lands on the shared commit."""
    fake = _fork(head_repo, shared=1)
    assert _publish(fake, text) == "" and fake.posted == []
    assert "::notice title=Council review::No status written" in capsys.readouterr().out
    # Nothing more is read once the status is known not to be due.
    assert [u.rsplit("/", 1)[1] for u in fake.gets] == ["7", "branches-where-head"]


def test_a_status_that_is_not_due_is_a_run_that_succeeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``devloop council report --post`` exits 0: nothing was posted and nothing is wrong."""
    from devloop import council_status
    from devloop.council import main

    root = tmp_path / "repo"
    (root / "devloop" / "council").mkdir(parents=True)
    (root / "devloop.toml").write_text('[framework]\nversion = "0.6"\n', encoding="utf-8")
    (root / "devloop" / "council" / "architect.md").write_text(CARD, encoding="utf-8")
    fake = _fork(shared=2)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(council_status, "Api", lambda token, repo: Api(token, repo, fake, quiet()))
    assert main(["report", "--root", str(root), "--post", "--pr", "7", "--repo", "o/r"]) == 0
    assert fake.posted == []


def test_a_fork_whose_head_no_branch_here_shares_gets_its_council_status() -> None:
    """Statuses as before for an ordinary fork, after one read of the branches."""
    fake = _fork()
    assert _publish(fake, None) == "success"
    assert [p["state"] for p in fake.posted] == ["success"]
    assert sum("branches-where-head" in u for u in fake.gets) == 1


def test_a_same_repository_pull_request_is_never_asked_about_branches() -> None:
    """The reads of any run, and one write."""
    fake = Fake(["docs/a.md"])
    fake.shared = [{"name": "its-own-branch"}]
    assert _publish(fake, None) == "success" and len(fake.posted) == 1
    assert [u.removeprefix("https://api.github.com/repos/o/r/") for u in fake.gets] == [
        "pulls/7",
        f"compare/{BASE}...{HEAD}?per_page=1&page=1",
        f"commits/{HEAD}/status?per_page=100",
    ]


def test_a_council_guard_that_could_not_check_posts_nothing() -> None:
    """A failed read of the branches is not judged: the run fails and no status is written."""
    fake = _fork(shared=1)
    fake.fail = "branches-where-head"
    with pytest.raises(fb.FeedbackError):
        _publish(fake, None)
    assert fake.posted == []


def test_the_council_posts_on_the_commit_it_judged_when_the_head_moves() -> None:
    """The head is read once, so the guard's commit is the one the status is written on."""
    fake = _fork()
    fake.pulls = [pull(HEAD, FORK), pull("b" * 40, FORK)]
    assert _publish(fake, None) == "success" and len(fake.posted) == 1  # the fake takes HEAD only
    assert sum(u.endswith("/pulls/7") for u in fake.gets) == 1


def _hanging_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prints: str = "") -> Path:
    """Put a ``gh`` that prints ``prints`` then hangs first on PATH; return the council root."""
    from devloop import council_status

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(f"#!/bin/sh\nprintf '{prints}'\nexec sleep 10\n", "utf-8")
    (bin_dir / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(council_status, "GH_TIMEOUT", 0.5)
    root = tmp_path / "repo"
    (root / "devloop" / "council").mkdir(parents=True)
    (root / "devloop.toml").write_text('[framework]\nversion = "0.6"\n', encoding="utf-8")
    (root / "devloop" / "council" / "architect.md").write_text(CARD, encoding="utf-8")
    return root


def test_a_gh_that_hangs_is_reported_not_read_as_signed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stalled ``gh auth token`` stops within the bound: exit 2 naming it, not "sign in"."""
    from devloop.council import main

    root = _hanging_gh(tmp_path, monkeypatch)
    started = time.monotonic()
    argv = ["report", "--root", str(root), "--post", "--pr", "7", "--repo", "o/r"]
    assert main(argv) == 2
    assert time.monotonic() - started < 5
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "devloop council report: gh auth token did not answer within 0.5s\n"


def test_a_timeout_message_carries_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """What gh printed before it hung (part of a token) appears nowhere."""
    from devloop.council import main

    root = _hanging_gh(tmp_path, monkeypatch, prints="gho_SECRETPART")
    argv = ["report", "--root", str(root), "--post", "--pr", "7", "--repo", "o/r"]
    assert main(argv) == 2
    captured = capsys.readouterr()
    assert "SECRETPART" not in captured.out + captured.err
    assert "did not answer" in captured.err
