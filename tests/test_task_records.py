"""Tests for a task's record: its standing, the moves a run may make, and the chooser.

The records here are values handed to the functions; reading and writing them, and
``devloop tasks verify``, are tested in ``test_task_verify.py``.
"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from devloop import task_records as tf
from devloop.task_file import Task

COMMIT = "a" * 40
OTHER = "b" * 40


def task(task_id: str = "one", *depends_on: str) -> Task:
    """Return a parsed task that depends on ``depends_on``."""
    return Task(task_id, "A task", 2, ("src/a.py",), "true", depends_on)


def passed(a_task: Task, state: str = "passed", commit: str = COMMIT) -> tf.Record:
    """Return a record of ``a_task`` having passed at ``commit`` with its current text."""
    pr = 7 if state == "merged" else None
    return tf.Record(state, pr, tf.PassedAt(commit, tf.definition_hash(a_task)))


def test_the_definition_hash_is_pinned_and_ignores_how_a_default_is_written() -> None:
    plain = task()
    spelled = Task("one", "A task", 2, ("src/a.py",), "true", (), 600)
    assert tf.definition_hash(plain) == tf.definition_hash(spelled)
    assert tf.definition_hash(plain) == GOLDEN
    changed = (
        replace(plain, title="B"),
        replace(plain, acceptance="false"),
        replace(plain, depends_on=("x",)),
        replace(plain, timeout=9),
        replace(plain, files=("src/b.py",)),
        replace(plain, tier=1),
    )
    assert len({tf.definition_hash(other) for other in (plain, *changed)}) == 7


#: The hash version 1 gives the plain definition. A change here makes every recorded pass
#: stale in every project: raise the hash's own prefix instead.
GOLDEN = "v1:696f76c20b778348b71a0a846cc6067ba1fd6ad74fd6041df87492653e2f37d3"


def failed_at(commit: str) -> tf.Regressed:
    """Return the regression a fail with exit 1 at ``commit`` records."""
    return tf.Regressed(commit, 1)


def test_a_pass_of_an_older_text_or_on_another_history_is_stale_not_passed() -> None:
    a_task = task()
    assert tf.standing(a_task, passed(a_task)) == "passed"
    assert tf.standing(a_task, passed(a_task), in_history=False) == "stale"
    assert tf.standing(a_task, passed(a_task, "merged"), in_history=False) == "merged"
    file = tf.TaskFile((a_task,), {"one": passed(a_task)}, frozenset({"one"}))
    assert file.standing("one") == "stale" and tf.next_task(file) == tf.Choice(a_task, "reverify")
    assert tf.standing(a_task, tf.Record("passed", None, tf.PassedAt(COMMIT, "v1:old"))) == "stale"
    assert tf.standing(a_task, tf.Record()) == "todo"


def test_moves() -> None:
    a_task = task()
    here = tf.PassedAt(OTHER, tf.definition_hash(a_task))
    was_passed, was_merged = passed(a_task), passed(a_task, "merged")
    for start in (tf.Record(), tf.Record("in_progress"), was_passed):
        assert tf.move(a_task, start, tf.Passed(OTHER)) == tf.Record("passed", None, here)
    assert tf.move(a_task, was_merged, tf.Passed(OTHER)) == tf.Record("merged", 7, here)
    # A fail is written only against a pass of this text.
    failed = tf.Failed(OTHER, 1)
    regressed = tf.move(a_task, was_passed, failed)
    assert regressed == tf.Record("in_progress", None, was_passed.passed_at, tf.Regressed(OTHER, 1))
    assert tf.move(a_task, was_merged, failed).state == "merged"
    assert tf.move(a_task, was_merged, failed).regressed == tf.Regressed(OTHER, 1)
    assert tf.move(a_task, regressed, tf.Failed(COMMIT, 2)).regressed == tf.Regressed(COMMIT, 2)
    stale = tf.Record("passed", None, tf.PassedAt(COMMIT, "v1:old"))
    for start in (tf.Record(), tf.Record("in_progress"), tf.Record("merged", 7), stale):
        assert tf.move(a_task, start, failed) is start
    # A merged task whose pass was of an older text: merged work fails now, a regression.
    merged_old = tf.Record("merged", 7, tf.PassedAt(COMMIT, "v1:old"))
    assert tf.move(a_task, merged_old, failed) == replace(merged_old, regressed=failed_at(OTHER))
    # A pass clears the regression and keeps nothing of the old pass.
    assert tf.move(a_task, regressed, tf.Passed(OTHER)) == tf.Record("passed", None, here)
    with pytest.raises(ValueError, match="blocked"):
        tf.move(a_task, tf.Record("blocked"), tf.Passed(OTHER))


@pytest.mark.parametrize(
    ("record", "named"),
    [
        (tf.Record("done"), "state 'done'"),
        (tf.Record("passed"), "passed without passed_at"),
        (tf.Record("merged"), "merged without a pull request"),
        (tf.Record("todo", 0), "pull request 0"),
        (tf.Record("todo", None, None, tf.Regressed(COMMIT, 1)), "regressed without passed_at"),
        (
            tf.Record("todo", None, tf.PassedAt(COMMIT, "v1:x"), tf.Regressed(COMMIT, 1)),
            "regressed in state 'todo'",
        ),
        (tf.Record("passed", None, tf.PassedAt("abc", "v1:x")), "commit 'abc'"),
        (tf.Record("in_progress", None, tf.PassedAt(COMMIT, "v1:x"), tf.Regressed(COMMIT, 0)), "0"),
    ],
)
def test_a_record_that_breaks_an_invariant_is_named(record: tf.Record, named: str) -> None:
    found = tf.record_problems(record)
    assert any(named in problem for problem in found), found


def random_record(rng: random.Random, a_task: Task) -> tf.Record:
    """Return a valid record for ``a_task``, in any state."""
    state = rng.choice(tf.STATES)
    definition_hash = rng.choice([tf.definition_hash(a_task), "v1:old"])
    passed_at = tf.PassedAt(rng.choice([COMMIT, OTHER]), definition_hash)
    if state == "passed":
        return tf.Record(state, rng.choice([None, 3]), passed_at)
    if state == "merged":
        at = rng.choice([None, passed_at])
        return tf.Record(
            state, 3, at, tf.Regressed(OTHER, 1) if at and rng.random() < 0.4 else None
        )
    if state == "in_progress" and rng.random() < 0.5:
        return tf.Record(state, None, passed_at, tf.Regressed(OTHER, 2))
    return tf.Record(state)


@pytest.mark.parametrize("seed", range(40))
def test_any_sequence_of_moves_keeps_a_record_valid(seed: int) -> None:
    rng = random.Random(seed)
    a_task = task()
    record = random_record(rng, a_task)
    assert tf.record_problems(record) == []
    for _ in range(12):
        if record.state == "blocked":
            break
        commit = rng.choice([COMMIT, OTHER])
        event = tf.Passed(commit) if rng.random() < 0.5 else tf.Failed(commit, rng.randint(1, 125))
        after = tf.move(a_task, record, event)
        assert tf.record_problems(after) == []
        assert (after.state == "merged") == (record.state == "merged")  # a merge is a fact
        if isinstance(event, tf.Passed):
            assert tf.standing(a_task, after) in ("passed", "merged")
            assert after.passed_at == tf.PassedAt(commit, tf.definition_hash(a_task))
            assert after.regressed is None
        elif after is not record:
            assert after.regressed == tf.Regressed(commit, event.exit)
            assert after.passed_at == record.passed_at
        record = after


def random_file(rng: random.Random) -> tf.TaskFile:
    """Return a task file of up to six tasks with random dependencies and records."""
    tasks: list[Task] = []
    for number in range(rng.randint(1, 6)):
        earlier = [t.id for t in tasks]
        tasks.append(task(f"t{number}", *rng.sample(earlier, rng.randint(0, min(2, len(earlier))))))
    records = {t.id: random_record(rng, t) for t in tasks if rng.random() < 0.8}
    elsewhere = frozenset(t.id for t in tasks if rng.random() < 0.2)
    return tf.TaskFile(tuple(tasks), records, elsewhere)


@pytest.mark.parametrize("seed", range(300))
def test_the_chooser_never_offers_a_task_whose_dependency_is_not_merged(seed: int) -> None:
    file = random_file(random.Random(seed))
    choice = tf.next_task(file)
    standings = {t.id: file.standing(t.id) for t in file.tasks}

    def ready(task_id: str) -> bool:
        """Return whether every dependency of ``task_id`` is merged."""
        return all(standings[d] == "merged" for d in file.task(task_id).depends_on)

    regressed = [
        t.id
        for t in file.tasks
        if file.record(t.id).regressed and standings[t.id] != "blocked" and ready(t.id)
    ]
    if isinstance(choice, tf.Choice):
        assert standings[choice.task.id] != "blocked" and ready(choice.task.id)
        if regressed:
            assert choice.reason == "regression" and choice.task.id == regressed[0]
        if choice.reason in ("next", "resume"):
            assert (
                standings[choice.task.id]
                == {"next": "todo", "resume": "in_progress"}[choice.reason]
            )
        if choice.reason == "reverify":
            assert standings[choice.task.id] == "stale"
    elif isinstance(choice, tf.Done):
        assert set(standings.values()) == {"merged"}
    else:
        assert not regressed and set(standings.values()) != {"merged"}
        for waiting, blockers in choice.waiting.items():
            assert standings[waiting] != "blocked" and not ready(waiting)
            assert blockers and all(standings[b] != "merged" for b in blockers)


def test_the_chooser_order_and_what_stuck_names() -> None:
    a, b, c = task("a"), task("b", "a"), task("c", "b")
    file = tf.TaskFile((a, b, c), {})
    assert tf.next_task(file) == tf.Choice(a, "next")
    file = tf.TaskFile((a, b, c), {"a": passed(a, "merged"), "b": tf.Record("in_progress")})
    assert tf.next_task(file) == tf.Choice(b, "resume")
    stale = tf.Record("passed", None, tf.PassedAt(COMMIT, "v1:old"))
    assert tf.next_task(tf.TaskFile((a, b), {"a": stale})) == tf.Choice(a, "reverify")
    file = tf.TaskFile((a, b, c), {"a": tf.Record("blocked")})
    assert tf.next_task(file) == tf.Stuck({"b": ("a",), "c": ("b",)})
    merged = {t.id: passed(t, "merged") for t in (a, b, c)}
    assert tf.next_task(tf.TaskFile((a, b, c), merged)) == tf.Done()
    # A regression or a stale pass waits for its dependencies like any other task.
    regressed = tf.move(b, passed(b), tf.Failed(OTHER, 1))
    file = tf.TaskFile((a, b, c), {"a": tf.Record("in_progress"), "b": regressed, "c": stale})
    assert tf.next_task(file) == tf.Choice(a, "resume")
    file = tf.TaskFile((a, b, c), {"a": tf.Record("blocked"), "b": regressed, "c": stale})
    assert tf.next_task(file) == tf.Stuck({"b": ("a",), "c": ("b",)})


def test_one_resolver_for_ids_and_the_summary_counts_every_task() -> None:
    a, b = task("a"), task("b")
    regressed = tf.move(a, passed(a), tf.Failed(OTHER, 1))
    file = tf.TaskFile((a, b), {"a": regressed, "gone": tf.Record("blocked")})
    with pytest.raises(tf.UnknownTask, match="'A'"):
        file.task("A")
    with pytest.raises(tf.UnknownTask):
        file.record("gone")
    summary = tf.summary(file)
    assert summary.total == 2 and sum(summary.by_standing.values()) == 2
    assert summary.by_standing["in_progress"] == 1 and summary.by_standing["todo"] == 1
    assert summary.regressed == ("a",) and summary.stale == () and summary.orphans == ("gone",)
