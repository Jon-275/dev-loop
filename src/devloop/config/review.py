"""``[review]``: the model reviewers, what they read and what blocks a merge."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from devloop.config.values import CONFIG_FILE, ConfigError, _str, _strs

SEVERITIES = ("P1", "P2", "P3")
#: Severities ``review.blocking_severities`` accepts: P0, from configs written for 0.2,
#: is accepted and matches no finding.
ACCEPTED_SEVERITIES = ("P0", *SEVERITIES)
#: The kinds of model API a reviewer can use.
REVIEWER_KINDS = ("gemini", "openai", "anthropic")
#: Reviewers devloop knows by name, with their kind; any other name must set ``kind``.
BUILT_IN_REVIEWERS = {
    "gemini": "gemini",
    "reflection": "openai",
    "anthropic": "anthropic",
}
#: The file types a reviewer reads by default: code, and the configuration that ships it.
REVIEWED_FILES = (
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
)
_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


@dataclass(frozen=True)
class Reviewer:
    """``[review.reviewers.NAME]``: one model reviewer's API, model, key and dimensions.

    Every field may be left empty: a built-in reviewer fills it in. ``base_url`` comes from
    the trusted checkout's config, never the pull request's, so a key goes only there.
    """

    kind: str = ""
    model: str = ""
    base_url: str = ""
    key: str = ""
    dimensions: dict[str, str] = field(default_factory=dict)
    #: The prompt's instruction for the reply's ``summary`` field ("" for the default).
    summary: str = ""


@dataclass(frozen=True)
class Review:
    """``[review]``: who reviews each tier, what blocks a merge, and what is reviewed.

    ``high_effort`` globs pick the pull requests a model reviews at high effort; ``feedback``
    and ``lessons`` are files the review prompt learns from (empty: none).
    """

    providers: dict[int, tuple[str, ...]] = field(default_factory=dict)
    blocking_severities: tuple[str, ...] = ("P1", "P2")
    lenses_dir: str = "devloop/lenses"
    files: tuple[str, ...] = REVIEWED_FILES
    high_effort: tuple[str, ...] = ("*",)
    feedback: str = ""
    lessons: str = ""
    reviewers: dict[str, Reviewer] = field(default_factory=dict)
    #: Refuse to send a diff or a file that holds a likely secret.
    secret_scan: bool = True
    #: Globs of files the secret scan skips.
    secret_allow: tuple[str, ...] = ()
    #: The most characters an approved outside pull request may send; 0 is no limit.
    outside_max_chars: int = 150_000
    #: The most reviews one reviewer gives one pull request; 0 is no cap.
    max_rounds: int = 0


def _reviewers(table: Mapping[str, Any]) -> dict[str, Reviewer]:
    """Validate ``[review.reviewers.NAME]`` tables; an unknown name must set ``kind``."""
    reviewers: dict[str, Reviewer] = {}
    for name, entry in table.items():
        where = f"review.reviewers.{name}"
        if not _NAME.fullmatch(name):
            raise ConfigError(f"{where}: a reviewer name is a lower-case word")
        if not isinstance(entry, dict):
            raise ConfigError(f"[{where}] must be a table")
        for key in entry:
            if key not in {"kind", "model", "base_url", "key", "dimensions", "summary"}:
                raise ConfigError(f"unknown key {where}.{key} in {CONFIG_FILE}")
        kind = _str(entry, f"{where}.kind", "kind", BUILT_IN_REVIEWERS.get(name, "-"))
        if kind not in REVIEWER_KINDS:
            raise ConfigError(f"{where}.kind must be one of {REVIEWER_KINDS}")
        model = _str(entry, f"{where}.model", "model", "-") if "model" in entry else ""
        url = _str(entry, f"{where}.base_url", "base_url", "-") if "base_url" in entry else ""
        if url and not url.startswith("https://"):
            raise ConfigError(f"{where}.base_url must be an https:// URL")
        key = _str(entry, f"{where}.key", "key", "-") if "key" in entry else ""
        if key and not _ENV_NAME.fullmatch(key):
            raise ConfigError(f"{where}.key must name an environment variable (A_KEY)")
        dims = entry.get("dimensions", {})
        if not isinstance(dims, dict) or not all(
            isinstance(v, str) and v and re.fullmatch(r"[A-Za-z0-9]+", k) for k, v in dims.items()
        ):
            raise ConfigError(f"{where}.dimensions must be a table of TAG = name")
        summary = _str(entry, f"{where}.summary", "summary", "-") if "summary" in entry else ""
        reviewers[name] = Reviewer(kind, model, url, key, dict(dims), summary)
    return reviewers


def _severities(table: Mapping[str, Any], default: tuple[str, ...]) -> tuple[str, ...]:
    """Validate ``review.blocking_severities`` against P1 to P3."""
    values = _strs(table, "review.blocking_severities", "blocking_severities", default)
    for value in values:
        if value not in ACCEPTED_SEVERITIES:
            raise ConfigError(
                f"review.blocking_severities: {value!r} is not one of {ACCEPTED_SEVERITIES}"
            )
    return values
