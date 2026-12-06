"""Tests for ``devloop main-health``: one "main is red" issue per workflow."""

import json
import os
import random
import re
import subprocess
import time
from pathlib import Path

import pytest

from devloop import main_health as health
from devloop.cli import main

SHA = "a" * 40
LISTING = ["api", "graphql"]
HEAD = ["api", "repos/{owner}/{repo}/commits/main"]


class FakeGh:
    """A model of gh over an issue store: every issue in it is open and labelled main-red.

    It answers as gh does: ``issue list`` returns at most ``--limit`` issues, and
    ``api graphql`` returns one page of 100 unless ``--paginate`` is given.
    """

    def __init__(self, open_issues: list[dict[str, object]], head: str = SHA) -> None:
        """Start with ``open_issues`` (oldest first) and main at ``head``."""
        self.open_issues = list(open_issues)
        self.head = head
        self.listing: str | None = None  # an answer that replaces the real listing
        self.calls: list[list[str]] = []

    def _nodes(self, args: list[str]) -> str:
        """Answer the graphql listing as gh and GitHub do, printed by ``--jq``: one a line.

        GitHub answers one page of ``first`` issues after the ``after`` cursor, with
        ``pageInfo`` only when the query asks for it; a declared variable the query does
        not use is an error. ``gh --paginate`` asks again with ``endCursor`` set only while
        the answer carries ``pageInfo`` with ``hasNextPage``.
        """
        fields = [args[i + 1] for i, arg in enumerate(args) if arg == "-F"]
        assert fields == ["label=main-red", "owner={owner}", "name={repo}"]
        if self.listing is not None:
            return self.listing
        query = " ".join(next(a for a in args if a.startswith("query=")).split())
        size = re.search(r"first: (\d+)", query)
        assert size is not None, "GitHub refuses a connection with no page size"
        first = int(size.group(1))
        uses_cursor = re.search(r"\bafter: \$endCursor\b", query) is not None
        if "$endCursor: String" in query and not uses_cursor:
            raise subprocess.CalledProcessError(1, ["gh", *args], stderr="endCursor not used")
        has_page_info = re.search(r"pageInfo \{ hasNextPage endCursor \}", query) is not None
        lines: list[str] = []
        cursor = 0
        for _ in range(len(self.open_issues) // first + 2):  # gh stops when GitHub says so
            start = cursor if uses_cursor else 0
            page = self.open_issues[start : start + first]
            lines += [json.dumps(issue) + "\n" for issue in page]
            more = start + first < len(self.open_issues)
            if "--paginate" not in args or not has_page_info or not more:
                return "".join(lines)
            cursor = start + first
        raise AssertionError("gh would page forever: the query ignores its cursor")

    def __call__(self, args: list[str], cwd: Path | None = None) -> str:
        """Answer one gh command, changing the store as gh would."""
        self.calls.append(args)
        if args[:2] == LISTING:
            return self._nodes(args)
        if args[:2] == HEAD:
            return self.head + "\n"
        if args[:2] == ["issue", "list"]:
            limit = int(args[args.index("--limit") + 1])
            return json.dumps(self.open_issues[:limit])
        if args[:2] == ["issue", "create"]:
            number = 1 + max((int(str(i["number"])) for i in self.open_issues), default=0)
            self.open_issues.append({"number": number, "title": args[args.index("--title") + 1]})
        if args[:2] == ["issue", "close"]:
            self.open_issues = [i for i in self.open_issues if str(i["number"]) != args[2]]
        return ""

    def verbs(self) -> list[str]:
        """Return the gh commands run, other than the head query."""
        return [" ".join(call[:2]) for call in self.calls if call[:2] != HEAD]

    def matching(self, workflow: str) -> list[int]:
        """Return the open issues titled for ``workflow``."""
        return [
            int(str(i["number"])) for i in self.open_issues if i["title"] == health.title(workflow)
        ]


def _needs(**results: str) -> dict[str, dict[str, object]]:
    return {name: {"result": result, "outputs": {}} for name, result in results.items()}


def _others(count: int) -> list[dict[str, object]]:
    """Return ``count`` open main-red issues of other workflows."""
    return [{"number": n, "title": f"main is red: other {n}"} for n in range(1, count + 1)]


@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_a_failed_or_timed_out_job_opens_the_issue(result: str) -> None:
    gh = FakeGh([])
    done = health.report(gh, "Checks", SHA, "url", _needs(quality=result, container="success"))
    assert done == "opened"
    assert gh.verbs() == ["api graphql", "label create", "issue create"]
    create = gh.calls[-1]
    assert create[create.index("--title") + 1] == "main is red: Checks"
    assert f"`quality` {result}" in create[create.index("--body") + 1]


def test_a_second_red_run_comments_on_the_open_issue() -> None:
    gh = FakeGh([{"number": 7, "title": "main is red: Checks"}])
    assert health.report(gh, "Checks", SHA, "url", _needs(quality="failure")) == "commented on #7"
    assert gh.calls[-1][:3] == ["issue", "comment", "7"]


def test_green_closes_only_this_workflows_issue() -> None:
    gh = FakeGh(
        [{"number": 3, "title": "main is red: CI"}, {"number": 7, "title": "main is red: Checks"}]
    )
    assert health.report(gh, "Checks", SHA, "url", _needs(quality="success")) == "closed #7"
    assert gh.calls[-1][:3] == ["issue", "close", "7"]


def test_green_with_no_open_issue_does_nothing() -> None:
    gh = FakeGh([])
    assert health.report(gh, "CI", SHA, "url", _needs(quality="success")) == "nothing to do"
    assert gh.verbs() == ["api graphql"]


def test_a_skipped_job_is_not_red() -> None:
    assert health.red_jobs(_needs(quality="success", container="skipped")) == []


def test_a_run_for_an_older_commit_changes_nothing() -> None:
    gh = FakeGh([{"number": 7, "title": "main is red: Checks"}], head="b" * 40)
    done = health.report(gh, "Checks", SHA, "url", _needs(quality="success"))
    assert done.startswith("skipped: main has moved on to bbbbbbbbbbbb")
    assert gh.verbs() == []


def test_the_open_issue_is_found_past_the_first_100() -> None:
    issues = _others(150)
    issues[119] = {"number": 120, "title": "main is red: Checks"}
    gh = FakeGh(issues)
    assert health.report(gh, "Checks", SHA, "url", _needs(quality="failure")) == "commented on #120"
    assert "issue create" not in gh.verbs()
    gh = FakeGh(issues)
    assert health.report(gh, "Checks", SHA, "url", _needs(quality="success")) == "closed #120"


@pytest.mark.parametrize("head", ["", "not a sha", "A" * 40, "a" * 39])
def test_an_unread_head_is_an_error_not_skipped(head: str) -> None:
    gh = FakeGh([{"number": 7, "title": "main is red: Checks"}], head=head)
    with pytest.raises(health.GhFailed) as raised:
        health.report(gh, "Checks", SHA, "url", _needs(quality="failure"))
    assert raised.value.cmd == ["gh", "api", "repos/{owner}/{repo}/commits/main"]
    assert gh.verbs() == []


@pytest.mark.parametrize(
    "listing",
    [
        "not json\n",
        '{"title": "main is red: Checks"}\n',
        '{"number": "7", "title": "x"}\n',
        '{"number": 7}\n',
        "[]\n",
        '{"number": true, "title": "x"}\n',
    ],
)
def test_a_malformed_listing_is_an_error_not_no_issue(listing: str) -> None:
    gh = FakeGh([])
    gh.listing = listing
    with pytest.raises(health.GhFailed) as raised:
        health.report(gh, "Checks", SHA, "url", _needs(quality="failure"))
    assert raised.value.cmd[:2] == ["gh", "api"]
    assert "issue create" not in gh.verbs()


def test_two_open_matches_red_comments_on_the_oldest_and_names_the_other() -> None:
    gh = FakeGh(
        [
            {"number": 9, "title": "main is red: Checks"},
            {"number": 4, "title": "main is red: Checks"},
            {"number": 5, "title": "main is red: Checks (old)"},
        ]
    )
    done = health.report(gh, "Checks", SHA, "url", _needs(quality="failure"))
    assert done == "commented on #4 (also open: #9)"
    assert gh.verbs() == ["api graphql", "issue comment"]
    assert gh.calls[-1][:3] == ["issue", "comment", "4"]


def test_two_open_matches_green_closes_both() -> None:
    gh = FakeGh(
        [
            {"number": 9, "title": "main is red: Checks"},
            {"number": 4, "title": "main is red: Checks"},
        ]
    )
    done = health.report(gh, "Checks", SHA, "url", _needs(quality="success"))
    assert done == "closed #4, #9"
    assert [call[:3] for call in gh.calls[-2:]] == [
        ["issue", "close", "4"],
        ["issue", "close", "9"],
    ]
    assert gh.matching("Checks") == []


def test_any_sequence_of_runs_leaves_one_issue_when_red_and_none_when_green() -> None:
    """End state over random runs, other workflows' issues and duplicates left from before."""
    for seed in range(200):
        rng = random.Random(seed)
        issues = _others(rng.randint(0, 150))
        for _ in range(rng.randint(0, 2)):  # duplicates opened before this fix
            issues.insert(
                rng.randint(0, len(issues)),
                {"number": 1000 + len(issues), "title": "main is red: Checks"},
            )
        gh = FakeGh(issues)
        others = [i for i in issues if i["title"] != "main is red: Checks"]
        for _ in range(rng.randint(1, 6)):
            red = rng.random() < 0.5
            before = gh.matching("Checks")
            gh.calls.clear()
            health.report(gh, "Checks", SHA, "url", _needs(quality="failure" if red else "success"))
            after = gh.matching("Checks")
            if red:
                assert after and (after == before or not before), seed
                assert ("issue create" in gh.verbs()) == (not before), seed
                assert len(after) == max(1, len(before)), seed
            else:
                assert after == [], seed
            assert [i for i in gh.open_issues if i["title"] != "main is red: Checks"] == others


def _command(argv_needs: str) -> list[str]:
    return [
        "main-health",
        "--workflow",
        "CI",
        "--sha",
        SHA,
        "--run-url",
        "u",
        "--needs",
        argv_needs,
    ]


def test_the_command_reports_what_it_did(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh = FakeGh([])
    monkeypatch.setattr(health, "run_gh", gh)
    assert main(_command(json.dumps(_needs(quality="success")))) == 0
    assert capsys.readouterr().out == "CI at aaaaaaaaaaaa: nothing to do\n"


@pytest.mark.parametrize("needs", ["{}", "not json", "[]", '{"quality": "failure"}'])
def test_missing_job_results_are_a_configuration_error(
    needs: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(_command(needs)) == 2
    assert "needs" in capsys.readouterr().err


def test_a_failed_gh_call_is_one_line_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(args: list[str], cwd: Path | None = None) -> str:
        """Fail like gh without permission."""
        raise subprocess.CalledProcessError(1, ["gh", *args], stderr="HTTP 403: Forbidden\n")

    monkeypatch.setattr(health, "run_gh", failing)
    assert main(_command(json.dumps(_needs(quality="failure")))) == 2
    assert capsys.readouterr().err == "devloop: gh api failed: HTTP 403: Forbidden\n"


def test_an_unread_head_from_the_command_is_exit_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(health, "run_gh", FakeGh([], head=""))
    assert main(_command(json.dumps(_needs(quality="success")))) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "devloop: gh api failed: gave no commit for main\n"


def test_a_gh_that_hangs_stops_within_the_timeout_and_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "gh"
    fake.write_text("#!/bin/sh\nexec sleep 10\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}")
    monkeypatch.setattr(health, "GH_TIMEOUT", 0.5)
    started = time.monotonic()
    assert main(_command(json.dumps(_needs(quality="failure")))) == 2
    assert time.monotonic() - started < 5
    assert capsys.readouterr().err == "devloop: gh api failed: did not answer within 0.5s\n"
