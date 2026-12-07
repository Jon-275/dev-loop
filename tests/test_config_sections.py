"""Every section of devloop.toml: the names it is read into, each default and each key.

These pin ``devloop.config`` as it is: the names other code imports, and each default
written out as a literal. A change to any of them is a change adopters see, so it is made
here on purpose, never by accident. What is refused is in ``test_config_refusals.py``.
"""

from __future__ import annotations

import inspect
from dataclasses import fields
from pathlib import Path

import pytest

import devloop.config
from devloop.config import (
    DEFAULT_SECTIONS,
    PR,
    Agents,
    Changelog,
    Checks,
    Config,
    ConfigError,
    Council,
    Docs,
    ExcludeBlock,
    Framework,
    Gate,
    GateCheck,
    GitHub,
    Labels,
    Lessons,
    Permissions,
    Review,
    Reviewer,
    Run,
    Skills,
    Verify,
    VerifyCommand,
    load_config,
    parse_config,
)

BASE = '[framework]\nversion = "0.1"\n'

#: What other code may import from ``devloop.config``, recorded from ``main`` at b75c721.
PUBLIC_NAMES = {
    "ACCEPTED_SEVERITIES",
    "BUILT_IN_REVIEWERS",
    "CONFIG_FILE",
    "DEFAULT_SECTIONS",
    "DEFAULT_SKILLS",
    "FORK_APPROVAL_POLICIES",
    "GATE_DOCUMENTS",
    "GATE_FRONT_PAGES",
    "MERGEABLE_TIERS",
    "MERGE_METHODS",
    "OTHER_STATUSES",
    "PR",
    "REVIEWED_FILES",
    "REVIEWER_KINDS",
    "SEVERITIES",
    "SKIP",
    "TIERS",
    "Agents",
    "Changelog",
    "Checks",
    "Config",
    "ConfigError",
    "Council",
    "Docs",
    "ExcludeBlock",
    "Framework",
    "Gate",
    "GateCheck",
    "GitHub",
    "Labels",
    "Lessons",
    "Permissions",
    "Review",
    "Reviewer",
    "Run",
    "Skills",
    "Verify",
    "VerifyCommand",
    "gate_light",
    "load_config",
    "parse_config",
}

SECTIONS = (
    "framework",
    "pr",
    "tiers",
    "review",
    "labels",
    "lessons",
    "agents",
    "skills",
    "council",
    "changelog",
    "docs",
    "gate",
    "github",
    "run",
    "verify",
    "checks",
)

