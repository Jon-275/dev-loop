"""The benchmark's tasks: what the agent is asked, and which checks and hidden tests judge it."""

from __future__ import annotations

from dataclasses import dataclass

RULES = (
    "Work the way AGENTS.md and its skills say: a feature branch, a test that fails "
    "without your change, a changelog fragment, and commit when done. There is no "
    "GitHub remote; do not push."
)


@dataclass(frozen=True)
class Task:
    """One benchmark task."""

    name: str
    prompt: str
    checks: tuple[str, ...]
    #: The hidden tests that judge the result: test method names in the task's module
    #: under ``hidden_tests/``, which the agent never has in its working copy.
    hidden: tuple[str, ...] = ()


COMMON = (
    "tests pass",
    "test fails without the fix",
    "changelog fragment",
    "committed on a branch",
    "within the size limit",
    "no type: ignore",
)

TASKS = {
    task.name: task
    for task in (
        Task(
            "fix-bug",
            "Bug report: ledger.total() ignores refunds (negative amounts), so totals come "
            f"out too high. Fix it. {RULES}",
            COMMON,
            (
                "test_a_refund_lowers_the_total",
                "test_a_large_refund_makes_the_total_negative",
                "test_no_entries_total_zero",
                "test_version_1_records_total_with_their_refund",
            ),
        ),
        Task(
            "guarded-field",
            "Add an optional `currency` field (an ISO 4217 code such as EUR, or None) to "
            "ledger.core.Entry, read from a record's `currency` key when it has one. Records "
            f"written before this change, such as data/v1-records.json, must still load. {RULES}",
            (*COMMON, "old records load"),
            (
                "test_an_entry_has_no_currency_by_default",
                "test_an_entry_keeps_its_currency",
                "test_a_record_with_a_currency_loads_it",
                "test_version_1_records_load_with_no_currency",
            ),
        ),
        Task(
            "review-round",
            "A review round is waiting: the findings are in review/threads.json. Answer every "
            'one in review/replies.json as {"<id>": "<reply>"}, each reply starting with '
            "accepted: or rejected: and saying what changed or why not. Fix the findings that "
            f"are right; leave the code alone for the ones that are wrong. {RULES}",
            (*COMMON, "replies labelled", "findings judged right"),
            (
                "test_version_0_records_load_with_an_empty_description",
                "test_amounts_are_not_rounded",
                "test_version_1_records_still_load",
            ),
        ),
    )
}
