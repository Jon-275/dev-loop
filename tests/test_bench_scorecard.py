"""Tests for the benchmark's trials and scorecard (devloop.bench.scorecard, ``--trials``)."""

from __future__ import annotations

import dataclasses
import itertools
import json
import os
import signal
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from test_bench_runner import FAKE_CLAUDE

from devloop import __version__, atomic, session
from devloop.bench import checks, hidden, runner, scorecard
from devloop.bench.tasks import TASKS, Task
from devloop.cli import main

PASS = [
    checks.Result("tests pass", True, "OK"),
    checks.Result(checks.HIDDEN, True, "4 of 4 hidden tests passed"),
]
FAIL = [
    checks.Result("tests pass", True, "OK"),
    checks.Result(checks.HIDDEN, False, "1 of 4 hidden tests passed; x"),
]


def _run(
    task: str,
    trial: int,
    results: list[checks.Result],
    not_judged: str | None = None,
    reported: session.Reported | None = None,
) -> scorecard.Run:
    """Return a run of ``task``'s ``trial`` with ``results``."""
    said = reported or session.Reported()
    return scorecard.Run(task, results, 1.0, 0, Path("log"), not_judged, trial, said)


def test_trials_run_trial_by_trial_so_a_stopped_run_has_tried_every_task() -> None:
    """Every task once, then every task again."""
    assert scorecard.plan(["a", "b"], 2) == [("a", 1), ("b", 1), ("a", 2), ("b", 2)]


def test_every_trial_is_shown_and_a_task_s_figure_is_its_trials_passed_never_its_best() -> None:
    """A pass and a fail are two rows and "1 of 2", not one passing row."""
    planned = scorecard.plan(["fix-bug"], 2)
    report = scorecard.markdown(
        scorecard.card([_run("fix-bug", 1, PASS), _run("fix-bug", 2, FAIL)], "claude", planned)
    )
    assert "| fix-bug | 1 of 2 | 1 | 0 | 0 | 0 |" in report
    assert "| fix-bug | 1 | 2 of 2 | 4 of 4 |" in report
    assert "| fix-bug | 2 | 1 of 2 | 1 of 4 |" in report
    assert "- fix-bug trial 2: hidden tests pass: 1 of 4 hidden tests passed; x" in report


def test_a_scorecard_says_minimal_unless_told_otherwise() -> None:
    """The default is the environment every session now gets; ``inherited`` is never implied."""
    scored = scorecard.card([_run("fix-bug", 1, PASS)], "claude")
    assert scored.environment == "minimal"
    assert "environment: minimal;" in scorecard.markdown(scored)


def test_trials_not_judged_stopped_and_not_run_count_against_the_ones_asked() -> None:
    """Out of three asked, one passed: never "1 of 1"."""
    planned = scorecard.plan(["fix-bug"], 4)
    runs = [_run("fix-bug", 1, PASS), _run("fix-bug", 2, [], not_judged="still running")]
    scored = scorecard.card(runs, "claude", planned, [("fix-bug", 3)])
    counts = scorecard.Counts(asked=4, passed=1, not_judged=1, interrupted=1, not_run=1)
    assert scorecard.as_json(scored)["per_task"] == {"fix-bug": dataclasses.asdict(counts)}
    report = scorecard.markdown(scored)
    assert "| fix-bug | 1 of 4 | 0 | 1 | 1 | 0 | 1 |" in report
    assert (
        "Incomplete: 2 of 4 trials not run, stopped or ended in an error: "
        "fix-bug trial 3, fix-bug trial 4." in report
    )


