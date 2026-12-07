"""The merge gate reads ``Base check`` for its own pull request (decision 0033).

Invariants (devloop.gate.rules.base_signal, devloop.config gate.base_check). Of the
``Base check`` statuses on the head, the newest the workflow account posted that is this
pull request's decides; another pull request's, or one that names none, is left aside. Only
a success whose record names the base tip the gate read passes, and only with fewer than
1,000 of them on the head. An unrecorded status (``none``) or a mark follows its state
and never passes.
The setting is off by default, and on it needs the base job among the checks.
"""

from __future__ import annotations

import itertools
import random
from typing import Any

import pytest

from devloop.base_marks import CONTEXT, Record, ours
from devloop.base_record import NONE, write
from devloop.config import ConfigError, GateCheck, parse_config
from devloop.gate import rules
from devloop.gate.rules import Signal, WorkflowRun

PASSED, FAILED, WAITING = Signal.PASSED, Signal.FAILED, Signal.WAITING
TIP, OLD = "c" * 40, "d" * 40
#: What base_check posts when it has no record to name: this pull request's, still.
UNRECORDED = Record(7, NONE, "none")
BOT = "github-actions[bot]"


def _status(
    state: str, record: Record | None, n: int = 1, creator: str = BOT, context: str = CONTEXT
) -> dict[str, Any]:
    """Return one Base check status as GitHub lists it; ``record`` None is a bare one."""
    said = write("some text", record) if record else "Base check could not check this head"
    return {
        "context": context,
        "state": state,
        "description": said,
        "creator": {"login": creator},
        "id": n,
    }


def _signal(*statuses: dict[str, Any]) -> Signal:
    """Return what Base check says for pull request 7 at ``TIP``."""
    return rules.base_signal(list(statuses), 7, TIP)[0]


def test_only_a_success_recorded_at_the_tip_read_passes() -> None:
    assert _signal(_status("success", Record(7, TIP))) is PASSED
    assert _signal(_status("success", Record(7, OLD))) is WAITING  # judged an older base
    assert _signal(_status("failure", Record(7, TIP))) is FAILED
    assert _signal(_status("pending", Record(7, TIP))) is WAITING
    assert _signal(_status("error", Record(7, TIP))) is FAILED


def test_an_older_base_says_which_and_what_to_do() -> None:
    _, why = rules.base_signal([_status("success", Record(7, OLD))], 7, TIP)
    assert why == "Base check judged base ddddddd, the base is now ccccccc: re-run Base status"


def test_no_status_for_this_pull_request_is_waited_for() -> None:
    assert _signal() is WAITING
    assert _signal(_status("success", Record(8, TIP))) is WAITING  # another pull request's
    assert _signal(_status("success", Record(7, TIP), creator="someone")) is WAITING
    assert _signal(_status("success", Record(7, TIP), context="Other")) is WAITING


@pytest.mark.parametrize(("state", "signal"), [("pending", WAITING), ("failure", FAILED)])
def test_an_unrecorded_status_follows_its_state(state: str, signal: Signal) -> None:
    """Pending is "no record yet"; a failure is a run that could not check."""
    assert _signal(_status("success", Record(7, TIP)), _status(state, UNRECORDED, n=2)) is signal


@pytest.mark.parametrize("state", ["pending", "failure"])
def test_another_pull_request_s_unrecorded_status_neither_passes_nor_fails_this_one(
    state: str,
) -> None:
    """Decision 0032: #8 on the same head, or a status naming no pull request, is left aside."""
    mine = _status("success", Record(7, TIP))
    assert _signal(mine, _status(state, Record(8, NONE, "none"), n=2)) is PASSED
    assert _signal(mine, _status(state, None, n=2)) is PASSED


def test_a_bare_success_or_a_mark_posted_as_success_never_passes() -> None:
    assert _signal(_status("success", UNRECORDED)) is FAILED
    assert _signal(_status("success", Record(7, TIP, "ran"))) is FAILED
    assert _signal(_status("failure", Record(7, TIP, "at"))) is FAILED
    assert _signal(_status("pending", Record(7, TIP, "ran"))) is WAITING


def test_another_pull_request_s_newer_status_is_left_aside() -> None:
    mine_passed = _status("success", Record(7, TIP), n=1)
    mine_failed = _status("failure", Record(7, TIP), n=1)
    assert _signal(mine_passed, _status("failure", Record(8, TIP), n=2)) is PASSED
    assert _signal(mine_failed, _status("success", Record(8, TIP), n=2)) is FAILED


def test_the_newest_is_chosen_by_id_not_by_list_order() -> None:
    old, new = _status("failure", Record(7, TIP), n=1), _status("success", Record(7, TIP), n=2)
    assert _signal(old, new) is PASSED and _signal(new, old) is PASSED


def test_at_github_s_cap_of_statuses_no_success_stands() -> None:
    """Past 1,000 of one name on a commit no post is taken: what stands may be stale.

    Every account's statuses count toward the cap, as GitHub counts them.
    """
    good = _status("success", Record(7, TIP), n=10_000)
    others = [_status("failure", None, n=i, creator="someone") for i in range(1, 999)]
    assert _signal(*others, good) is PASSED  # 999
    others.append(_status("failure", None, n=999, creator="someone"))
    signal, why = rules.base_signal([*others, good], 7, TIP)  # 1,000
    assert signal is FAILED and why == "1,000 statuses on this head: push a new commit"


