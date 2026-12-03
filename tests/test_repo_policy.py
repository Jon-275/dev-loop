"""``devloop doctor --repo``: may each pull_request_target workflow start, by policy."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from budgets import work
from repo_helpers import FORK, Fake, R, baseline, refused

from devloop import repo_settings as rs
from devloop.cli import main as cli
from devloop.repo_policy import EVENT as EVENT_NAME
from devloop.repo_policy import SETTING, Verdict, judge, workflows
from devloop.repo_read import Read, Reader

CONFIG = '[framework]\nversion = "0.11"\n[github]\nrequired_checks = ["check", "Merge gate"]\n'
LIST = f"{R}/actions/policies?per_page=100"
TRUSTED = ".github/workflows/review-trusted.yml"
OTHER = ".github/workflows/labels.yml"
PUBLIC = Read({"visibility": "public"})


def _policy(number: int = 19742, **changes: object) -> dict[str, Any]:
    """Return one policy as ``GET actions/policies/<id>`` answered on Jon-275/dev-loop."""
    made = {
        "id": number,
        "name": "Allow pull_request_target for the trusted callers",
        "target": "actions",
        "source_type": "Repository",
        "enforcement": "active",
        "conditions": {"workflow_path": {"exclude": [], "include": [TRUSTED]}},
        "rules": [
            {
                "type": "restrict_action_events",
                "parameters": {"allowed_events": ["pull_request_target"]},
            }
        ],
    }
    return {**made, **changes}


def _answers(*policies: dict[str, Any]) -> dict[str, Any]:
    """Return the listing (as GitHub's, with no conditions or rules) and each policy."""
    answers: dict[str, Any] = {
        LIST: {
            "total_count": len(policies),
            "policies": [{"id": p["id"], "name": p["name"]} for p in policies],
        }
    }
    for one in policies:
        answers[f"{R}/actions/policies/{one['id']}"] = one
    return answers


def _judge(answers: dict[str, Any], local: list[str] | str, info: Read = PUBLIC) -> Verdict:
    fake = Fake(answers)
    verdict = judge(Reader("t0ken", fake, work()), "acme/widgets", info, local)
    assert all(method == "GET" for method, _, _ in fake.calls)
    return verdict


def _workflow(root: Path, name: str, on: str) -> None:
    folder = root / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(f"name: x\n'on':\n  {on}:\n    types: [opened]\njobs: {{}}\n")


def test_a_workflow_a_policy_allows_is_ok() -> None:
    assert _judge(_answers(_policy()), [TRUSTED]).status == "ok"


def test_a_workflow_no_policy_allows_is_named() -> None:
    verdict = _judge(_answers(_policy()), [TRUSTED, OTHER])
    assert verdict.status == "differs" and OTHER in verdict.reason and TRUSTED not in verdict.reason
    assert verdict.found == [TRUSTED]


@pytest.mark.parametrize(
    "changes",
    [
        {"enforcement": "disabled"},
        {"conditions": {"workflow_path": {"exclude": [TRUSTED], "include": [TRUSTED]}}},
        {"rules": [{"type": "restrict_action_events", "parameters": {"allowed_events": ["push"]}}]},
        {"rules": []},
        {"conditions": {"workflow_path": {"exclude": [], "include": [".github/workflows/x.yml"]}}},
    ],
)
def test_a_policy_that_does_not_allow_it_leaves_it_blocked(changes: dict[str, Any]) -> None:
    assert _judge(_answers(_policy(**changes)), [TRUSTED]).status == "differs"


def test_no_policy_at_all_leaves_it_blocked() -> None:
    assert _judge(_answers(), [TRUSTED]).status == "differs"


def test_a_pattern_covers_the_workflows_it_matches() -> None:
    wide = {"workflow_path": {"exclude": [OTHER], "include": [".github/workflows/*"]}}
    verdict = _judge(_answers(_policy(conditions=wide)), [TRUSTED, OTHER])
    assert verdict.status == "differs" and verdict.found == [TRUSTED]


@pytest.mark.parametrize(
    "answers",
    [
        {LIST: refused(404)},
        {LIST: refused(403, "Forbidden")},
        {LIST: {"total_count": 2, "policies": [{"id": 1, "name": "a"}]}},
        {LIST: {"policies": []}},
        {LIST: {"total_count": 1, "policies": [{"name": "no id"}]}},
        {**_answers(_policy()), f"{R}/actions/policies/19742": refused(500, "Server")},
        _answers(_policy(enforcement="evaluate")),
        _answers(_policy(conditions={})),
        _answers(_policy(rules=[{"type": "restrict_action_events"}])),
        _answers(_policy(rules=["not a rule"])),
        _answers(_policy(conditions={"workflow_path": {"exclude": [], "include": ["[ab].yml"]}})),
    ],
)
def test_what_cannot_be_read_is_not_judged(answers: dict[str, Any]) -> None:
    verdict = _judge(answers, [TRUSTED])
    assert verdict.status == "not judged" and verdict.reason


def test_a_repository_that_is_not_public_needs_no_policy() -> None:
    verdict = _judge({}, [TRUSTED], Read({"visibility": "private"}))
    assert verdict.status == "ok" and "private" in verdict.reason


def test_an_unknown_visibility_is_not_judged() -> None:
    assert _judge({}, [TRUSTED], Read({})).status == "not judged"
    assert _judge({}, [TRUSTED], Read(reason="HTTP 403")).status == "not judged"


def test_no_workflow_on_the_event_reads_nothing_and_is_ok() -> None:
    assert _judge({}, []).status == "ok"


def test_the_workflows_on_the_event_are_found_outside_comments(tmp_path: Path) -> None:
    _workflow(tmp_path, "a.yml", "pull_request_target")
    _workflow(tmp_path, "b.yml", "pull_request")
    (tmp_path / ".github/workflows/c.yml").write_text("# pull_request_target\non: push\n")
    (tmp_path / ".github/workflows/d.yaml").write_text("on: [push, pull_request_target]\n")
    assert workflows(tmp_path) == [".github/workflows/a.yml", ".github/workflows/d.yaml"]


def test_a_workflow_that_cannot_be_read_is_a_reason(tmp_path: Path) -> None:
    _workflow(tmp_path, "a.yml", "pull_request")
    (tmp_path / ".github/workflows/b.yml").write_bytes(b"\xff")
    os.symlink(tmp_path / "x", tmp_path / ".github/workflows/c.yml")
    found = workflows(tmp_path)
    assert isinstance(found, str) and "b.yml" in found and "c.yml" in found


def test_doctor_repo_prints_the_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "devloop.toml").write_text(CONFIG, encoding="utf-8")
    _workflow(tmp_path, "review-trusted.yml", "pull_request_target")
    _workflow(tmp_path, "labels.yml", "pull_request_target")
    answers = {**baseline(), **_answers(_policy())}
    answers[R] = {**answers[R], "visibility": "public"}
    code = rs.main(
        tmp_path, "acme/widgets", False, {"GITHUB_TOKEN": "t0ken"}, Fake(answers), work()
    )
    out = capsys.readouterr().out
    assert code == 1
    assert f"differs    {SETTING}" in out and OTHER in out