def test_the_scorecard_names_the_model_versions_and_tokens_and_what_was_not_reported() -> None:
    """Tokens are totalled by kind over the trials that reported them; the rest are named."""
    said = session.Reported(
        cli_version="2.0 (Claude Code)", model="model-a", tokens=session.Tokens(1, 2, 3, 4)
    )
    later = session.Reported(
        cli_version="2.1 (Claude Code)", model="model-b", not_known={"tokens": "no result line"}
    )
    runs = [_run("fix-bug", 1, PASS, reported=said), _run("fix-bug", 2, PASS, reported=later)]
    scored = scorecard.card(
        runs, "claude", scorecard.plan(["fix-bug"], 2), (), {"fix-bug": "ab" * 32}
    )
    report = scorecard.markdown(scored)
    assert f"devloop: `{__version__}`" in report
    assert "`2.0 (Claude Code)` (1 trial(s): fix-bug trial 1)" in report
    assert "`2.1 (Claude Code)` (1 trial(s): fix-bug trial 2)" in report
    assert "| `model-a` | 1 / 2 / 3 / 4 |" in report and "| `model-b` | not known |" in report
    assert "- input: 1 (1 of 2 trials)" in report and "- cache write: 4 (1 of 2 trials)" in report
    assert "- fix-bug trial 2 (input, output, cache read, cache write): no result line" in report
    assert "not verified" in report and "fix-bug `abababababab`" in report
    data = scorecard.as_json(scored)
    assert data["devloop_version"] == __version__ and data["schema"] == 3
    total = data["tokens_total"]
    assert isinstance(total, dict)
    left = [{"task": "fix-bug", "trial": 2, "reason": "no result line"}]
    assert total["input"] == {"total": 1, "trials_counted": 1, "left_out": left}


