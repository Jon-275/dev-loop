"""The ``devloop.toml`` schema: load, validate and default every section.

The file is the only place a project differs from the framework. Validation is strict:
unknown sections and keys are errors, so a typo never silently falls back to a default.

Other code imports from ``devloop.config`` only: the names in ``__all__``. The sections'
own modules are in the ``config`` folder beside this file.
"""

from __future__ import annotations

#: The folder the sections' modules are in. While they move there one pull request at a
#: time, this line lets ``devloop.config.<section>`` be imported though this is a module;
#: it goes when what is left here becomes the folder's ``__init__``.
__path__ = [__file__.removesuffix(".py")]

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from devloop.config.framework import Framework
from devloop.config.pr import PR, ExcludeBlock, _blocks
from devloop.config.review import (
    ACCEPTED_SEVERITIES,
    BUILT_IN_REVIEWERS,
    REVIEWED_FILES,
    REVIEWER_KINDS,
    SEVERITIES,
    Review,
    Reviewer,
    _reviewers,
    _severities,
)
from devloop.config.tiers import TIERS, _tier_map, _tiers
from devloop.config.values import (
    CONFIG_FILE,
    ConfigError,
    _bool,
    _non_empty,
    _non_negative_int,
    _optional_path,
    _pos_int,
    _rel_path,
    _str,
    _strs,
    _strs_value,
    _table,
)
from devloop.tools import TOOLS

__all__ = [
    "ACCEPTED_SEVERITIES",
    "BUILT_IN_REVIEWERS",
    "CONFIG_FILE",
    "DEFAULT_SECTIONS",
    "DEFAULT_SKILLS",
    "FORK_APPROVAL_POLICIES",
    "GATE_DOCUMENTS",
    "GATE_FRONT_PAGES",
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
    "Review",
    "Reviewer",
    "Skills",
    "gate_light",
    "load_config",
    "parse_config",
]

_LABEL = re.compile(r"^[a-z][a-z0-9-]*$")


@dataclass(frozen=True)
class Labels:
    """``[labels]``: the label words a reply starts with, and the reviews to wait for.

    ``devloop labels`` stays pending until every commit status in ``wait_for`` and every
    check run in ``wait_for_checks`` has finished on the head.
    """

    prefixes: tuple[str, ...] = ("accepted", "rejected")
    wait_for: tuple[str, ...] = ()
    wait_for_checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Lessons:
    """``[lessons]``: the bug-class seed, the generated lessons page and where rules go.

    ``devloop lessons`` counts accepted findings (``review.feedback``) into the seeded
    classes, writes ``doc``, the top rules between the ``lessons:start`` and
    ``lessons:end`` markers of ``agents``, and the reviewers' patterns (``review.lessons``).
    ``repo`` (``owner/name``) makes PR numbers links; empty leaves them plain.
    """

    seed: str = "devloop/lessons_seed.json"
    doc: str = "docs/lessons-learned.md"
    agents: str = "AGENTS.md"
    repo: str = ""


@dataclass(frozen=True)
class Agents:
    """``[agents]``: the coding agents in use and where rendered skills go."""

    tools: tuple[str, ...] = ("claude", "codex", "gemini", "antigravity", "cursor", "copilot")
    skills_targets: tuple[str, ...] = (".claude/skills", ".agents/skills", ".github/skills")
    commit_attribution: bool = False


#: The framework skills a new project renders: every skill devloop ships.
DEFAULT_SKILLS: tuple[str, ...] = (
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
    "split-stack",
    "stateful-change",
    "testing-and-ci",
    "validate-model-change",
)


@dataclass(frozen=True)
class Skills:
    """``[skills]``: framework skills to render, and the project's own skills folder."""

    include: tuple[str, ...] = DEFAULT_SKILLS
    project: str = "devloop/skills"


@dataclass(frozen=True)
class Council:
    """``[council]``: where role cards live, reviewer budget per tier, required status."""

    roles_dir: str = "devloop/council"
    max_reviewers: dict[int, int] = field(default_factory=lambda: {1: 5, 2: 2})
    require_status: tuple[int, ...] = (1,)
    #: Library packs the owner chose not to add; their signals are not warned about.
    declined: tuple[str, ...] = ()