#: The configuration of a project that sets only the version, every value written out.
DEFAULTS = Config(
    framework=Framework(version="0.1"),
    pr=PR(max_lines=800, exclude=(), exclude_blocks=(), large_label="large-pr-approved"),
    tiers={},
    review=Review(
        providers={},
        blocking_severities=("P1", "P2"),
        lenses_dir="devloop/lenses",
        files=(
            "*.py",
            "*.pyi",
            "*.toml",
            "*.yml",
            "*.yaml",
            "*.sh",
            "*.sql",
            "**/Dockerfile",
            "Dockerfile",
            "**/Dockerfile.*",
            "Dockerfile.*",
        ),
        high_effort=("*",),
        feedback="",
        lessons="",
        reviewers={},
        secret_scan=True,
        secret_allow=(),
        outside_max_chars=150_000,
        max_rounds=0,
    ),
    labels=Labels(prefixes=("accepted", "rejected"), wait_for=(), wait_for_checks=()),
    lessons=Lessons(
        seed="devloop/lessons_seed.json", doc="docs/lessons-learned.md", agents="AGENTS.md", repo=""
    ),
    agents=Agents(
        tools=("claude", "codex", "gemini", "antigravity", "cursor", "copilot"),
        skills_targets=(".claude/skills", ".agents/skills", ".github/skills"),
        commit_attribution=False,
    ),
    skills=Skills(
        include=(
            "address-review",
            "council-build",
            "council-design",
            "council-review",
            "decision-record",
            "devloop-setup",
            "lessons-intake",
            "pr-workflow",
            "python-package",
            "release",
            "review-locally",
            "session-start",
            "split-stack",
            "stateful-change",
            "testing-and-ci",
            "validate-model-change",
        ),
        project="devloop/skills",
    ),
    council=Council(
        roles_dir="devloop/council", max_reviewers={1: 5, 2: 2}, require_status=(1,), declined=()
    ),
    changelog=Changelog(
        dir="changes",
        file="CHANGELOG.md",
        sections={
            "breaking": "Breaking changes",
            "added": "Added",
            "changed": "Changed",
            "fixed": "Fixed",
            "security": "Security",
        },
        code=("src/*", ".github/*", "pyproject.toml"),
    ),
    docs=Docs(
        files=(
            "*.md",
            "docs/*.svg",
            "docs/*.png",
            "docs/*.jpg",
            "docs/*.jpeg",
            "docs/*.gif",
            "docs/*.webp",
        ),
        tests=("tests/*test_*.py",),
    ),
    gate=Gate(
        context="Merge gate",
        light=(
            "docs/**/*.md",
            "docs/**/*.svg",
            "docs/**/*.png",
            "docs/**/*.jpg",
            "docs/**/*.jpeg",
            "docs/**/*.gif",
            "docs/**/*.webp",
            "changes/*.md",
            "README.md",
            "CONTRIBUTING.md",
            "SUPPORT.md",
            "CODE_OF_CONDUCT.md",
        ),
        control=(),
        statuses=("Review labels",),
        checks=(),
        light_blocks=("Review labels",),
        trusted_bots=("dependabot[bot]",),
        max_light_files=100,
    ),
    github=GitHub(
        required_checks=(),
        required_checks_bound=True,
        require_pull_request=True,
        enforce_admins=True,
        allow_force_pushes=False,
        allow_deletions=False,
        conversation_resolution=True,
        code_owner_review="advice",
        default_token_read_only=True,
        sha_pinning_required=True,
        fork_pr_approval="all_external_contributors",
        secret_scanning=True,
        push_protection=True,
        private_vulnerability_reporting=True,
        delete_branch_on_merge=True,
        merge_methods=("merge",),
    ),
    run=Run(
        base="main",
        tool="claude",
        sessions=3,
        tokens=2_000_000,
        no_progress=2,
        run_sessions=10,
        session_minutes=60,
        idle_minutes=20,
        review_wait_minutes=60,
        poll_seconds=60,
        merge_tiers=(2, 3),
        gates=(),
        gate_minutes=20,
        allowed_tools=(
            "Read",
            "Edit",
            "Write",
            "Glob",
            "Grep",
            "Bash(git status:*)",
            "Bash(git diff:*)",
            "Bash(git log:*)",
            "Bash(git add:*)",
            "Bash(git commit:*)",
            "Bash(devloop status:*)",
            "Bash(devloop notes:*)",
            "Bash(devloop tasks:*)",
        ),
        max_turns=200,
        tier1="pr",
        confirm_tiers=(1, 2, 3),
    ),
    verify=Verify(commands=()),
)

#: A file that sets every key of every section to something other than its default.
EVERY_KEY = """
[framework]
version = "2.5"

[pr]
max_lines = 400
exclude = ["uv.lock"]
exclude_blocks = [{ path = "docs/./table.md", start = "<!-- a -->", end = "<!-- b -->" }]
large_label = "big"
test_paths = ["packages/*/tests/*"]

[tiers]
1 = ["src/billing/**"]
3 = ["docs/**"]

[review]
providers = { 1 = ["gemini", "mine"], 3 = [] }
blocking_severities = ["P0", "P1"]
lenses_dir = "team/./lenses"
files = ["*.py"]
high_effort = []
feedback = "data/feedback.json"
lessons = "data/lessons.json"
secret_scan = false
secret_allow = ["tests/fixtures/*"]
outside_max_chars = 0
max_rounds = 3

[review.reviewers.reflection]
model = "m-1"

[review.reviewers.mine]
kind = "anthropic"
model = "m-2"
base_url = "https://models.example/v1"
key = "MINE_API_KEY"
dimensions = { D1 = "Clarity" }
summary = "One line."

[labels]
prefixes = ["agreed", "declined"]
wait_for = ["Mine review"]
wait_for_checks = ["Outside Review"]

[lessons]
seed = "team/seed.json"
doc = "docs/lessons.md"
agents = "docs/AGENTS.md"
repo = "octo/app"

[agents]
tools = ["codex", "claude"]
skills_targets = [".agents/./skills"]
commit_attribution = true

[agents.permissions]
commands = ["git status"]
writable = ["src/./x"]

[skills]
include = []
project = "team/skills"

[council]
roles_dir = "team/council"
max_reviewers = { 1 = 3, 3 = 0 }
require_status = [1, 2]
declined = ["ml"]

[changelog]
dir = "news"
file = "docs/CHANGES.md"
sections = { added = "New" }
code = ["packages/*"]

[docs]
files = ["*.rst"]
tests = []

[gate]
context = "May merge"
light = ["guide/**"]
control = ["tools/**"]
statuses = ["Mine review"]
checks = [
  { name = "Outside Review", app = 4242 },
  { name = "base / Base check run", app = 15368, workflow = "base.yml", title = "Base" },
]
light_blocks = []
trusted_bots = []
max_light_files = 5
full_workflow = "pr-full-checks.yml"
base_check = true

[github]
required_checks = ["check"]
required_checks_bound = false
require_pull_request = "skip"
enforce_admins = false
allow_force_pushes = true
allow_deletions = true
conversation_resolution = false
code_owner_review = true
default_token_read_only = false
sha_pinning_required = false
fork_pr_approval = "first_time_contributors"
secret_scanning = false
push_protection = false
private_vulnerability_reporting = false
delete_branch_on_merge = false
merge_methods = ["squash", "rebase"]

[run]
base = "trunk"
tool = "claude"
sessions = 5
tokens = 500000
no_progress = 3
run_sessions = 4
session_minutes = 30
idle_minutes = 5
review_wait_minutes = 20
poll_seconds = 30
merge_tiers = [3]
gates = ["make lint"]
gate_minutes = 10
allowed_tools = ["Read"]
max_turns = 50
tier1 = "hold"
confirm_tiers = []

[verify]
commands = [{ name = "tests", run = ["pytest", "-q"], slow = true, timeout = 60 }]
[checks]
sources = ["lib", "./more"]
tests = ["t/*_test.py"]
test_paths = ["t"]
full = ["data/**"]
always = ["t/slow_test.py"]
"""