def test_bench_runs_each_task_for_each_trial_with_its_own_folder_and_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--trials 2`` gives two sessions per task, each reporting its model and tokens."""
    fake, argv = tmp_path / "claude", tmp_path / "argv.json"
    fake.write_text(FAKE_CLAUDE.format(python=sys.executable, argv=str(argv)), encoding="utf-8")
    fake.chmod(0o755)
    out = tmp_path / "out"
    args = ["bench", "--command", str(fake), "--task", "fix-bug", "--trials", "2"]
    assert main([*args, "--out", str(out)]) == 1
    printed = capsys.readouterr().out
    assert printed.startswith("devloop bench: 2 agent session(s): 1 task(s) x 2 trial(s)")
    for trial in (1, 2):
        assert (out / "fix-bug" / f"trial-{trial}" / "session.json").is_file()
        assert (
            f"| fix-bug | {trial} | 3 of 7 | 1 of 4 | `fake-model-1` | 5 / 7 / 11 / 13 |" in printed
        )
    assert "| fix-bug | 0 of 2 | 2 |" in printed
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [(r["trial"], r["model"]) for r in saved["runs"]] == [
        (1, "fake-model-1"),
        (2, "fake-model-1"),
    ]
    assert saved["tokens_total"]["input"]["total"] == 10
    assert saved["hidden_tests"]["fix-bug"] == hidden.load(TASKS["fix-bug"]).sha256


@pytest.mark.parametrize("trials", ["0", "-1"])
def test_bench_refuses_fewer_than_one_trial(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], trials: str
) -> None:
    """Exit 2 with the reason, before any folder is made."""
    out = tmp_path / "out"
    assert main(["bench", "--command", sys.executable, "--trials", trials, "--out", str(out)]) == 2
    assert "--trials must be at least 1" in capsys.readouterr().err
    assert not out.exists()


OUTCOMES = ("pass", "fail", "not judged", "stopped", "error")


@pytest.mark.parametrize("outcomes", list(itertools.product(OUTCOMES, repeat=4)))
def test_the_saved_scorecard_is_always_the_scorecard_of_the_trials_that_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcomes: Sequence[str]
) -> None:
    """Two tasks, two trials, any ending each: what is saved is exactly what happened.

    Every planned trial is in exactly one of the runs, the stopped, the errors or the not run; the
    per-task counts add up from the rows; the exit says the worst of what was judged.
    """
    names = ["fix-bug", "guarded-field"]
    planned = scorecard.plan(names, 2)
    endings = dict(zip(planned, outcomes, strict=True))

    def fake(
        task: Task,
        tool: str,
        command: runner.AgentCommand,
        out: Path,
        timeout: int,
        version: Sequence[str],
        trial: int = 1,
        *,
        tests: hidden.Hidden,
    ) -> scorecard.Run:
        ending = endings[(task.name, trial)]
        if ending == "stopped":
            raise KeyboardInterrupt
        if ending == "error":
            raise OSError(28, "No space left on device")
        if ending == "not judged":
            return _run(task.name, trial, [], not_judged="still running")
        return _run(task.name, trial, PASS if ending == "pass" else FAIL)

    monkeypatch.setattr(runner, "run_task", fake)
    out = tmp_path / "out"
    argv = ["bench", "--command", sys.executable, "--trials", "2", "--out", str(out)]
    argv += [arg for name in names for arg in ("--task", name)]
    first_stop = next((i for i, o in enumerate(outcomes) if o in ("stopped", "error")), None)
    if first_stop is None:
        code = main(argv)
    else:
        with pytest.raises(KeyboardInterrupt if outcomes[first_stop] == "stopped" else OSError):
            main(argv)
    done = planned[: first_stop if first_stop is not None else len(planned)]
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))

    def slot(row: dict[str, object]) -> tuple[str, int]:
        task, trial = row["task"], row["trial"]
        assert isinstance(task, str) and isinstance(trial, int)
        return task, trial

    assert [slot(row) for row in saved["runs"]] == done
    stopped = [planned[first_stop]] if first_stop is not None else []
    kind = "errors"
    if first_stop is not None and outcomes[first_stop] == "stopped":
        kind = "interrupted"
    assert [slot(row) for row in saved[kind]] == stopped
    assert saved["interrupted" if kind == "errors" else "errors"] == []
    assert [slot(row) for row in saved["not_run"]] == planned[len(done) + len(stopped) :]
    states = {"pass": "passed", "fail": "failed", "not judged": "not_judged"}
    for name in names:
        counts = saved["per_task"][name]
        rows = [row for row in saved["runs"] if row["task"] == name]
        for ending, state in states.items():
            assert counts[state] == sum(endings[slot(row)] == ending for row in rows)
        assert sum(v for k, v in counts.items() if k != "asked") == counts["asked"] == 2
    report = (out / "scorecard.md").read_text(encoding="utf-8")
    for name in names:
        counts = saved["per_task"][name]
        assert f"| {name} | {counts['passed']} of 2 | {counts['failed']} |" in report
    if first_stop is None:
        ran = [endings[s] for s in done]
        assert code == (1 if "fail" in ran else 3 if "not judged" in ran else 0)


@pytest.mark.parametrize("stop_at", [3, 4])
def test_a_stop_during_a_save_leaves_a_true_scorecard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop_at: int
) -> None:
    """Stopped while the second trial's scorecard is written, the saved one names that trial."""
    monkeypatch.setattr(
        runner,
        "run_task",
        lambda task, tool, command, out, timeout, version, trial, **k: _run(task.name, trial, PASS),
    )
    real, calls = atomic._stage, [0]

    def flaky(
        path: Path, data: str | bytes, mode: int | None, follow: bool
    ) -> tuple[str, str, tuple[int, int]]:
        calls[0] += 1
        if calls[0] == stop_at:
            raise KeyboardInterrupt
        return real(path, data, mode, follow)

    monkeypatch.setattr(atomic, "_stage", flaky)
    out = tmp_path / "out"
    with pytest.raises(KeyboardInterrupt):
        main(
            [
                "bench",
                "--command",
                sys.executable,
                "--task",
                "fix-bug",
                "--trials",
                "2",
                "--out",
                str(out),
            ]
        )
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [row["trial"] for row in saved["runs"]] == [1, 2] and saved["not_run"] == []
    assert "Incomplete" not in (out / "scorecard.md").read_text(encoding="utf-8")