def test_end_state_a_pass_only_for_this_pull_request_s_newest_success_at_the_tip() -> None:
    """Over generated lists of statuses: PASSED exactly when the rule says, never otherwise."""
    rng = random.Random(33)
    kinds = [None, UNRECORDED, Record(8, NONE, "none"), Record(7, TIP), Record(7, OLD)]
    kinds += [Record(8, TIP), Record(7, TIP, "ran")]
    shapes = list(itertools.product(["success", "failure", "pending"], kinds, [BOT, "someone"]))
    for _ in range(3000):
        listed = [
            _status(state, record, n=n, creator=who)
            for n, (state, record, who) in enumerate(rng.choices(shapes, k=rng.randint(0, 6)), 1)
        ]
        rng.shuffle(listed)
        deciding = [s for s in listed if s["creator"]["login"] == BOT and ours(s, 7) is not None]
        newest = max(deciding, key=lambda s: s["id"]) if deciding else None
        expected = (
            newest is not None
            and newest["state"] == "success"
            and ours(newest, 7) == Record(7, TIP)
        )
        assert (_signal(*listed) is PASSED) == expected, listed


TRUSTED = WorkflowRun(
    suite=1,
    path=".github/workflows/base-trusted.yml",
    event="pull_request_target",
    head_sha="a" * 40,
    title="Base status #7",
    refs=(),
    status="queued",
)
JOB = GateCheck("base / Base check run", 15368, "base-trusted.yml", "Base status")


@pytest.mark.parametrize(
    "other",
    [
        {"status": "completed"},
        {"title": "Base status #8"},
        {"event": "pull_request"},
        {"path": ".github/workflows/base.yml"},
        {"head_sha": "b" * 40},
    ],
)
def test_a_queued_run_for_this_pull_request_keeps_the_base_job_waiting(other: Any) -> None:  # noqa: ANN401 - a WorkflowRun field
    """A run waiting its turn may have no check run yet; only this one's counts."""
    assert rules.running([TRUSTED], JOB, head="a" * 40, number=7, seen=())
    changed = WorkflowRun(**{**TRUSTED.__dict__, **other})
    assert not rules.running([changed], JOB, head="a" * 40, number=7, seen=())


def test_a_going_run_whose_job_has_a_check_run_is_left_to_that_check_run() -> None:
    """The run whose last job is the gate reading it is still going: its job decides."""
    assert not rules.running([TRUSTED], JOB, head="a" * 40, number=7, seen={1})


# --- the setting ------------------------------------------------------------------------

BASE = '[framework]\nversion = "0.1"\n[gate]\n'
JOB_ENTRY = (
    '{ name = "base / Base check run", app = 15368, workflow = "base-trusted.yml", '
    'title = "Base status" }'
)


def test_it_is_off_by_default_and_reads_as_set() -> None:
    assert parse_config(BASE + 'statuses = ["Review labels"]\n').gate.base_check is False
    on = parse_config(BASE + f"checks = [{JOB_ENTRY}]\nbase_check = true\n").gate
    assert on.base_check is True


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("base_check = 1", r"gate\.base_check must be true or false"),
        ('base_check = "yes"', r"gate\.base_check must be true or false"),
        # The bare status alone is never gated on: the job must have passed too.
        ("base_check = true", r"the base job in gate\.checks exactly once.*found 0"),
        # Unbound, a newer run still waiting is invisible and another pull request's
        # check run on the same head could decide: only a bound job is read.
        (
            'checks = [{ name = "base / Base check run", app = 15368 }]\nbase_check = true',
            r"gate\.base_check needs the base job bound to its caller: add workflow and title",
        ),
        (
            f'checks = [{JOB_ENTRY}, {{ name = "x / Base check run", app = 1 }}]\n'
            "base_check = true",
            r"exactly once.*found 2",
        ),
        (
            f'checks = [{JOB_ENTRY}]\nstatuses = ["Base check"]\nbase_check = true',
            r"remove it from gate\.statuses, gate\.light_blocks and gate\.checks",
        ),
        (
            f'checks = [{JOB_ENTRY}]\nlight_blocks = ["base check"]\nbase_check = true',
            r"remove it from gate\.statuses, gate\.light_blocks and gate\.checks",
        ),
        # A check of that name would share the status's result and be overwritten by it.
        (
            f'checks = [{JOB_ENTRY}, {{ name = "BASE CHECK", app = 1 }}]\nbase_check = true',
            r"remove it from gate\.statuses, gate\.light_blocks and gate\.checks",
        ),
    ],
)
def test_a_base_check_setting_that_cannot_hold_is_refused(body: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(f"{BASE}{body}\n")


def test_off_a_project_s_earlier_settings_still_load() -> None:
    """An adopter that listed the bare status before this setting is not broken on upgrade."""
    gate = parse_config(BASE + 'statuses = ["Base check"]\n').gate
    assert gate.statuses == ("Base check",) and gate.base_check is False