def test_an_empty_include_covers_every_workflow_not_excluded() -> None:
    """GitHub: an empty include "includes all workflows not matched by an excluded pattern"."""
    every = {"workflow_path": {"exclude": [OTHER], "include": []}}
    verdict = _judge(_answers(_policy(conditions=every)), [TRUSTED, OTHER])
    assert verdict.status == "differs" and verdict.found == [TRUSTED]


ACTORS = {"type": "restrict_actions_actors", "parameters": {"allowed_actors": []}}
EVENTS = {"type": "restrict_action_events", "parameters": {"allowed_events": [EVENT_NAME]}}


def test_a_rule_this_check_does_not_read_is_not_judged() -> None:
    verdict = _judge(_answers(_policy(rules=[EVENTS, ACTORS])), [TRUSTED])
    assert verdict.status == "not judged" and "restrict_actions_actors" in verdict.reason


def test_policies_that_disagree_on_one_workflow_are_not_judged() -> None:
    only_push = _policy(
        2,
        conditions={"workflow_path": {"exclude": [], "include": [".github/workflows/*"]}},
        rules=[{"type": "restrict_action_events", "parameters": {"allowed_events": ["push"]}}],
    )
    verdict = _judge(_answers(_policy(), only_push), [TRUSTED])
    assert verdict.status == "not judged" and "disagree" in verdict.reason


def test_two_policies_that_both_allow_it_are_ok() -> None:
    assert _judge(_answers(_policy(), _policy(2)), [TRUSTED]).status == "ok"


def test_a_refused_read_names_the_permission_it_needs() -> None:
    verdict = _judge({LIST: refused(403, "Resource not accessible")}, [TRUSTED])
    assert "Administration: write" in verdict.reason


def test_a_full_page_of_policies_is_not_judged() -> None:
    many = [_policy(n) for n in range(1, 101)]
    assert _judge(_answers(*many), [TRUSTED]).status == "not judged"


def test_the_event_named_only_in_an_expression_starts_nothing(tmp_path: Path) -> None:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "ci.yml").write_text(
        "on: [push]\njobs:\n  a:\n    if: github.event_name != 'pull_request_target'\n"
    )
    (folder / "inline.yml").write_text("'on': [push, pull_request_target]\njobs: {}\n")
    assert workflows(tmp_path) == [".github/workflows/inline.yml"]