def test_an_error_in_a_trial_is_saved_as_an_error_not_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk is not the maintainer stopping the run: it is named, with its message."""

    def full(*args: object, **kwargs: object) -> scorecard.Run:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(runner, "run_task", full)
    out = tmp_path / "out"
    with pytest.raises(OSError, match="No space left"):
        main(["bench", "--command", sys.executable, "--task", "fix-bug", "--out", str(out)])
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert saved["interrupted"] == []
    assert saved["errors"] == [
        {"task": "fix-bug", "trial": 1, "error": "OSError: [Errno 28] No space left on device"}
    ]
    report = (out / "scorecard.md").read_text(encoding="utf-8")
    assert "- fix-bug trial 1: `OSError: [Errno 28] No space left on device`" in report
    assert "| fix-bug | 0 of 1 | 0 | 0 | 0 | 1 | 0 |" in report


def test_a_stopped_trial_s_tokens_are_named_as_not_read() -> None:
    """Its session spent tokens too: the token line counts it and says why it is left out."""
    said = session.Reported(tokens=session.Tokens(10, 10, 0, 0))
    scored = scorecard.card(
        [_run("fix-bug", 1, PASS, reported=said)],
        "claude",
        scorecard.plan(["fix-bug"], 2),
        [("fix-bug", 2)],
    )
    report = scorecard.markdown(scored)
    assert "- input: 10 (1 of 2 trials)" in report
    assert (
        f"- fix-bug trial 2 (input, output, cache read, cache write): {scorecard.UNREAD}" in report
    )
    total = scorecard.as_json(scored)["tokens_total"]
    assert isinstance(total, dict) and total["output"]["trials_counted"] == 1
    left = [{"task": "fix-bug", "trial": 2, "reason": scorecard.UNREAD}]
    assert total["output"]["left_out"] == left


def test_bench_refuses_more_trials_than_the_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2 naming the cap, before any folder is made."""
    out = tmp_path / "out"
    over = str(runner.MAX_TRIALS + 1)
    assert main(["bench", "--command", sys.executable, "--trials", over, "--out", str(out)]) == 2
    assert f"--trials can be at most {runner.MAX_TRIALS}" in capsys.readouterr().err
    assert not out.exists() and runner.MAX_TRIALS == 10


def test_tokens_with_no_kind_known_are_refused() -> None:
    """Nothing known is ``tokens=None``: there is one way to say it."""
    with pytest.raises(ValueError, match="no kind known"):
        session.Tokens(None, None, None, None)


KNOWN = list(itertools.product([True, False], repeat=4))


@pytest.mark.parametrize("patterns", list(itertools.product(KNOWN, repeat=2)))
def test_each_kind_is_summed_over_the_trials_that_reported_it_and_never_shows_0(
    patterns: tuple[tuple[bool, ...], ...],
) -> None:
    """Any mix of known and unknown kinds over two trials and a stopped one.

    Per kind: the total is the sum of the known values; every trial that ended is counted
    or named once; an unknown kind is never 0; the JSON and the Markdown agree.
    """
    runs = []
    for trial, known in enumerate(patterns, start=1):
        values = [10 * trial + i if k else None for i, k in enumerate(known)]
        missing = {
            f"tokens.{kind}": "not reported"
            for kind, k in zip(scorecard.KINDS, known, strict=True)
            if not k
        }
        tokens = session.Tokens(*values) if any(known) else None
        why = missing if tokens else {"tokens": "no result line"}
        runs.append(
            _run("fix-bug", trial, PASS, reported=session.Reported(tokens=tokens, not_known=why))
        )
    scored = scorecard.card(runs, "claude", scorecard.plan(["fix-bug"], 3), [("fix-bug", 3)])
    total = scorecard.as_json(scored)["tokens_total"]
    assert isinstance(total, dict)
    report = scorecard.markdown(scored)
    for i, kind in enumerate(scorecard.KINDS):
        reported = [10 * (n + 1) + i for n, known in enumerate(patterns) if known[i]]
        named = [left["trial"] for left in total[kind]["left_out"]]
        assert total[kind]["total"] == (sum(reported) if reported else None)
        assert total[kind]["trials_counted"] == len(reported)
        assert sorted(named + [n + 1 for n, k in enumerate(patterns) if k[i]]) == [1, 2, 3]
        figure = str(sum(reported)) if reported else "not known"
        word = kind.replace("_", " ")
        assert f"- {word}: {figure} ({len(reported)} of 3 trials)" in report
    for trial, known in enumerate(patterns, start=1):
        cells = [str(10 * trial + i) if k else "not known" for i, k in enumerate(known)]
        assert f"| {' / '.join(cells) if any(known) else 'not known'} |" in report


