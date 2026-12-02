"""Tests for the council's drift warnings (devloop.council.warnings, plan section 7.5).

A warning names a risk the council may not cover: a signal (a dependency or a file)
that calls for a library pack no card covers, or a decision no role enforces. Warnings
never fail ``doctor --check``; a pack the owner declined is listed in council.declined.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from devloop import __version__
from devloop.config import load_config
from devloop.council import warnings
from devloop.doctor import diagnose

#: The installed minor version, so doctor never sees a version mismatch.
MINOR = ".".join(__version__.split(".")[:2])
CARD = (
    '---\nname: {name}\ntitle: T\nsummoned_by: ["**"]\ntiers: [1]\nreviewer: r\n---\n'
    "Mandate: m\nChecks: c\nSeverity anchors: s\nProof methods: p\n{extra}"
)


def _project(tmp_path: Path, files: dict[str, str], council: str = "") -> Path:
    """Write a project with an architect card, ``files`` and a ``[council]`` table."""
    root = tmp_path / "p"
    files = {
        "devloop.toml": f'[framework]\nversion = "{MINOR}"\n\n[council]\n{council}\n',
        "devloop/council/architect.md": CARD.format(name="architect", extra=""),
        **files,
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _warnings(root: Path) -> list[str]:
    """Return the project's council warnings."""
    return warnings(root, load_config(root / "devloop.toml"))


@pytest.mark.parametrize(
    ("files", "pack", "evidence"),
    [
        (
            {"pyproject.toml": '[project]\nname = "x"\ndependencies = ["stripe>=9"]\n'},
            "payments",
            "stripe",
        ),
        ({"requirements-dev.txt": "torch==2.5  # models\n"}, "ml-statistics", "torch"),
        (
            {"web/package.json": json.dumps({"dependencies": {"react": "19"}})},
            "frontend-ux",
            "react",
        ),
        (
            {"pyproject.toml": '[dependency-groups]\nai = ["anthropic[vertex]"]\n'},
            "llm-apps",
            "anthropic",
        ),
        ({"infra/main.tf": 'resource "x" "y" {}\n'}, "infrastructure", "infra/main.tf"),
        ({"app/migrations/0001.sql": "create table t ();\n"}, "data-engineering", "migrations"),
        ({"requirements/base.txt": "stripe\n"}, "payments", "requirements/base.txt"),
    ],
)
def test_a_signal_no_role_covers_is_named_with_its_evidence(
    tmp_path: Path, files: dict[str, str], pack: str, evidence: str
) -> None:
    """The warning names the pack, the evidence and how to act on it."""
    found = [w for w in _warnings(_project(tmp_path, files)) if pack in w]
    assert len(found) == 1
    assert evidence in found[0] and f"devloop council add {pack}" in found[0]


def test_a_covered_or_declined_pack_is_not_a_warning(tmp_path: Path) -> None:
    """A card named after the pack, or the owner's decline, settles the signal."""
    deps = '[project]\nname = "x"\ndependencies = ["stripe", "torch"]\n'
    root = _project(
        tmp_path,
        {
            "pyproject.toml": deps,
            "devloop/council/payments.md": CARD.format(name="payments", extra=""),
        },
        council='declined = ["ml-statistics"]',
    )
    assert _warnings(root) == []


def test_a_decision_no_role_enforces_is_named(tmp_path: Path) -> None:
    """Every decision file is checked; README is not a decision."""
    root = _project(
        tmp_path,
        {
            "docs/decisions/README.md": "# Decisions\n",
            "docs/decisions/0001-money.md": "# Money\n",
            "docs/decisions/0002-loop.md": "# Loop\n",
            "devloop/council/editor.md": CARD.format(
                name="editor", extra="Decisions enforced: docs/decisions/0001-money.md\n"
            ),
        },
    )
    assert _warnings(root) == [
        "docs/decisions/0002-loop.md is enforced by no role; name it in a card's "
        "Decisions enforced if a review should check it"
    ]


def test_an_unknown_declined_pack_is_named(tmp_path: Path) -> None:
    """A typo in council.declined would hide nothing, so it is said."""
    root = _project(tmp_path, {}, council='declined = ["payment"]')
    assert _warnings(root) == ["council.declined names payment, which is not a library pack"]