def _unreadable_policies(tmp_path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    """Return a clean repository whose policies the token may not read, and its environment."""
    (tmp_path / "devloop.toml").write_text(CONFIG, encoding="utf-8")
    _workflow(tmp_path, "review-trusted.yml", "pull_request_target")
    answers = {**baseline(), LIST: refused(403, "Resource not accessible by integration")}
    answers[R] = {**answers[R], "visibility": "public"}
    return answers, {"GITHUB_TOKEN": "t0ken"}


def test_locally_a_policy_line_not_judged_exits_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    answers, env = _unreadable_policies(tmp_path)
    assert rs.main(tmp_path, "acme/widgets", False, env, Fake(answers), work()) == 3
    assert f"not judged {SETTING}" in capsys.readouterr().out


def test_in_ci_the_informational_line_is_reported_and_does_not_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    answers, env = _unreadable_policies(tmp_path)
    code = rs.main(
        tmp_path, "acme/widgets", False, env, Fake(answers), work(), informational={SETTING}
    )
    out = capsys.readouterr().out
    assert code == 0
    assert f"not judged {SETTING}" in out and "informational" in out
    assert out.splitlines()[-1].endswith("of which 1 informational")


def test_an_informational_line_that_differs_still_fails(tmp_path: Path) -> None:
    """Only "not judged" is set aside: a workflow no policy allows still fails the check."""
    answers, env = _unreadable_policies(tmp_path)
    answers.update(_answers())
    code = rs.main(
        tmp_path, "acme/widgets", False, env, Fake(answers), work(), informational={SETTING}
    )
    assert code == 1


def test_the_command_line_takes_the_informational_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[frozenset[str]] = []

    def fake(
        root: Path, repo: str, as_json: bool, env: object, *, informational: frozenset[str]
    ) -> int:
        seen.append(informational)
        return 0

    monkeypatch.setattr(rs, "main", fake)
    args = ["doctor", "--root", str(tmp_path), "--repo", "acme/widgets"]
    assert cli(args + ["--informational", SETTING]) == 0
    assert cli(args) == 0
    assert seen == [frozenset({SETTING}), frozenset()]
    with pytest.raises(SystemExit):
        cli(args + ["--informational", "allow_force_pushes"])


def test_informational_leaves_every_other_line_counted(tmp_path: Path) -> None:
    """With the flag, another setting not judged still gives exit 3."""
    answers, env = _unreadable_policies(tmp_path)
    answers[FORK] = refused(403, "Forbidden")
    code = rs.main(
        tmp_path, "acme/widgets", False, env, Fake(answers), work(), informational={SETTING}
    )
    assert code == 3


@pytest.mark.parametrize("on", ["on: *events", "on: &events [pull_request_target]", "<<: *x"])
def test_an_alias_or_anchor_on_the_events_is_not_judged(tmp_path: Path, on: str) -> None:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    (folder / "a.yml").write_text(f"x: &events [push]\n{on}\njobs: {{}}\n")
    found = workflows(tmp_path)
    assert isinstance(found, str) and "a.yml" in found


def _workflow_text(tmp_path: Path, text: str) -> list[str] | str:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.yml").write_text(text)
    return workflows(tmp_path)


def test_an_unindented_list_of_events_is_read(tmp_path: Path) -> None:
    found = _workflow_text(tmp_path, "on:\n- push\n- pull_request_target\njobs: {}\n")
    assert found == [".github/workflows/a.yml"]


def test_a_path_filter_that_names_the_event_is_no_event(tmp_path: Path) -> None:
    text = "on:\n  push:\n    paths:\n      - .github/workflows/pull_request_target.yml\njobs: {}\n"
    assert _workflow_text(tmp_path, text) == []


@pytest.mark.parametrize(
    "text",
    [
        "on: {pull_request_target: {}}\n",
        "on:\njobs: {}\n",
        "name: x\njobs:\n  a:\n    if: github.event_name == 'pull_request_target'\n",
    ],
)
def test_events_written_in_a_form_not_read_are_not_judged(tmp_path: Path, text: str) -> None:
    found = _workflow_text(tmp_path, text)
    assert isinstance(found, str) and "a.yml" in found


def test_a_workflow_that_cannot_be_opened_is_not_judged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workflow_text(tmp_path, "on: push\n")
    real = Path.read_bytes

    def refused(self: Path) -> bytes:
        if self.name == "a.yml":
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", refused)
    found = workflows(tmp_path)
    assert isinstance(found, str) and "a.yml" in found