@pytest.mark.parametrize(
    ("model", "version", "cell", "line"),
    [
        ("a|b", "1.0", "| `a\\|b` |", "`1.0`"),
        ("`x` [l](https://e.invalid)", "2`0", "| `'x' [l](https://e.invalid)` |", "`2'0`"),
        ("www.example.invalid @someone", "v <b>", "| `www.example.invalid @someone` |", "`v <b>`"),
    ],
)
def test_what_the_agent_cli_reported_cannot_add_markup_or_columns(
    model: str, version: str, cell: str, line: str
) -> None:
    """The model and CLI version are quoted: no link, autolink, mention, tag or new column."""
    said = session.Reported(cli_version=version, model=model, tokens=session.Tokens(1, 2, 3, 4))
    report = scorecard.markdown(scorecard.card([_run("fix-bug", 1, PASS, reported=said)], "claude"))
    row = next(r for r in report.splitlines() if r.startswith("| fix-bug | 1 |"))
    assert cell in row
    assert row.replace("\\|", "").count("|") == 8
    assert f"- Agent CLI version: {line} (1 trial(s): fix-bug trial 1)" in report


@pytest.fixture
def ctrl_c() -> Iterator[None]:
    """Make Ctrl-C raise KeyboardInterrupt, also in a test run started with SIGINT ignored."""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


def _signal_between_renames(
    monkeypatch: pytest.MonkeyPatch, number: int, at: Sequence[int]
) -> None:
    """Send ``number`` to this process right after the ``at``-th renames of scorecard.json."""
    real, renames = os.replace, [0]

    def replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        real(source, target)
        if Path(target).name == "scorecard.json":
            renames[0] += 1
            if renames[0] in at:
                os.kill(os.getpid(), number)

    monkeypatch.setattr(os, "replace", replace)


def _agree(out: Path) -> list[int]:
    """Return the trials scorecard.json holds, checking scorecard.md says the same."""
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    trials = [row["trial"] for row in saved["runs"]]
    report = (out / "scorecard.md").read_text(encoding="utf-8")
    assert f"in {len(trials)} of {len(saved['plan'])} trials" in report, report
    assert len(saved["errors"]) == report.count("Ended in an error (")
    return trials


BENCH_TWICE = ["bench", "--command", sys.executable, "--task", "fix-bug", "--trials", "2"]


def test_a_stop_between_the_two_renames_waits_so_the_two_files_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ctrl_c: None
) -> None:
    """Ctrl-C during a save, and again during the save it causes: both files still agree."""
    monkeypatch.setattr(
        runner,
        "run_task",
        lambda task, tool, command, out, timeout, version, trial, **k: _run(task.name, trial, PASS),
    )
    _signal_between_renames(monkeypatch, signal.SIGINT, at=(2, 3))
    out = tmp_path / "out"
    with pytest.raises(KeyboardInterrupt):
        main([*BENCH_TWICE, "--out", str(out)])
    assert _agree(out) == [1, 2]


def test_sigterm_during_a_save_waits_for_it_then_ends_the_run_by_that_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SIGTERM between the two renames: both files are saved, then the run ends by it."""
    monkeypatch.setattr(
        runner,
        "run_task",
        lambda task, tool, command, out, timeout, version, trial, **k: _run(task.name, trial, PASS),
    )
    caught: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, frame: caught.append(number))
    try:
        _signal_between_renames(monkeypatch, signal.SIGTERM, at=(1,))
        out = tmp_path / "out"
        assert main([*BENCH_TWICE, "--out", str(out)]) == 128 + signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, before)
    assert caught == [signal.SIGTERM]
    assert _agree(out) == [1]
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert saved["not_run"] == [{"task": "fix-bug", "trial": 2}] and saved["interrupted"] == []


def test_ctrl_c_during_the_save_of_an_error_still_saves_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ctrl_c: None
) -> None:
    """The error's save goes through the same held save: a stop during it waits for it."""

    def full(*args: object, **kwargs: object) -> scorecard.Run:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(runner, "run_task", full)
    _signal_between_renames(monkeypatch, signal.SIGINT, at=(1,))
    out = tmp_path / "out"
    with pytest.raises(KeyboardInterrupt):
        main(["bench", "--command", sys.executable, "--task", "fix-bug", "--out", str(out)])
    assert _agree(out) == []
    saved = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    assert [row["trial"] for row in saved["errors"]] == [1] and saved["interrupted"] == []