CALLER = """name: Council
on:
  pull_request_target:
    types: [{types}]
jobs:
  council:
    uses: {uses}
"""
SHARED = "Jon-275/dev-loop/.github/workflows/council.yml@v0.14.0"
OTHER_EVENT = "  pull_request_review:\n    types: [submitted, edited, dismissed]\n"
PUSHES = "opened, synchronize, reopened, ready_for_review"


@pytest.mark.parametrize(
    ("text", "warned"),
    [
        (CALLER.format(types=PUSHES, uses=SHARED), True),
        (CALLER.format(types=f"{PUSHES}, edited", uses=SHARED), False),
        (CALLER.format(types=PUSHES, uses="./.github/workflows/council.yml"), True),
        (CALLER.format(types=PUSHES, uses=f'"{SHARED}"'), True),
        (CALLER.format(types=PUSHES, uses=f"\n      {SHARED}"), True),
        (CALLER.format(types=PUSHES, uses=SHARED) + f"  again:\n    uses: {SHARED}\n", True),
        (CALLER.format(types=f"{PUSHES}  # not edited", uses=SHARED), True),
        ("on: pull_request_target\njobs:\n  c:\n    uses: " + SHARED + "\n", True),
        (CALLER.format(types=PUSHES, uses="o/r/.github/workflows/review.yml@v1"), False),
        (CALLER.format(types=PUSHES, uses="o/r/.github/workflows/my-council.yml@v1"), False),
        (CALLER.format(types=PUSHES, uses="o/r/.github/workflows/council.yml.old@v1"), False),
        (f"# uses: {SHARED}\n" + CALLER.format(types=PUSHES, uses="o/r/.github/x.yml@v1"), False),
        (CALLER.format(types=PUSHES, uses=SHARED).replace("jobs:", OTHER_EVENT + "jobs:"), True),
        (CALLER.format(types=PUSHES, uses=SHARED) + "    name: not on edited titles\n", True),
        (CALLER.format(types=PUSHES, uses=SHARED).replace(
            "  council:\n    uses: " + SHARED, "  council: {uses: " + SHARED + "}"), True),
        (CALLER.format(types=PUSHES, uses=SHARED).replace(
            f"types: [{PUSHES}]", "types:\n      - opened\n      - edited"), False),
        ("run-name: on pull_request_target\n" + CALLER.format(
            types=f"{PUSHES}, edited", uses=SHARED), False),
        ("run-name: pull_request_target edited\n" + CALLER.format(types=PUSHES, uses=SHARED), True),
        (CALLER.format(types=PUSHES, uses=SHARED).replace(
            "jobs:", "    paths: ['docs/edited/**']\njobs:"), True),
        (CALLER.format(types=PUSHES, uses=SHARED).replace(
            "    types:", "    branches: [edited]\n    types:"), True),
        (CALLER.format(types=PUSHES, uses=SHARED).replace(
            f"types: [{PUSHES}]", "types:\n      - opened\n    paths:\n      - edited/**"), True),
    ],
    ids=[
        "no-edited", "edited", "local-call", "quoted", "path-on-the-next-line", "called-twice",
        "edited-in-a-comment", "default-types",
        "another-workflow", "another-name", "a-longer-name", "call-in-a-comment",
        "edited-under-another-event", "edited-in-a-job-name", "job-on-one-line", "types-as-a-list",
        "event-in-the-name-with-edited", "event-and-edited-in-the-name-only",
        "edited-in-a-path-filter", "edited-in-a-branch-filter-above", "list-then-a-filter",
    ],
)  # fmt: skip
def test_a_caller_of_the_council_workflow_without_edited_is_named(
    tmp_path: Path, text: str, warned: bool
) -> None:
    """With no run on a change of base, a verdict for the old base stands until a push."""
    council = "require_status = [1]"
    root = _project(tmp_path, {".github/workflows/council-status.yaml": text}, council=council)
    found = [w for w in _warnings(root) if "edited" in w]
    assert found == warned * [
        ".github/workflows/council-status.yaml calls council.yml without the `edited` "
        "event: no run starts when a pull request's base changes, so a verdict judged "
        "against the old base stands until the next push. Add `edited` to its "
        "pull_request_target types (docs/council.md)"
    ]


