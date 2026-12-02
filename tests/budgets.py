"""Budgets for tests: the real numbers, with waits that return at once."""

from __future__ import annotations

from collections.abc import Callable

from devloop.review.github import Budget, job_reads


def quiet(sleep: Callable[[float], None] = lambda _: None) -> Budget:
    """Return a short job's budget whose waits go to ``sleep`` (by default nowhere)."""
    return job_reads(sleep=sleep)


def work(sleep: Callable[[float], None] = lambda _: None) -> Budget:
    """Return a short job's budget for a call made outside a command's own object."""
    return quiet(sleep)


def reads(sleep: Callable[[float], None] = lambda _: None) -> Budget:
    """Return the review's and the feedback loop's budget, waits going to ``sleep``."""
    return Budget(sleep=sleep)
