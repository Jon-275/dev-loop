"""dev-loop's own council (decision 0007): who each kind of change summons.

These read the repository's own ``devloop.toml`` and role cards, so a card or a tier
glob that stops a reviewer being summoned fails here.
"""

from __future__ import annotations

import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from devloop.config import load_config
from devloop.council import load_cards, plan
from devloop.review.run import pr_tier

ROOT = Path(__file__).resolve().parents[1]
CONFIG = load_config(ROOT / "devloop.toml")
CARDS = load_cards(ROOT / CONFIG.council.roles_dir, CONFIG.council.roles_dir)
ALL_FIVE = ["claims", "core", "domain", "operations", "security"]


def _reviewers(path: str) -> tuple[int, list[str]]:
    """Return the tier of a change to ``path`` alone, and the reviewers it summons."""
    tier = pr_tier([path], CONFIG.tiers)
    return tier, list(plan(CARDS, [path], tier).reviewers)


def _tracked() -> list[str]:
    """Return the files git tracks in this repository."""
    done = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    return done.stdout.splitlines()


@pytest.mark.parametrize(
    "path",
    [
        "devloop/council/security.md",
        "docs/decisions/0007-council.md",
        "devloop.toml",
        ".github/workflows/gate.yml",
        "src/devloop/review/github.py",
        "src/devloop/sync.py",
        "src/devloop/skills/pr-workflow/SKILL.md",
        "src/devloop/council_status.py",
        "src/devloop/config.py",
        "src/devloop/config/values.py",
        "src/devloop/config/__init__.py",
    ],
)
def test_a_tier_1_change_summons_all_five_reviewers(path: str) -> None:
    assert _reviewers(path) == (1, ALL_FIVE)


def test_every_tracked_tier_1_file_summons_all_five_reviewers() -> None:
    """No tier-1 path is left without its domain role, or any always-present one."""
    globs = CONFIG.tiers[1]
    tier_one = [path for path in _tracked() if any(fnmatchcase(path, glob) for glob in globs)]
    assert len(tier_one) > 50
    short = {path: _reviewers(path)[1] for path in tier_one if _reviewers(path)[1] != ALL_FIVE}
    assert short == {}


@pytest.mark.parametrize("path", ["src/devloop/size.py", "tests/test_sync.py", "pyproject.toml"])
def test_a_tier_2_change_summons_core_and_security(path: str) -> None:
    """A change to tests alone is still read by both."""
    assert _reviewers(path) == (2, ["core", "security"])


@pytest.mark.parametrize("path", ["docs/review.md", "README.md"])
def test_a_documents_only_change_summons_no_one(path: str) -> None:
    assert _reviewers(path) == (3, [])


def test_the_council_fits_its_budget_and_requires_the_status_for_tier_1() -> None:
    assert CONFIG.council.require_status == (1,)
    assert CONFIG.council.max_reviewers == {1: 5, 2: 2}