BASE_CALL = "Jon-275/dev-loop/.github/workflows/base.yml@v0.14.0"
ALL_SEVEN = "opened, synchronize, reopened, ready_for_review, edited, labeled, unlabeled"


@pytest.mark.parametrize(
    ("types", "missing"),
    [
        (ALL_SEVEN, ""),
        (PUSHES, "edited, labeled, unlabeled"),
        (ALL_SEVEN.replace("unlabeled", "closed"), "unlabeled"),  # "labeled" is not it
        (ALL_SEVEN.replace(", edited", ""), "edited"),
        (ALL_SEVEN.replace(", labeled", ""), "labeled"),  # "unlabeled" is not it either
    ],
    ids=["all", "pushes-only", "no-unlabeled", "no-edited", "no-labeled"],
)
def test_a_caller_of_the_base_workflow_is_told_each_event_it_leaves_out(
    tmp_path: Path, types: str, missing: str
) -> None:
    """Each event says what a check ran against; one that starts no run is a base not judged."""
    text = CALLER.format(types=types, uses=BASE_CALL) + '    with: {devloop: "x"}\n'
    off = "require_status = []"  # the council's own switch does not turn this warning off
    root = _project(tmp_path, {".github/workflows/base-status.yml": text}, council=off)
    # A project's own base.yml is not devloop's, even beside a call that is devloop's.
    theirs = CALLER.format(types=PUSHES, uses="acme/ci/.github/workflows/base.yml@v3")
    theirs += f'  devloop:\n    name: "devloop: council"\n    uses: {SHARED}\n'
    theirs += '    with: {devloop: "x"}\n'
    (root / ".github" / "workflows" / "theirs.yml").write_text(theirs, encoding="utf-8")
    quoted = text.replace("{devloop:", '{"devloop":').replace("  council:", "  base:")
    (root / ".github" / "workflows" / "base-status.yml").write_text(quoted, encoding="utf-8")
    assert _warnings(root) == bool(missing) * [
        f".github/workflows/base-status.yml calls base.yml without the event(s) {missing}: "
        "a check that runs on an event the Base check does not see is a base it never "
        "judges. List all seven pull_request_target types (docs/base-check.md)"
    ]
    (root / "devloop" / "council" / "architect.md").unlink()  # it needs no role card
    assert len(_warnings(root)) == bool(missing)
    # Every calling job is judged: devloop's, second in a file whose first call is not.
    theirs += f"  second:\n    uses: {BASE_CALL}\n    with:\n      devloop: x\n"
    (root / ".github" / "workflows" / "theirs.yml").write_text(theirs, encoding="utf-8")
    assert sum("theirs.yml calls base.yml" in said for said in _warnings(root)) == 1


def test_a_workflow_that_cannot_be_read_is_passed_over(tmp_path: Path) -> None:
    """It is not judged, and it does not stop the caller beside it from being named."""
    text = CALLER.format(types=PUSHES, uses=SHARED)
    root = _project(tmp_path, {".github/workflows/z.yml": text}, council="require_status = [1]")
    (root / ".github" / "workflows" / "a.yml").write_bytes(b"uses: x/council.yml\xff\n")
    assert [w.split(" ")[0] for w in _warnings(root) if "edited" in w] == [
        ".github/workflows/z.yml"
    ]


def test_a_caller_is_not_judged_where_no_tier_needs_a_council(tmp_path: Path) -> None:
    text = CALLER.format(types=PUSHES, uses=SHARED)
    root = _project(tmp_path, {".github/workflows/c.yml": text}, council="require_status = []")
    assert _warnings(root) == []
    (root / "devloop" / "council" / "architect.md").unlink()  # needs no card to be said
    (root / "devloop.toml").write_text(
        f'[framework]\nversion = "{MINOR}"\n\n[council]\nrequire_status = [1]\n', "utf-8"
    )
    assert len(_warnings(root)) == 1


def test_a_project_without_a_council_gets_no_warnings(tmp_path: Path) -> None:
    """No role cards, no council to drift from."""
    root = _project(tmp_path, {"pyproject.toml": '[project]\ndependencies = ["stripe"]\n'})
    (root / "devloop" / "council" / "architect.md").unlink()
    assert _warnings(root) == []