DEFAULT_SECTIONS = {
    "breaking": "Breaking changes",
    "added": "Added",
    "changed": "Changed",
    "fixed": "Fixed",
    "security": "Security",
}


@dataclass(frozen=True)
class Changelog:
    """``[changelog]``: fragment folder, changelog file, sections, and paths needing an entry."""

    dir: str = "changes"
    file: str = "CHANGELOG.md"
    sections: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_SECTIONS))
    code: tuple[str, ...] = ("src/*", ".github/*", "pyproject.toml")


@dataclass(frozen=True)
class Docs:
    """``[docs]``: which files are documentation, and which tests read documents.

    A pull request that changes only documentation skips the code checks but still runs
    the test files matching ``tests`` that mention a ``.md`` file.
    """

    files: tuple[str, ...] = (
        "*.md",
        "docs/*.svg",
        "docs/*.png",
        "docs/*.jpg",
        "docs/*.jpeg",
        "docs/*.gif",
        "docs/*.webp",
    )
    tests: tuple[str, ...] = ("tests/*test_*.py",)


#: What a file under ``docs/`` may end with to be a document for the merge gate.
GATE_DOCUMENTS = ("md", "svg", "png", "jpg", "jpeg", "gif", "webp")
#: Front pages at the root that are documents for the merge gate.
GATE_FRONT_PAGES = ("README.md", "CONTRIBUTING.md", "SUPPORT.md", "CODE_OF_CONDUCT.md")


def gate_light(changelog_dir: str = "changes") -> tuple[str, ...]:
    """Return the gate's default documents: docs, changelog fragments and the front pages."""
    docs = tuple(f"docs/**/*.{kind}" for kind in GATE_DOCUMENTS)
    return (*docs, f"{changelog_dir}/*.md", *GATE_FRONT_PAGES)


@dataclass(frozen=True)
class GateCheck:
    """One check run the merge gate needs: its name, and the id of the app that makes it."""

    name: str
    app: int


@dataclass(frozen=True)
class Gate:
    """``[gate]``: the one merge status, its two lanes and the reviews the strict lane needs.

    In ``light`` and ``control`` globs ``*`` stays inside one folder and ``**`` crosses
    folders. ``control`` adds to the built-in control files; it cannot remove one.
    """

    context: str = "Merge gate"
    light: tuple[str, ...] = gate_light()
    control: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ("Review labels",)
    checks: tuple[GateCheck, ...] = ()
    light_blocks: tuple[str, ...] = ("Review labels",)
    trusted_bots: tuple[str, ...] = ("dependabot[bot]",)
    max_light_files: int = 100


#: The value that tells ``devloop doctor --repo`` not to judge a ``[github]`` setting.
SKIP = "skip"
#: GitHub's names for who needs approval before a fork's workflows run.
FORK_APPROVAL_POLICIES = (
    "first_time_contributors_new_to_github",
    "first_time_contributors",
    "all_external_contributors",
)
#: The ways a pull request can be merged, as ``github.merge_methods`` names them.
MERGE_METHODS = ("merge", "squash", "rebase")


@dataclass(frozen=True)
class GitHub:
    """``[github]``: the repository settings ``devloop doctor --repo`` expects to find.

    The defaults are the baseline of ``docs/github-settings.md``, so a project lists only
    what it does differently on purpose. Any key may be ``"skip"``: it is then not judged.
    ``required_checks`` empty means the project has not said which checks it requires, so
    that setting is reported as not judged.
    """

    required_checks: tuple[str, ...] | str = ()
    required_checks_bound: bool | str = True
    require_pull_request: bool | str = True
    enforce_admins: bool | str = True
    allow_force_pushes: bool | str = False
    allow_deletions: bool | str = False
    conversation_resolution: bool | str = True
    #: true: required; false: not required; "advice": CODEOWNERS is advice, not required.
    code_owner_review: bool | str = "advice"
    default_token_read_only: bool | str = True
    sha_pinning_required: bool | str = True
    fork_pr_approval: str = "all_external_contributors"
    secret_scanning: bool | str = True
    push_protection: bool | str = True
    private_vulnerability_reporting: bool | str = True
    delete_branch_on_merge: bool | str = True
    merge_methods: tuple[str, ...] | str = ("merge",)


