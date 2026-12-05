"""The ``devloop.toml`` schema: load, validate and default every section.

The file is the only place a project differs from the framework. Validation is strict:
unknown sections and keys are errors, so a typo never silently falls back to a default.

Other code imports from ``devloop.config`` only: the names in ``__all__``. Each section's
dataclasses, constants and checks are in the module of its name in this folder, and
``values`` holds the checks they share; ``parse_config`` here puts them in order.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from devloop.config.agents import Agents, _targets, _tools
from devloop.config.changelog import DEFAULT_SECTIONS, Changelog, _changelog
from devloop.config.checks import Checks, _checks
from devloop.config.council import Council, _require_status
from devloop.config.docs import Docs
from devloop.config.framework import Framework
from devloop.config.gate import (
    _GATE_KEYS,
    GATE_DOCUMENTS,
    GATE_FRONT_PAGES,
    OTHER_STATUSES,
    Gate,
    GateCheck,
    _gate,
    gate_light,
)
from devloop.config.github import FORK_APPROVAL_POLICIES, MERGE_METHODS, SKIP, GitHub, _github
from devloop.config.labels import Labels, _prefixes
from devloop.config.lessons import Lessons, _lessons
from devloop.config.permissions import Permissions, _permissions
from devloop.config.pr import PR, ExcludeBlock, _blocks, _test_paths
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
from devloop.config.run import _RUN_KEYS, MERGEABLE_TIERS, Run, _run
from devloop.config.skills import DEFAULT_SKILLS, Skills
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
from devloop.config.verify import Verify, VerifyCommand, _verify

__all__ = [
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
]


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
    run: Run = field(default_factory=Run)
    verify: Verify = field(default_factory=Verify)
    checks: Checks | None = None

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
        "run",
        "verify",
        "checks",
    }
    for name in data:
        if name not in sections:
            raise ConfigError(f"unknown section [{name}] in {CONFIG_FILE}")
    fw = _table(data, "framework", {"version"})
    if "version" not in fw:
        raise ConfigError("framework.version is required")
    pr = _table(data, "pr", {"max_lines", "exclude", "exclude_blocks", "large_label", "test_paths"})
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
    agents = _table(
        data, "agents", {"tools", "skills_targets", "commit_attribution", "permissions"}
    )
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
            test_paths=_test_paths(pr["test_paths"]) if "test_paths" in pr else d_pr.test_paths,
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
            permissions=_permissions(agents.get("permissions")),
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
        run=_run(_table(data, "run", set(_RUN_KEYS))),
        verify=_verify(_table(data, "verify", {"commands"})),
        checks=_checks(data),
    )
