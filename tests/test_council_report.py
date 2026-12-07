"""Tests for the council's report and the Council review verdict (devloop.council_report).

The invariant: only a report on the pull request's current head, at its tier or riskier,
from every reviewer the change summons, with a safe verdict and no P0 or P1, is a pass.
Anything not judged is pending, never a pass, and anything unreadable is an error.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from conftest import git

from devloop.council import Plan
from devloop.council_report import NO_BASE, Report, ReportError, judge, parse_report

HEAD = "a" * 40
OTHER = "b" * 40
#: The merge base the reports below name, and the change's merge base when judged.
MB = "c" * 40
PLAN = Plan(tier=1, roles=(), reviewers={"core": ("architect",), "security": ("security",)})


def _text(**overrides: str) -> str:
    """Return a report whose frontmatter fields are overridden by ``overrides``."""
    fields = {
        "pr": "12",
        "head": f'"{HEAD}"',
        "tier": "1",
        "reviewers": '["core", "security"]',
        "verdict": '"safe"',
        "findings": '{"P0": 0, "P1": 0, "P2": 2, "P3": 1}',
        "base": f'"{MB}"',
    }
    fields.update(overrides)
    lines = [f"{key}: {value}" for key, value in fields.items() if value != ""]
    return "---\n" + "\n".join(lines) + "\n---\n\n**SAFE.** Nothing blocks.\n"


def _report(**overrides: str) -> Report:
    """Parse a report with ``overrides``."""
    return parse_report(_text(**overrides))


def test_a_safe_report_on_the_head_from_every_reviewer_passes() -> None:
    """The one passing case."""
    verdict = judge(_report(), HEAD, PLAN, required=(1,), base=MB)
    assert verdict.state == "success"
    assert "P2 2" in verdict.description and "P3 1" in verdict.description


def test_a_tier_that_needs_no_council_passes_without_a_report() -> None:
    """Tiers outside require_status never wait for a council."""
    plan = Plan(tier=2, roles=(), reviewers={"core": ("architect",)})
    verdict = judge(None, HEAD, plan, required=(1,), base=MB)
    assert verdict.state == "success"
    assert "not required" in verdict.description


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (None, "no council report"),
        (_text(head=f'"{OTHER}"'), "bbbbbbb"),
        (_text(tier="2"), "tier 2"),
        (_text(reviewers='["core"]'), "security"),
    ],
)
def test_anything_not_judged_is_pending(report: str | None, reason: str) -> None:
    """No report, a stale head, a lower tier or a missing reviewer is not a verdict."""
    parsed = parse_report(report) if report is not None else None
    verdict = judge(parsed, HEAD, PLAN, required=(1,), base=MB)
    assert verdict.state == "pending"
    assert reason in verdict.description


@pytest.mark.parametrize(
    "overrides",
    [
        {"verdict": '"not safe"'},
        {"findings": '{"P0": 1, "P1": 0, "P2": 0, "P3": 0}'},
        {"findings": '{"P0": 0, "P1": 2, "P2": 0, "P3": 0}'},
    ],
)
def test_a_not_safe_verdict_or_a_p0_or_p1_fails(overrides: dict[str, str]) -> None:
    """A safe verdict with a P0 or P1 still fails: the counts are the evidence."""
    verdict = judge(_report(**overrides), HEAD, PLAN, required=(1,), base=MB)
    assert verdict.state == "failure"


def test_only_one_combination_ever_passes() -> None:
    """Over every combination of head, tier, reviewers, verdict and findings, one passes."""
    heads = [f'"{HEAD}"', f'"{OTHER}"']
    tiers = ["1", "2"]
    reviewers = ['["core", "security"]', '["core"]', '["core", "security", "extra"]']
    verdicts = ['"safe"', '"not safe"']
    findings = [
        '{"P0": 0, "P1": 0, "P2": 0, "P3": 0}',
        '{"P0": 1, "P1": 0, "P2": 0, "P3": 0}',
        '{"P0": 0, "P1": 1, "P2": 0, "P3": 0}',
    ]
    passing = []
    for combo in itertools.product(heads, tiers, reviewers, verdicts, findings):
        head, tier, who, said, found = combo
        report = _report(head=head, tier=tier, reviewers=who, verdict=said, findings=found)
        if judge(report, HEAD, PLAN, required=(1,), base=MB).state == "success":
            passing.append(combo)
    assert passing == [
        (heads[0], "1", reviewers[0], verdicts[0], findings[0]),
        (heads[0], "1", reviewers[2], verdicts[0], findings[0]),
    ]


def test_a_report_for_another_pull_request_is_pending() -> None:
    """One pull request's review never stands for another's, even on the same commit."""
    assert judge(_report(), HEAD, PLAN, required=(1,), pr=12, base=MB).state == "success"
    verdict = judge(_report(), HEAD, PLAN, required=(1,), pr=15, base=MB)
    assert verdict.state == "pending"
    assert "#12" in verdict.description


def test_a_riskier_tier_than_the_change_counts() -> None:
    """A tier-1 review of a tier-2 change in a project that requires tier 2 is enough."""
    plan = Plan(tier=2, roles=(), reviewers={"core": ("architect",)})
    verdict = judge(_report(reviewers='["core"]'), HEAD, plan, required=(1, 2), base=MB)
    assert verdict.state == "success"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no frontmatter\n", "must start with ---"),
        ("---\npr: 1\n", "never closed"),
        (_text(head='"short"'), "head"),
        (_text(verdict='"fine"'), "verdict"),
        (_text(findings='{"P0": -1}'), "findings"),
        (_text(findings='{"P5": 1}'), "findings"),
        (_text(tier="4"), "tier"),
        (_text(reviewers='"core"'), "reviewers"),
        (_text(owner='"me"'), "owner"),
        (_text(head=""), "head is missing"),
        (_text(base='"main"'), "base must be the full 40-character merge base"),
        (_text(base=f'"{HEAD[:39]}"'), "base must be"),
        (_text(base=f'"{HEAD.upper()}"'), "base must be"),
        (_text(base=f'"{HEAD}\\n"'), "base must be"),
        (_text(base="null"), "base must be"),
        (_text(base="12"), "base must be"),
        (_text(owner='"me"'), "pr, head, tier, reviewers, verdict, findings, base"),
        (_text(findings='{"P2": 1}'), "P0, P1"),
        (_text(findings="{}"), "P0, P1"),
        (_text().replace('verdict: "safe"', 'verdict: "not safe"\nverdict: "safe"'), "twice"),
    ],
)
def test_a_malformed_report_is_an_error_never_a_verdict(text: str, message: str) -> None:
    """Every field is checked; a report that cannot be read never passes."""
    with pytest.raises(ReportError, match=message):
        parse_report(text)


def test_a_report_may_name_the_merge_base_the_council_read() -> None:
    """A report written before the key was required still reads: judge says why it fails."""
    assert _report(base="").base is None
    assert _report(base=f'"{OTHER}"').base == OTHER


@pytest.mark.parametrize(
    ("said", "now", "reason"),
    [
        (OTHER, OTHER, ""),
        (OTHER, HEAD, "the report judged against base bbbbbbb, not aaaaaaa: run a delta check"),
        (None, HEAD, NO_BASE),  # a report that names none is no verdict (decision 0034)
        (None, None, NO_BASE),
        (
            OTHER,
            None,  # --paths: no merge base to hold it to
            "--paths names no merge base, so the report's base bbbbbbb was not checked: "
            "run without --paths to judge it",
        ),
    ],
    ids=["same", "another", "report-names-none", "neither", "judge-given-none"],
)
def test_a_report_is_a_verdict_only_for_the_merge_base_it_names(
    said: str | None, now: str | None, reason: str
) -> None:
    """The files are those between the head and the merge base: another base, other files."""
    for verdict_said, state in (('"safe"', "success"), ('"not safe"', "failure")):
        report = _report(base=f'"{said}"' if said else "", verdict=verdict_said)
        verdict = judge(report, HEAD, PLAN, required=(1,), pr=12, base=now)
        if reason:
            assert (verdict.state, verdict.description) == ("pending", reason)
        else:
            assert verdict.state == state
            assert verdict.description.endswith(": P0 0, P1 0, P2 2, P3 1")
            assert "base not named" not in verdict.description


def test_no_report_ever_passes_or_fails_unless_its_base_is_the_change_s() -> None:
    """End state over random reports and judges: a council verdict needs the same base.

    Where the tier needs a council, success or failure comes only from a report that
    names a base equal to the change's known merge base; everything else is pending.
    """
    import random

    bases = [None, MB, OTHER]
    for seed in range(300):
        rng = random.Random(seed)
        said, now = rng.choice(bases), rng.choice(bases)
        report = _report(
            base=f'"{said}"' if said else "",
            verdict=rng.choice(['"safe"', '"not safe"']),
            head=f'"{rng.choice([HEAD, OTHER])}"',
            reviewers=rng.choice(['["core", "security"]', '["core"]']),
        )
        verdict = judge(report, HEAD, PLAN, required=(1,), pr=12, base=now)
        if verdict.state != "pending":
            assert said is not None and said == now, seed


def test_a_tier_that_needs_no_council_passes_whatever_the_report_s_base() -> None:
    """Locally a tier outside require_status is not required; --post still refuses it."""
    plan = Plan(tier=3, roles=(), reviewers={})
    verdict = judge(_report(base=""), HEAD, plan, required=(1,), base=None)
    assert (verdict.state, verdict.description) == (
        "success",
        "tier 3: council review not required",
    )


def test_a_report_on_another_head_says_so_before_its_base() -> None:
    report = _report(head=f'"{OTHER}"', base=f'"{OTHER}"')
    assert "not the head" in judge(report, HEAD, PLAN, required=(1,), base=HEAD).description


def test_plan_names_the_merge_base_and_report_holds_a_report_to_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """What ``plan`` prints is what ``base:`` records; after the branch is rebased it differs."""
    from devloop.council import main

    root = _repo(tmp_path)
    first = git(root, "rev-parse", "HEAD").strip()
    git(root, "checkout", "-q", "-b", "feature")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-am", "change")
    head = git(root, "rev-parse", "HEAD").strip()
    assert main(["plan", "--root", str(root), "--base", "main"]) == 0
    assert f"Merge base: {first} (the report's `base`)\n" in capsys.readouterr().out
    assert main(["plan", "--root", str(root), "--base", "main", "--paths", "src/app.py"]) == 0
    assert "Merge base" not in capsys.readouterr().out  # no comparison, no merge base
    report = tmp_path / "review-pr12.md"
    argv = ["report", "--root", str(root), "--report", str(report), "--base", "main"]
    report.write_text(_text(head=f'"{head}"', reviewers='["core"]', base=f'"{first}"'), "utf-8")
    assert main(argv) == 0
    assert f"Merge base: {first} (this change's)\n" in capsys.readouterr().out
    report.write_text(_text(head=f'"{head}"', reviewers='["core"]', base=f'"{head}"'), "utf-8")
    assert main(argv) == 1
    assert f"judged against base {head[:7]}, not {first[:7]}" in capsys.readouterr().out
    assert main([*argv, "--paths", "src/app.py"]) == 1  # nothing to hold it to: no verdict
    assert f"the report's base {head[:7]} was not checked" in capsys.readouterr().out
    report.write_text(_text(head=f'"{head}"', reviewers='["core"]', base=""), "utf-8")
    assert main(argv) == 1  # a report that names no base is no verdict here either
    assert "the report names no `base`, so it cannot be posted" in capsys.readouterr().out
    # With --head, the merge base is that commit's, not the checkout's.
    git(root, "checkout", "-q", "main")
    (root / "docs.md").write_text("d\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "main moves")
    report.write_text(_text(head=f'"{head}"', reviewers='["core"]', base=f'"{first}"'), "utf-8")
    capsys.readouterr()
    assert main([*argv, "--head", head]) == 0
    assert f"Merge base: {first} (this change's)\n" in capsys.readouterr().out


def _repo(tmp_path: Path) -> Path:
    """Return a git repository with a devloop.toml, a council and one commit."""
    root = tmp_path / "repo"
    (root / "devloop" / "council").mkdir(parents=True)
    (root / "devloop.toml").write_text(
        '[framework]\nversion = "0.6"\n\n[tiers]\n1 = ["src/*"]\n', encoding="utf-8"
    )
    (root / "devloop" / "council" / "architect.md").write_text(
        '---\nname: architect\ntitle: Architect\nsummoned_by: ["**"]\ntiers: [1, 2]\n'
        "reviewer: core\n---\nMandate: m\nChecks: c\nSeverity anchors: s\nProof methods: p\n",
        encoding="utf-8",
    )
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init")
    return root


def test_the_command_judges_a_report_on_this_checkout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``devloop council report`` judges the report against HEAD and exits by the verdict."""
    from devloop.council import main

    root = _repo(tmp_path)
    first = git(root, "rev-parse", "HEAD").strip()
    git(root, "checkout", "-q", "-b", "feature")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-am", "change")
    head = git(root, "rev-parse", "HEAD").strip()
    report = tmp_path / "review-pr12.md"
    text = _text(head=f'"{head}"', reviewers='["core"]', base=f'"{first}"')
    report.write_text(text, encoding="utf-8")
    argv = ["report", "--root", str(root), "--report", str(report), "--base", "main"]
    assert main(argv) == 0
    assert "success" in capsys.readouterr().out
    assert main([*argv, "--paths", "src/app.py"]) == 1  # --paths holds it to no base
    assert "pending: --paths names no merge base" in capsys.readouterr().out
    report.write_text(_text(reviewers='["core"]'), encoding="utf-8")  # a stale head
    assert main(argv) == 1
    assert "pending" in capsys.readouterr().out
    report.write_text("not a report\n", encoding="utf-8")
    assert main(argv) == 2


def test_head_judges_that_commit_s_change_not_the_checkout_s(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With --head, the changed files and the head are that commit's, short refs included."""
    from devloop.council import main

    root = _repo(tmp_path)
    git(root, "checkout", "-q", "-b", "feature")
    (root / "src" / "app.py").write_text("x = 2\n", encoding="utf-8")
    git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-am", "tier-1 change")
    tier1 = git(root, "rev-parse", "HEAD").strip()
    git(root, "checkout", "-q", "main")
    first = git(root, "rev-parse", "HEAD").strip()
    report = tmp_path / "review-pr12.md"
    text = _text(head=f'"{tier1}"', tier="2", reviewers='["core"]', base=f'"{first}"')
    report.write_text(text, encoding="utf-8")
    argv = ["report", "--root", str(root), "--report", str(report), "--base", "main"]
    assert main([*argv, "--head", tier1[:10]]) == 1
    assert "change is tier 1" in capsys.readouterr().out


def test_a_head_that_ends_in_a_line_break_is_refused() -> None:
    """``$`` matches before a final line break; the head is matched whole."""
    with pytest.raises(ReportError, match="head must be the full 40-character commit"):
        _report(head=f'"{HEAD}\\n"')