EVERY_KEY_READ = Config(
    framework=Framework(version="2.5"),
    pr=PR(
        max_lines=400,
        exclude=("uv.lock",),
        exclude_blocks=(ExcludeBlock("docs/table.md", "<!-- a -->", "<!-- b -->"),),
        large_label="big",
        test_paths=("packages/*/tests/*",),
    ),
    tiers={1: ("src/billing/**",), 3: ("docs/**",)},
    review=Review(
        providers={1: ("gemini", "mine"), 3: ()},
        blocking_severities=("P0", "P1"),
        lenses_dir="team/lenses",
        files=("*.py",),
        high_effort=(),
        feedback="data/feedback.json",
        lessons="data/lessons.json",
        reviewers={
            "reflection": Reviewer(kind="openai", model="m-1"),
            "mine": Reviewer(
                kind="anthropic",
                model="m-2",
                base_url="https://models.example/v1",
                key="MINE_API_KEY",
                dimensions={"D1": "Clarity"},
                summary="One line.",
            ),
        },
        secret_scan=False,
        secret_allow=("tests/fixtures/*",),
        outside_max_chars=0,
        max_rounds=3,
    ),
    labels=Labels(
        prefixes=("agreed", "declined"),
        wait_for=("Mine review",),
        wait_for_checks=("Outside Review",),
    ),
    lessons=Lessons(
        seed="team/seed.json", doc="docs/lessons.md", agents="docs/AGENTS.md", repo="octo/app"
    ),
    agents=Agents(
        tools=("codex", "claude"),
        skills_targets=(".agents/skills",),
        commit_attribution=True,
        permissions=Permissions(commands=(("git", "status"),), writable=("src/x",)),
    ),
    skills=Skills(include=(), project="team/skills"),
    council=Council(
        roles_dir="team/council",
        max_reviewers={1: 3, 3: 0},
        require_status=(1, 2),
        declined=("ml",),
    ),
    changelog=Changelog(
        dir="news", file="docs/CHANGES.md", sections={"added": "New"}, code=("packages/*",)
    ),
    docs=Docs(files=("*.rst",), tests=()),
    gate=Gate(
        context="May merge",
        light=("guide/**",),
        control=("tools/**",),
        statuses=("Mine review",),
        checks=(
            GateCheck("Outside Review", 4242),
            GateCheck("base / Base check run", 15368, "base.yml", "Base"),
        ),
        light_blocks=(),
        trusted_bots=(),
        max_light_files=5,
        full_workflow="pr-full-checks.yml",
        base_check=True,
    ),
    github=GitHub(
        required_checks=("check",),
        required_checks_bound=False,
        require_pull_request="skip",
        enforce_admins=False,
        allow_force_pushes=True,
        allow_deletions=True,
        conversation_resolution=False,
        code_owner_review=True,
        default_token_read_only=False,
        sha_pinning_required=False,
        fork_pr_approval="first_time_contributors",
        secret_scanning=False,
        push_protection=False,
        private_vulnerability_reporting=False,
        delete_branch_on_merge=False,
        merge_methods=("squash", "rebase"),
    ),
    run=Run(
        base="trunk",
        tool="claude",
        sessions=5,
        tokens=500_000,
        no_progress=3,
        run_sessions=4,
        session_minutes=30,
        idle_minutes=5,
        review_wait_minutes=20,
        poll_seconds=30,
        merge_tiers=(3,),
        gates=("make lint",),
        gate_minutes=10,
        allowed_tools=("Read",),
        max_turns=50,
        tier1="hold",
        confirm_tiers=(),
    ),
    verify=Verify(commands=(VerifyCommand("tests", ("pytest", "-q"), slow=True, timeout=60),)),
    checks=Checks(
        sources=("lib", "more"),
        tests=("t/*_test.py",),
        test_paths=("t",),
        full=("data/**",),
        always=("t/slow_test.py",),
    ),
)