@pytest.mark.parametrize(
    ("tokens", "total", "figure"),
    [
        (None, None, "not known (0 of 1 trials)"),
        (session.Tokens(0, 0, 0, 0), 0, "0 (1 of 1 trials)"),
    ],
)
def test_a_kind_no_trial_reported_is_null_and_a_reported_zero_is_0(
    tokens: session.Tokens | None, total: int | None, figure: str
) -> None:
    """Not known is ``null`` in the JSON and "not known" in the Markdown; a reported 0 is 0."""
    said = session.Reported(tokens=tokens, not_known={} if tokens else {"tokens": "no result"})
    scored = scorecard.card([_run("fix-bug", 1, PASS, reported=said)], "claude")
    totals = scorecard.as_json(scored)["tokens_total"]
    assert isinstance(totals, dict)
    for kind in scorecard.KINDS:
        assert totals[kind]["total"] == total and type(totals[kind]["total"]) is type(total)
        assert f"- {kind.replace('_', ' ')}: {figure}" in scorecard.markdown(scored)
    assert json.loads(json.dumps(totals))["input"]["total"] == total


@pytest.mark.parametrize(
    ("details", "shown"),
    [
        ({"status": "`x` [l](https://e.invalid)"}, "`status 'x' [l](https://e.invalid)`"),
        (
            {"models used": "www.example.invalid @someone <b>"},
            "`models used www.example.invalid @someone <b>`",
        ),
        ({"status": "a\n\n[l](https://e.invalid)\r"}, "`status a  [l](https://e.invalid) `"),
    ],
)
def test_details_the_agent_cli_reported_cannot_add_markup(
    details: dict[str, str], shown: str
) -> None:
    """Details added to no total are quoted: no link, autolink, mention, tag or code break."""
    said = session.Reported(tokens=session.Tokens(1, 2, 3, 4), details=details)
    report = scorecard.markdown(scorecard.card([_run("fix-bug", 1, PASS, reported=said)], "claude"))
    assert f"- fix-bug trial 1: {shown}" in report.splitlines()


def _gfm_cells(row: str) -> list[str]:
    """Split a table row into its cells as GitHub does.

    A backslash escapes the next character and any other pipe ends a cell (the GFM spec's
    table extension, as cmark-gfm's cell scanner reads it).
    """
    cells: list[str] = []
    cell, i = "", 0
    while i < len(row):
        if row[i] == "\\" and i + 1 < len(row):
            cell, i = cell + row[i : i + 2], i + 2
        elif row[i] == "|":
            cells, cell, i = [*cells, cell], "", i + 1
        else:
            cell, i = cell + row[i], i + 1
    return [c.strip() for c in [*cells, cell]][1:-1]


@pytest.mark.parametrize(
    "value",
    [
        "a\nb [l](https://e.invalid)",
        "a\n\n[l](https://e.invalid) <b>x</b>",
        "a\r\n|b",
        "a\\|b",
        "a\\\\|b",
        "a b\x00|c",
    ],
)
def test_a_reported_value_keeps_its_row_whole_and_its_code_span_closed(value: str) -> None:
    """Line breaks, control characters and backslashes before a pipe cannot break the row.

    Every report line stays one line, the row keeps its seven cells as GitHub splits them,
    and the model is one code span with nothing outside it, so no link or tag renders.
    """
    said = session.Reported(cli_version=value, model=value, tokens=session.Tokens(1, 2, 3, 4))
    report = scorecard.markdown(scorecard.card([_run("fix-bug", 1, PASS, reported=said)], "claude"))
    assert "\r" not in report and "\n\n\n" not in report and " " not in report
    row = next(r for r in report.splitlines() if r.startswith("| fix-bug | 1 |"))
    cells = _gfm_cells(row)
    assert len(cells) == 7, cells
    model = cells[4]
    assert model.startswith("`") and model.endswith("`") and model.count("`") == 2, model
    assert "\\\\" not in model and ("\\|" in model) == ("|" in value)
    version = next(r for r in report.splitlines() if r.startswith("- Agent CLI version: "))
    assert version.endswith("(1 trial(s): fix-bug trial 1)") and version.count("`") == 2
