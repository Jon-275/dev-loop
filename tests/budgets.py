"""Budgets for tests: the real numbers, with waits that return at once."""

from __future__ import annotations

from collections.abc import Callable

from devloop.github_client import Budget, JobBudget, job_budget


def quiet(sleep: Callable[[float], None] = lambda _: None) -> JobBudget:
    """Return a short job's budgets whose waits go to ``sleep`` (by default nowhere)."""
    return job_budget(sleep=sleep)


def work(sleep: Callable[[float], None] = lambda _: None) -> Budget:
    """Return a short job's budget for its work alone, waits going to ``sleep``."""
    return quiet(sleep).work


def reads(sleep: Callable[[float], None] = lambda _: None) -> Budget:
    """Return the review's and the feedback loop's budget, waits going to ``sleep``."""
    return Budget(sleep=sleep)