@dataclass(frozen=True)
class Config:
    """A validated ``devloop.toml``."""

    framework: Framework
    pr: PR = field(default_factory=PR)
    tiers: dict[int, tuple[str, ...]] = field(default_factory=dict)
    review: Review = field(default_factory=Review)
    labels: Labels = field(default_factory=Labels)
    lessons: Lessons = field(default_factory=Lessons)
    agents: Agents = field(default_factory=Agents)
    skills: Skills = field(default_factory=Skills)
    council: Council = field(default_factory=Council)
    changelog: Changelog = field(default_factory=Changelog)
    docs: Docs = field(default_factory=Docs)
    gate: Gate = field(default_factory=Gate)
    github: GitHub = field(default_factory=GitHub)

    @classmethod
    def default(cls, version: str) -> Config:
        """Return the configuration a project gets when it sets only the version."""
        return cls(framework=Framework(version=version))


def load_config(path: Path) -> Config:
    """Read and validate the config file at ``path``."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"{path} not found: run `devloop init`") from exc
    return parse_config(text)


def parse_config(text: str) -> Config:
    """Parse and validate the TOML ``text`` of a ``devloop.toml``."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{CONFIG_FILE} is not valid TOML: {exc}") from exc
    sections = {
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
    }
    for name in data:
        if name not in sections:
            raise ConfigError(f"unknown section [{name}] in {CONFIG_FILE}")
    fw = _table(data, "framework", {"version"})
    if "version" not in fw:
        raise ConfigError("framework.version is required")
    pr = _table(data, "pr", {"max_lines", "exclude", "exclude_blocks", "large_label"})
    review = _table(
        data,
        "review",
        {
            "providers",
            "blocking_severities",
            "lenses_dir",
            "files",
            "high_effort",
            "feedback",
            "lessons",
            "reviewers",
            "secret_scan",
            "secret_allow",
            "outside_max_chars",
            "max_rounds",
        },
    )
    labels = _table(data, "labels", {"prefixes", "wait_for", "wait_for_checks"})
    lessons = _table(data, "lessons", {"seed", "doc", "agents", "repo"})
    agents = _table(data, "agents", {"tools", "skills_targets", "commit_attribution"})
    skills = _table(data, "skills", {"include", "project"})
    council = _table(data, "council", {"roles_dir", "max_reviewers", "require_status", "declined"})
    log = _table(data, "changelog", {"dir", "file", "sections", "code"})
    docs = _table(data, "docs", {"files", "tests"})
    d_pr, d_rev, d_lab, d_ag, d_sk, d_co = PR(), Review(), Labels(), Agents(), Skills(), Council()
    changelog = _changelog(log)
    reviewers = _reviewers(_table(review, "reviewers", None))
    wait_for = _strs(labels, "labels.wait_for", "wait_for", d_lab.wait_for)
    return Config(
        framework=Framework(version=_str(fw, "framework.version", "version", "")),
        pr=PR(
            max_lines=_pos_int(pr.get("max_lines", d_pr.max_lines), "pr.max_lines"),
            exclude=_strs(pr, "pr.exclude", "exclude", d_pr.exclude),
            exclude_blocks=_blocks(pr.get("exclude_blocks", [])),
            large_label=_str(pr, "pr.large_label", "large_label", d_pr.large_label),
        ),
        tiers=_tiers(_table(data, "tiers", None)),
        review=Review(
            providers=_tier_map(review.get("providers", {}), "review.providers", _strs_value),
            blocking_severities=_severities(review, d_rev.blocking_severities),
            lenses_dir=_rel_path(
                _str(review, "review.lenses_dir", "lenses_dir", d_rev.lenses_dir),
                "review.lenses_dir",
            ),
            files=_non_empty(review, "review.files", "files", d_rev.files),
            high_effort=_strs(review, "review.high_effort", "high_effort", d_rev.high_effort),
            feedback=_optional_path(review, "review.feedback", "feedback"),
            lessons=_optional_path(review, "review.lessons", "lessons"),
            reviewers=reviewers,
            secret_scan=_bool(review.get("secret_scan", d_rev.secret_scan), "review.secret_scan"),
            secret_allow=_strs(review, "review.secret_allow", "secret_allow", d_rev.secret_allow),
            outside_max_chars=_non_negative_int(
                review.get("outside_max_chars", d_rev.outside_max_chars),
                "review.outside_max_chars",
            ),
            max_rounds=_non_negative_int(
                review.get("max_rounds", d_rev.max_rounds), "review.max_rounds"
            ),
        ),
        labels=Labels(
            prefixes=_prefixes(labels, d_lab.prefixes),
            wait_for=wait_for,
            wait_for_checks=_strs(
                labels, "labels.wait_for_checks", "wait_for_checks", d_lab.wait_for_checks
            ),
        ),
        lessons=_lessons(lessons),
        agents=Agents(
            tools=_tools(agents, d_ag.tools),
            skills_targets=_targets(agents, d_ag),
            commit_attribution=_bool(
                agents.get("commit_attribution", d_ag.commit_attribution),
                "agents.commit_attribution",
            ),
        ),
        skills=Skills(
            include=_strs(skills, "skills.include", "include", d_sk.include),
            project=_rel_path(
                _str(skills, "skills.project", "project", d_sk.project), "skills.project"
            ),
        ),
        council=Council(
            roles_dir=_rel_path(
                _str(council, "council.roles_dir", "roles_dir", d_co.roles_dir), "council.roles_dir"
            ),
            max_reviewers=_tier_map(
                council.get("max_reviewers", d_co.max_reviewers),
                "council.max_reviewers",
                _non_negative_int,
            ),
            require_status=_require_status(council, d_co.require_status),
            declined=_strs(council, "council.declined", "declined", d_co.declined),
        ),
        changelog=changelog,
        docs=Docs(
            files=_strs(docs, "docs.files", "files", Docs().files),
            tests=_strs(docs, "docs.tests", "tests", Docs().tests),
        ),
        gate=_gate(_table(data, "gate", _GATE_KEYS), changelog.dir, wait_for, reviewers),
        github=_github(_table(data, "github", {f.name for f in fields(GitHub)})),
    )