def test_warnings_never_fail_doctor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``doctor --check`` prints the warnings but judges only problems."""
    from devloop.cli import main
    from devloop.sync import apply

    root = _project(tmp_path, {"pyproject.toml": '[project]\ndependencies = ["stripe"]\n'})
    apply(root, load_config(root / "devloop.toml"))
    assert diagnose(root) == []
    assert main(["doctor", "--root", str(root), "--check"]) == 0
    out = capsys.readouterr().out
    assert "warning: signal: stripe" in out and "healthy" in out


def test_a_project_doctor_cannot_read_gets_no_warnings_only_its_problem(tmp_path: Path) -> None:
    """Without devloop.toml, doctor reports the problem rather than stopping on a warning."""
    from devloop.cli import main

    assert warnings(tmp_path) == []
    assert main(["doctor", "--root", str(tmp_path)]) == 0


def test_upgrade_notes_under_a_migrations_folder_are_not_a_data_signal(tmp_path: Path) -> None:
    """Only migration code calls for data engineering, not docs that share the name."""
    root = _project(tmp_path, {"docs/migrations/v2.md": "# Upgrading\n"})
    assert _warnings(root) == []


def test_a_decision_named_with_a_leading_dot_slash_counts(tmp_path: Path) -> None:
    """The same path written two ways is one decision."""
    root = _project(
        tmp_path,
        {
            "docs/decisions/0001-money.md": "# Money\n",
            "devloop/council/editor.md": CARD.format(
                name="editor", extra="Decisions enforced: ./docs/decisions/0001-money.md\n"
            ),
        },
    )
    assert _warnings(root) == []


GATE_BASE = '[framework]\nversion = "0.1"\n'


@pytest.mark.parametrize(
    "text",
    [
        '[gate]\nstatuses = ["Review labels", "Council review"]\n',
        '[gate]\nstatuses = ["Review labels", "council review "]\n',
        '[labels]\nwait_for = ["Gemini review", "Council review"]\n',  # the gate's default
    ],
    ids=["named", "another-spelling", "through-wait-for"],
)
def test_a_gate_told_to_wait_for_the_council_s_status_loads_and_is_warned_about(
    tmp_path: Path, text: str
) -> None:
    """It worked for pull requests that need no council, so it still loads: no upgrade breaks.

    The warning names both keys the name can come from, and needs no role card.
    """
    (tmp_path / "devloop.toml").write_text(GATE_BASE + text, encoding="utf-8")
    config = load_config(tmp_path / "devloop.toml")
    [warning] = warnings(tmp_path, config)
    assert "gate.statuses names" in warning and "labels.wait_for" in warning
    assert "Set gate.statuses without it" in warning
    # A role card that cannot be read is its own problem; it does not hide this warning.
    (tmp_path / "devloop/council").mkdir(parents=True)
    (tmp_path / "devloop/council/broken.md").write_text("no frontmatter\n", encoding="utf-8")
    assert warnings(tmp_path, config) == [warning]
    assert "never passes a pull request that needs the council" in warning
    assert "tier 1" in warning


def test_a_gate_that_does_not_wait_for_the_council_is_not_warned_about(tmp_path: Path) -> None:
    """Nor is one that only lists it in ``light_blocks``, where it never held anything."""
    text = GATE_BASE + '[gate]\nlight_blocks = ["Council review"]\n'
    (tmp_path / "devloop.toml").write_text(text, encoding="utf-8")
    assert warnings(tmp_path, load_config(tmp_path / "devloop.toml")) == []


@pytest.mark.parametrize(
    "text",
    [
        '[gate]\nstatuses = ["Review labels", "Council review"]\n[council]\nrequire_status = []\n',
        '[labels]\nwait_for = ["Council review"]\n[gate]\nstatuses = ["Review labels"]\n',
    ],
    ids=["no-tier-needs-the-council", "only-the-labels-check-waits-for-it"],
)
def test_a_gate_the_council_s_status_can_never_hold_is_not_warned_about(
    tmp_path: Path, text: str
) -> None:
    (tmp_path / "devloop.toml").write_text(GATE_BASE + text, encoding="utf-8")
    assert warnings(tmp_path, load_config(tmp_path / "devloop.toml")) == []


def test_the_warning_s_status_name_is_the_one_the_council_posts() -> None:
    from devloop.council import COUNCIL_STATUS
    from devloop.council_status import CONTEXT

    assert CONTEXT.casefold() == COUNCIL_STATUS
