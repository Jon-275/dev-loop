"""Tests for ``[agents.permissions]`` in ``devloop.toml``."""

import pytest

from devloop.config import ConfigError, Permissions, parse_config

HEAD = '[framework]\nversion = "0.14"\n'


def _perms(body: str) -> Permissions | None:
    """Parse a devloop.toml whose permissions section holds ``body``."""
    return parse_config(f"{HEAD}\n[agents.permissions]\n{body}").agents.permissions


def test_the_section_is_opt_in() -> None:
    assert parse_config(HEAD).agents.permissions is None


def test_an_empty_section_allows_nothing_and_turns_the_network_off() -> None:
    assert _perms("") == Permissions(commands=(), network=False, writable=(".",), tools=())


def test_a_full_section_is_read() -> None:
    perms = _perms(
        'commands = ["git status", ".venv/bin/ruff check", "uv run pytest"]\n'
        'network = true\nwritable = ["src", "tests"]\ntools = ["mcp__docs__search"]\n'
    )
    assert perms == Permissions(
        commands=(("git", "status"), (".venv/bin/ruff", "check"), ("uv", "run", "pytest")),
        network=True,
        writable=("src", "tests"),
        tools=("mcp__docs__search",),
    )


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("color = 1", "unknown key agents.permissions.color"),
        ('commands = "git"', "list of non-empty strings"),
        ('commands = [""]', "list of non-empty strings"),
        ('commands = ["git  status"]', "single spaces"),
        ('commands = ["git status;rm"]', "no other shell character"),
        ('commands = ["git $(id)"]', "no other shell character"),
        ('commands = ["git *"]', "no other shell character"),
        ('commands = ["git a*"]', "no other shell character"),
        ('commands = ["~/bin/x"]', "no other shell character"),
        ('commands = ["=git"]', "no other shell character"),
        ('commands = ["git", "git"]', "listed twice"),
        ('commands = ["sudo git"]', "runs other text"),
        ('commands = ["bash"]', "runs other text"),
        ('commands = ["env git"]', "runs other text"),
        ('commands = ["timeout 5 git"]', "runs other text"),
        ('commands = ["xargs"]', "runs other text"),
        ('commands = ["arch -arm64 git"]', "runs other text"),
        ('commands = ["xcrun clang"]', "runs other text"),
        ('commands = ["busybox sh"]', "runs other text"),
        ('commands = ["unshare git"]', "runs other text"),
        ('commands = ["/usr/bin/env"]', "runs other text"),
        ('commands = ["."]', "runs other text"),
        ('commands = ["./."]', "runs other text"),
        ('commands = [". ./x"]', "runs other text"),
        ('commands = [". src/build.sh"]', "runs other text"),
        ('commands = ["./env rm"]', "runs other text"),
        ('commands = ["/bin/bash"]', "runs other text"),
        ('commands = [".venv/bin/nohup"]', "runs other text"),
        ('commands = ["cd"]', "runs other text"),
        ('commands = ["-c x"]', "runs other text"),
        ('network = "off"', "true or false"),
        ('writable = ["/etc"]', "inside the project"),
        ('writable = ["../x"]', "inside the project"),
        ('tools = ["Bash"]', "judges itself"),
        ('tools = ["bash"]', "judges itself"),
        ('tools = ["WRITE"]', "judges itself"),
        ('tools = ["mcp__*"]', "exact name"),
    ],
)
def test_invalid_permissions_are_refused(body: str, reason: str) -> None:
    with pytest.raises(ConfigError, match=None) as caught:
        _perms(body)
    assert reason in str(caught.value), str(caught.value)


def test_the_section_must_be_a_table() -> None:
    with pytest.raises(ConfigError, match="must be a table"):
        parse_config(f'{HEAD}\n[agents]\npermissions = "all"\n')