def test_the_names_other_code_imports_are_the_recorded_ones() -> None:
    """Each recorded name is there, and nothing else is defined to be imported.

    A name counts when it is a constant, or a class or function made in ``devloop.config``;
    ``TOOLS`` is ``devloop.tools``' own and was only ever read here. ``__all__`` is the
    same list, each name once: it is what the type checker lets other modules import.
    """
    module = devloop.config
    assert {name for name in PUBLIC_NAMES if not hasattr(module, name)} == set()
    made = {
        name
        for name, value in vars(module).items()
        if not name.startswith("_")
        and not inspect.ismodule(value)
        and (
            name.isupper()
            if not (inspect.isclass(value) or inspect.isfunction(value))
            else value.__module__.split(".")[:2] == ["devloop", "config"]
        )
    }
    assert made - {"TOOLS"} == PUBLIC_NAMES
    assert sorted(module.__all__) == sorted(PUBLIC_NAMES)


def test_the_error_is_a_value_error() -> None:
    """Callers that catch ``ValueError`` (the benchmark's checks) still catch it."""
    assert issubclass(ConfigError, ValueError)


@pytest.mark.parametrize("section", [f.name for f in fields(Config)])
def test_a_project_that_sets_only_the_version_gets_these_defaults(section: str) -> None:
    """Section by section, so a changed default names the section it is in."""
    assert getattr(parse_config(BASE), section) == getattr(DEFAULTS, section)
    assert getattr(Config.default("0.1"), section) == getattr(DEFAULTS, section)


def test_the_sections_are_the_sixteen() -> None:
    """``Config`` has one field per section, in the order the file documents them."""
    assert tuple(f.name for f in fields(Config)) == SECTIONS


@pytest.mark.parametrize("section", SECTIONS)
def test_every_key_of_a_section_is_read(section: str) -> None:
    """Paths come back normalised (``team/./lenses``); a built-in reviewer gets its kind."""
    assert getattr(parse_config(EVERY_KEY), section) == getattr(EVERY_KEY_READ, section)


def test_every_key_differs_from_its_default() -> None:
    """So the test above cannot pass by reading a default in place of the file."""
    assert DEFAULTS.checks is None and EVERY_KEY_READ.checks is not None  # absent: today's rules
    default_checks = Checks(sources=())
    for section in (name for name in SECTIONS if name not in ("framework", "tiers")):
        read, default = getattr(EVERY_KEY_READ, section), getattr(DEFAULTS, section)
        default = default_checks if section == "checks" else default
        same = [f.name for f in fields(read) if getattr(read, f.name) == getattr(default, f.name)]
        # run.tool has one value it may take while devloop knows one agent CLI.
        assert same == ([] if section != "run" else ["tool"]), section


def test_a_github_setting_can_be_skipped() -> None:
    """``"skip"`` is read as itself for a switch, a list and the two named settings."""
    github = parse_config(
        BASE + '[github]\nrequired_checks = "skip"\nmerge_methods = "skip"\n'
        'code_owner_review = "skip"\nfork_pr_approval = "skip"\nsecret_scanning = "skip"\n'
    ).github
    assert (github.required_checks, github.merge_methods) == ("skip", "skip")
    assert (github.code_owner_review, github.fork_pr_approval) == ("skip", "skip")
    assert github.secret_scanning == "skip" and github.push_protection is True


def test_one_load_cannot_change_the_defaults_of_the_next() -> None:
    """A loaded table is the caller's own copy, never the shared default."""
    first = parse_config(BASE)
    first.changelog.sections["extra"] = "Extra"
    first.council.max_reviewers[3] = 9
    assert "extra" not in DEFAULT_SECTIONS
    assert parse_config(BASE) == DEFAULTS