def _prefixes(table: Mapping[str, Any], default: tuple[str, ...]) -> tuple[str, ...]:
    """Validate ``labels.prefixes``: lower-case words, written without the colon."""
    values = _strs(table, "labels.prefixes", "prefixes", default)
    for value in values:
        if not _LABEL.fullmatch(value):
            raise ConfigError(f"labels.prefixes: {value!r} must be a lower-case word, no colon")
    return values


def _tools(table: Mapping[str, Any], default: tuple[str, ...]) -> tuple[str, ...]:
    """Validate ``agents.tools`` against the supported tools, each named once."""
    values = _strs(table, "agents.tools", "tools", default)
    for value in values:
        if value not in TOOLS:
            raise ConfigError(f"agents.tools: unknown tool {value!r}; known: {sorted(TOOLS)}")
    if len(set(values)) != len(values):
        raise ConfigError("agents.tools: a tool is listed twice")
    return values


def _targets(table: Mapping[str, Any], default: Agents) -> tuple[str, ...]:
    """Validate ``agents.skills_targets``: at least one folder, each inside the project."""
    values = _strs(table, "agents.skills_targets", "skills_targets", default.skills_targets)
    if not values:
        raise ConfigError("agents.skills_targets must name at least one folder")
    return tuple(_rel_path(v, "agents.skills_targets") for v in values)


