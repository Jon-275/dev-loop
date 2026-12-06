"""``[checks]``: which tests a pull request's push runs, read from the module import graph.

Not to be confused with ``[tiers]``, the council's risk tiers. With no ``[checks]`` table,
``devloop changes`` answers documents only, or everything; a file the merge gate's
built-in rules call a control file is never a document either way.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.values import ConfigError, _rel_path, _strs, _table

#: The keys ``[checks]`` accepts.
CHECKS_KEYS = {"sources", "tests", "test_paths", "full", "always"}


@dataclass(frozen=True)
class Checks:
    """``[checks]``: where the code and the tests are, and what always runs everything.

    ``sources`` are the folders that hold the project's packages (``src``), and
    ``test_paths`` the folders the tests import helpers from (pytest's ``pythonpath``).
    ``tests`` matches the test files. A change to a path ``full`` matches runs every
    test, on top of the built-in list (which configuration cannot shorten); a test file
    ``always`` matches runs on every push that runs any test.
    """

    sources: tuple[str, ...]
    tests: tuple[str, ...] = (
        "tests/test_*.py",
        "tests/**/test_*.py",
        "tests/*_test.py",
        "tests/**/*_test.py",
    )
    test_paths: tuple[str, ...] = ("tests",)
    full: tuple[str, ...] = ()
    always: tuple[str, ...] = ()


def _checks(data: Mapping[str, Any]) -> Checks | None:
    """Return ``[checks]``, or ``None`` when the table is absent (today's behaviour)."""
    if "checks" not in data:
        return None
    table = _table(data, "checks", CHECKS_KEYS)
    if "sources" not in table:
        raise ConfigError("checks.sources is required: the folders that hold the packages")
    default = Checks(sources=())

    def paths(key: str, given: tuple[str, ...]) -> tuple[str, ...]:
        """Return the list at ``key``, each a relative path inside the project."""
        found = _strs(table, f"checks.{key}", key, given)
        return tuple(_rel_path(value, f"checks.{key}") for value in found)

    sources = paths("sources", ())
    if not sources:
        raise ConfigError("checks.sources may not be empty")
    tests = paths("tests", default.tests)
    if not tests:
        raise ConfigError("checks.tests may not be empty")
    test_paths = paths("test_paths", default.test_paths)
    if not test_paths:
        raise ConfigError(
            "checks.test_paths may not be empty: the tests' helpers would have no edges"
        )
    return Checks(
        sources=sources,
        tests=tests,
        test_paths=test_paths,
        full=paths("full", default.full),
        always=paths("always", default.always),
    )