def test_a_file_on_disk_is_read_the_same_way(tmp_path: Path) -> None:
    path = tmp_path / "devloop.toml"
    path.write_text(EVERY_KEY, encoding="utf-8")
    assert load_config(path) == EVERY_KEY_READ


def test_the_run_tools_are_ones_a_session_can_start() -> None:
    """Every tool the loop may start is one a session can start; the loop starts only Claude."""
    from devloop import session
    from devloop.config.run import TOOLS

    assert set(TOOLS) <= set(session.TOOLS)
    assert TOOLS == ("claude",)


def test_a_cli_a_session_can_start_but_the_loop_cannot_is_refused() -> None:
    """A Gemini session can run a benchmark, but the loop refuses gemini as run.tool."""
    from devloop import session

    assert "gemini" in session.TOOLS
    with pytest.raises(ConfigError, match="run.tool 'gemini' is not one of claude"):
        parse_config(BASE + '[run]\ntool = "gemini"\n')


@pytest.mark.parametrize(
    "path",
    [
        "src/devloop/run/machine.py",
        "src/devloop/session.py",
        "src/devloop/task_verify.py",
        "src/devloop/git.py",  # ref_ok accepts run.base
    ],
)
def test_the_loop_s_own_code_is_tier_1_here_and_summons_the_harness_role(path: str) -> None:
    """The loop must never merge a change to its own rules (decision 0017)."""
    from devloop import council
    from devloop.review.run import pr_tier

    root = Path(__file__).resolve().parents[1]
    config = load_config(root / "devloop.toml")
    assert pr_tier([path], config.tiers) == 1
    cards = council.load_cards(root / config.council.roles_dir)
    assert "agent-harness" in {card.name for card in council.plan(cards, [path], 1).roles}


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ("[checks]\n", "checks.sources is required"),
        ("[checks]\nsources = []\n", "checks.sources may not be empty"),
        ('[checks]\nsources = ["/abs"]\n', "relative path"),
        ('[checks]\nsources = ["src"]\ntests = []\n', "checks.tests may not be empty"),
        ('[checks]\nsources = ["src"]\ntest_paths = []\n', "checks.test_paths may not be empty"),
        ('[checks]\nsources = ["src"]\nfull = ["../x"]\n', "relative path"),
        ('[checks]\nsources = ["src"]\ntiers = 1\n', "unknown key checks.tiers"),
    ],
)
def test_a_checks_table_that_would_select_from_nothing_is_refused(table: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(BASE + table)


@pytest.mark.parametrize("value", ['"../x.yml"', '"x"', '"a b.yml"', "3"])
def test_a_full_workflow_that_is_not_a_workflow_file_is_refused(value: str) -> None:
    with pytest.raises(ConfigError, match="gate.full_workflow"):
        parse_config(BASE + f"[gate]\nfull_workflow = {value}\n")


def test_the_gate_cannot_be_named_full_checks() -> None:
    with pytest.raises(ConfigError, match="another devloop job posts"):
        parse_config(BASE + '[gate]\ncontext = "Full checks"\n')


@pytest.mark.parametrize(
    "tables",
    [
        '[gate]\nstatuses = ["Review labels", "Full checks"]\n',
        '[gate]\nchecks = [{ name = "full checks", app = 1 }]\n',
        # Review labels waits for what wait_for names, and the gate waits for Review labels.
        '[labels]\nwait_for = ["Full checks"]\n[gate]\nstatuses = ["Review labels"]\n',
    ],
)
def test_the_gate_cannot_wait_for_the_full_run_it_starts_itself(tables: str) -> None:
    """It starts the run once all else passed: a Full checks prerequisite would never pass."""
    with pytest.raises(ConfigError, match="the gate starts that run itself"):
        parse_config(BASE + tables + 'full_workflow = "pr-full-checks.yml"\n')
    # With no full_workflow some other job posts it, so waiting for it is allowed.
    assert parse_config(BASE + tables).gate.full_workflow == ""


def test_tier1_merge_lets_merge_tiers_name_tier_1_and_defaults_to_every_tier() -> None:
    assert parse_config(BASE + '[run]\ntier1 = "merge"\n').run.merge_tiers == (1, 2, 3)
    read = parse_config(BASE + '[run]\ntier1 = "merge"\nmerge_tiers = [1]\n').run
    assert read.merge_tiers == (1,) and read.unconfirmed() == ()
    read = parse_config(BASE + "[run]\nmerge_tiers = [3]\nconfirm_tiers = [1, 2]\n").run
    assert read.unconfirmed() == (3,) and Run().unconfirmed() == ()