def _require_status(table: Mapping[str, Any], default: tuple[int, ...]) -> tuple[int, ...]:
    """Validate ``council.require_status``: a list of tier numbers."""
    value = table.get("require_status", list(default))
    if not isinstance(value, list) or not all(
        isinstance(v, int) and not isinstance(v, bool) and v in TIERS for v in value
    ):
        raise ConfigError("council.require_status must be a list of tiers (1, 2 or 3)")
    return tuple(value)


def _changelog(table: Mapping[str, Any]) -> Changelog:
    """Validate ``[changelog]``; a section key is the ``<section>`` in a fragment's name."""
    d = Changelog()
    sections = table.get("sections", d.sections)
    if not isinstance(sections, dict) or not sections:
        raise ConfigError("changelog.sections must be a table of name = heading")
    for key, heading in sections.items():
        if not re.fullmatch(r"[a-z]+", key) or not isinstance(heading, str) or not heading:
            raise ConfigError(f"changelog.sections.{key}: a lower-case name and a heading")
    return Changelog(
        dir=_rel_path(_str(table, "changelog.dir", "dir", d.dir), "changelog.dir"),
        file=_rel_path(_str(table, "changelog.file", "file", d.file), "changelog.file"),
        sections=dict(sections),
        code=_strs(table, "changelog.code", "code", d.code),
    )


def _lessons(table: Mapping[str, Any]) -> Lessons:
    """Validate ``[lessons]``: three paths inside the project and an optional ``owner/name``."""
    d = Lessons()
    repo = table.get("repo", "")
    if not isinstance(repo, str) or (repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo)):
        raise ConfigError("lessons.repo must be owner/name")
    return Lessons(
        seed=_rel_path(_str(table, "lessons.seed", "seed", d.seed), "lessons.seed"),
        doc=_rel_path(_str(table, "lessons.doc", "doc", d.doc), "lessons.doc"),
        agents=_rel_path(_str(table, "lessons.agents", "agents", d.agents), "lessons.agents"),
        repo=repo,
    )


_GATE_KEYS = {
    "context",
    "light",
    "control",
    "statuses",
    "checks",
    "light_blocks",
    "trusted_bots",
    "max_light_files",
}


def _globs(table: Mapping[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Return the gate's path globs at ``key``: each a relative path inside the project."""
    values = _strs(table, f"gate.{key}", key, default)
    for value in values:
        if value.startswith("/") or "\\" in value or ".." in value.split("/"):
            raise ConfigError(f"gate.{key}: {value!r} must be a relative path inside the project")
    return values


def _gate_checks(value: object) -> tuple[GateCheck, ...]:
    """Validate ``gate.checks``: a list of ``{ name, app }`` tables, ``app`` an app's id."""
    where = "gate.checks"
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list of {{ name, app }} tables")
    checks = []
    for i, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"name", "app"}:
            raise ConfigError(f"{where}[{i}] must have exactly name and app")
        name = _str(item, f"{where}[{i}].name", "name", "")
        checks.append(GateCheck(name, _pos_int(item["app"], f"{where}[{i}].app")))
    return tuple(checks)


#: Statuses other devloop jobs post, whatever the configuration.
OTHER_STATUSES = ("Review labels", "Council review", "Base check")


def _gate(
    table: Mapping[str, Any],
    changelog_dir: str,
    wait_for: tuple[str, ...],
    reviewers: Mapping[str, Reviewer],
) -> Gate:
    """Validate ``[gate]``.

    ``light`` defaults to the documents with the configured changelog folder, and
    ``statuses`` to the reviews ``labels.wait_for`` names plus ``Review labels``. The
    strict lane must need something, every signal has its own name, and the gate never
    waits for its own status. Its status has a name no other devloop job posts (the
    labels check, the council, a reviewer or a ``labels.wait_for`` status): that job
    would write its own result under the gate's name.
    """
    d = Gate()
    context = _str(table, "gate.context", "context", d.context)
    if not context.isprintable() or len(context) > 100:
        raise ConfigError("gate.context must be one line of at most 100 characters")
    derived = tuple(dict.fromkeys((*wait_for, *d.statuses)))
    statuses = _strs(table, "gate.statuses", "statuses", derived)
    checks = _gate_checks(table.get("checks", []))
    light_blocks = _strs(table, "gate.light_blocks", "light_blocks", d.light_blocks)
    needed = [*statuses, *(check.name for check in checks)]
    if not needed:
        raise ConfigError("gate.statuses and gate.checks are both empty: the strict lane needs one")
    if len(set(needed)) != len(needed):
        raise ConfigError("gate.statuses and gate.checks name a status or a check twice")
    if context in (*needed, *light_blocks):
        raise ConfigError(f"gate.context {context!r}: the gate cannot wait for its own status")
    reviews = [f"{name.capitalize()} review" for name in (*BUILT_IN_REVIEWERS, *reviewers)]
    if context.casefold() in {name.casefold() for name in (*OTHER_STATUSES, *wait_for, *reviews)}:
        raise ConfigError(f"gate.context {context!r} is a status another devloop job posts")
    return Gate(
        context=context,
        light=_globs(table, "light", gate_light(changelog_dir)),
        control=_globs(table, "control", d.control),
        statuses=statuses,
        checks=checks,
        light_blocks=light_blocks,
        trusted_bots=_strs(table, "gate.trusted_bots", "trusted_bots", d.trusted_bots),
        max_light_files=_pos_int(
            table.get("max_light_files", d.max_light_files), "gate.max_light_files"
        ),
    )


def _switch(table: Mapping[str, Any], key: str, default: bool | str) -> bool | str:
    """Return the ``[github]`` setting at ``key``: true, false or ``"skip"``."""
    value = table.get(key, default)
    if isinstance(value, bool):
        return value
    if value == SKIP:
        return SKIP
    raise ConfigError(f'github.{key} must be true, false or "{SKIP}"')


def _names(
    table: Mapping[str, Any], key: str, default: tuple[str, ...] | str
) -> tuple[str, ...] | str:
    """Return the ``[github]`` list at ``key``, each name once, or ``"skip"``."""
    if table.get(key, default) == SKIP:
        return SKIP
    values = _strs(table, f"github.{key}", key, tuple(default))
    if len(set(values)) != len(values):
        raise ConfigError(f"github.{key} names a check twice")
    return values


def _github(table: Mapping[str, Any]) -> GitHub:
    """Validate ``[github]``: each setting is its expected value or ``"skip"``."""
    d = GitHub()
    owner = table.get("code_owner_review", d.code_owner_review)
    if not isinstance(owner, bool) and owner not in ("advice", SKIP):
        raise ConfigError(f'github.code_owner_review must be true, false, "advice" or "{SKIP}"')
    approval = table.get("fork_pr_approval", d.fork_pr_approval)
    if not isinstance(approval, str) or approval not in (*FORK_APPROVAL_POLICIES, SKIP):
        raise ConfigError(
            f'github.fork_pr_approval must be one of {FORK_APPROVAL_POLICIES} or "{SKIP}"'
        )
    methods = table.get("merge_methods", list(d.merge_methods))
    if methods != SKIP and (
        not isinstance(methods, list)
        or not methods
        or not all(isinstance(m, str) and m in MERGE_METHODS for m in methods)
        or len(set(methods)) != len(methods)
    ):
        raise ConfigError(
            f'github.merge_methods must be a list of {MERGE_METHODS}, each once, or "{SKIP}"'
        )
    switches = {
        key: _switch(table, key, getattr(d, key))
        for key in (
            "required_checks_bound",
            "require_pull_request",
            "enforce_admins",
            "allow_force_pushes",
            "allow_deletions",
            "conversation_resolution",
            "default_token_read_only",
            "sha_pinning_required",
            "secret_scanning",
            "push_protection",
            "private_vulnerability_reporting",
            "delete_branch_on_merge",
        )
    }
    return GitHub(
        required_checks=_names(table, "required_checks", d.required_checks),
        code_owner_review=owner,
        fork_pr_approval=approval,
        merge_methods=SKIP if methods == SKIP else tuple(methods),
        **switches,
    )
