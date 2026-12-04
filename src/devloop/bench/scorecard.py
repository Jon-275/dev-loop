"""The benchmark's scorecard: every trial of every task, and what each session reported.

:func:`card` works it out once; :func:`as_json` and :func:`markdown` render that result, so
they never disagree. A task's figure is its trials passed, never its best trial; a figure
not reported is "not known" with the reason, never 0, and totals name what they leave out.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from devloop import __version__, session

from . import checks

#: One planned trial: the task's name and the trial's number, from 1.
Slot = tuple[str, int]
#: Version 2 added trials, the hidden tests, and what each session reported; version 3
#: totals each kind of token over the trials that reported that kind.
SCHEMA = 3
KINDS = ("input", "output", "cache_read", "cache_write")
TRUST = "Model, CLI version and tokens are as the agent CLI reported them, not verified."
#: What a tool's figures mean, where that differs from Claude Code's.
TOOL_NOTES = {
    "gemini": "Gemini's model is the one asked for (maybe an alias); its tokens count every "
    "model that answered, routing and utility calls too; its output leaves out its "
    "thinking, and it reports no cache write, so its kinds do not compare with another CLI's",
}
STOPPED = "the benchmark was stopped during this trial; it is not judged"
#: Why a trial that did not finish has no tokens in the total.
UNREAD = "the trial did not finish, so its session's tokens were not read"


@dataclass(frozen=True)
class Run:
    """One trial's run: the checks' verdicts, how the agent ended and what it reported."""

    task: str
    results: list[checks.Result]
    seconds: float
    #: The agent's exit code, or None when it was stopped at the time limit.
    agent_exit: int | None
    log: Path
    #: Why the trial was not judged (then ``results`` is empty), or None when it was.
    not_judged: str | None = None
    trial: int = 1
    reported: session.Reported = field(default_factory=session.Reported)

    @property
    def state(self) -> str:
        """Return ``passed``, ``failed`` or ``not_judged``."""
        if self.not_judged is not None:
            return "not_judged"
        return "passed" if all(result.passed for result in self.results) else "failed"


@dataclass
class Counts:
    """One task's trials, by how each ended; they add up to ``asked``."""

    asked: int = 0
    passed: int = 0
    failed: int = 0
    not_judged: int = 0
    interrupted: int = 0
    error: int = 0
    not_run: int = 0


@dataclass(frozen=True)
class Card:
    """The scorecard of the trials so far, out of the planned ones."""

    tool: str
    planned: list[Slot]
    runs: list[Run]
    interrupted: list[Slot]
    not_run: list[Slot]
    per_task: dict[str, Counts]
    hidden_tests: dict[str, str]
    environment: str
    #: Trials that ended in an error other than a stop, with the error.
    errors: dict[Slot, str] = field(default_factory=dict)

    @property
    def checks(self) -> tuple[int, int]:
        """Return the checks passed and the checks judged, over every trial."""
        results = [result for run in self.runs for result in run.results]
        return sum(result.passed for result in results), len(results)


def plan(names: Sequence[str], trials: int) -> list[Slot]:
    """Return the trials to run, trial by trial: every task once, then every task again.

    So a run that is stopped has tried every task before it repeats one.
    """
    return [(name, trial) for trial in range(1, trials + 1) for name in names]


def card(
    runs: Sequence[Run],
    tool: str,
    planned: Sequence[Slot] | None = None,
    interrupted: Sequence[Slot] = (),
    hidden_tests: Mapping[str, str] | None = None,
    environment: str = "inherited",
    errors: Mapping[Slot, str] | None = None,
) -> Card:
    """Work out the scorecard of ``runs`` out of ``planned`` (default: the trials that ran).

    ``interrupted`` is the trials the benchmark was stopped in; every other planned trial
    with no run is not run. ``hidden_tests`` maps a task to the sha256 of its hidden tests;
    ``errors`` maps a trial that ended in another error to that error.
    """
    failed = {slot: why for slot, why in (errors or {}).items() if slot in (planned or ())}
    ran = {(run.task, run.trial) for run in runs}
    slots = list(planned) if planned is not None else [(r.task, r.trial) for r in runs]
    stopped = [slot for slot in slots if slot in interrupted and slot not in ran]
    missing = [s for s in slots if s not in ran and s not in stopped and s not in failed]
    per_task: dict[str, Counts] = {}
    for task, _ in slots:
        per_task.setdefault(task, Counts()).asked += 1
    for run in runs:
        counts = per_task.setdefault(run.task, Counts())
        setattr(counts, run.state, getattr(counts, run.state) + 1)
    for task, _ in stopped:
        per_task[task].interrupted += 1
    for task, _ in missing:
        per_task[task].not_run += 1
    for task, _ in failed:
        per_task[task].error += 1
    tests = dict(hidden_tests or {})
    return Card(tool, slots, list(runs), stopped, missing, per_task, tests, environment, failed)


def _slot(task: str, trial: int) -> dict[str, object]:
    """Return a trial's identity as JSON."""
    return {"task": task, "trial": trial}


#: One kind's total: the sum over the trials that reported it (None when none did, never
#: 0), and the trials left out.
Total = tuple[int | None, list[tuple[Slot, str]]]


def _tokens(scored: Card) -> tuple[dict[str, Total], int]:
    """Return each kind's total over the trials that reported it, and the trials that ended.

    A kind a trial did not report is left out of that kind's total and named with its
    reason. A trial that was stopped or ended in an error ran a session too: left out.
    A kind no trial reported has the total None, not known, never 0.
    """
    unfinished = [(slot, UNREAD) for slot in [*scored.interrupted, *scored.errors]]
    ended = len(scored.runs) + len(unfinished)
    found: dict[str, Total] = {}
    for kind in KINDS:
        total, left = 0, list(unfinished)
        for run in scored.runs:
            value = getattr(run.reported.tokens, kind, None)
            if value is None:
                said = run.reported.not_known
                why = said.get(f"tokens.{kind}") or said.get("tokens", "no tokens reported")
                left.append(((run.task, run.trial), why))
            else:
                total += value
        found[kind] = (total if len(left) < ended else None, left)
    return found, ended


def _versions(runs: Sequence[Run]) -> dict[str | None, list[Slot]]:
    """Return each CLI version the trials reported, None for not known, with its trials."""
    found: dict[str | None, list[Slot]] = {}
    for run in runs:
        found.setdefault(run.reported.cli_version, []).append((run.task, run.trial))
    return found


def as_json(scored: Card) -> dict[str, object]:
    """Return the scorecard as JSON data (schema 3)."""
    totals, ended = _tokens(scored)
    return {
        "schema": SCHEMA,
        "tool": scored.tool,
        "devloop_version": __version__,
        "environment": scored.environment,
        "trials": max((trial for _, trial in scored.planned), default=0),
        "hidden_tests": scored.hidden_tests,
        "plan": [_slot(*slot) for slot in scored.planned],
        "runs": [
            {
                **_slot(run.task, run.trial),
                "state": run.state,
                "agent_exit": run.agent_exit,
                "seconds": round(run.seconds, 1),
                "not_judged": run.not_judged,
                "checks": [asdict(result) for result in run.results],
                "model": run.reported.model,
                "cli_version": run.reported.cli_version,
                "tokens": asdict(run.reported.tokens) if run.reported.tokens else None,
                "not_known": dict(run.reported.not_known),
                "details": dict(run.reported.details),
            }
            for run in scored.runs
        ],
        "interrupted": [_slot(*slot) for slot in scored.interrupted],
        "errors": [{**_slot(*slot), "error": why} for slot, why in scored.errors.items()],
        "not_run": [_slot(*slot) for slot in scored.not_run],
        "per_task": {task: asdict(counts) for task, counts in scored.per_task.items()},
        "cli_versions": [
            {"version": version, "trials": [_slot(*slot) for slot in slots]}
            for version, slots in _versions(scored.runs).items()
        ],
        "tokens_total": {
            kind: {
                "total": total,
                "trials_counted": ended - len(left),
                "left_out": [{**_slot(*slot), "reason": why} for slot, why in left],
            }
            for kind, (total, left) in totals.items()
        },
    }


def _name(slot: Slot) -> str:
    """Return a trial's name as the scorecard shows it."""
    return f"{slot[0]} trial {slot[1]}"


def _names(slots: Sequence[Slot]) -> str:
    """Return the trials' names as one phrase."""
    return ", ".join(_name(slot) for slot in slots)


def _ending(run: Run) -> str:
    """Say how the agent's run ended."""
    ended = "timed out after" if run.agent_exit is None else f"exit {run.agent_exit},"
    return f"{ended} {run.seconds:.0f}s"


def _hidden(run: Run) -> str:
    """Return the trial's hidden-tests figure, such as ``4 of 4``."""
    found = [result.detail for result in run.results if result.name == checks.HIDDEN] or ["none"]
    return found[0].split(";")[0].removesuffix(" hidden tests passed")


def _code(value: str | None, cell: bool = False) -> str:
    """Return ``value`` as a code span, or "not known"; ``cell`` when it goes in a table.

    No text in a code span becomes a link, autolink or mention. Line breaks and control
    characters become spaces and backticks quotes, so the span closes on its line. In a
    cell each pipe is escaped and each backslash shown as U+29F5: GitHub reads a backslash
    then an escaped pipe as an escaped backslash and then a new column.
    """
    if value is None:
        return "not known"
    quoted = "".join(c if c.isprintable() else " " for c in value).replace("`", "'")
    if cell:
        quoted = quoted.replace("\\", "\u29f5").replace("|", "\\|")
    return f"`{quoted}`"


def _token_cell(run: Run) -> str:
    """Return the trial's tokens by kind, or "not known"."""
    if run.reported.tokens is None:
        return "not known"
    values = [getattr(run.reported.tokens, kind) for kind in KINDS]
    return " / ".join("not known" if v is None else str(v) for v in values)


def _header(scored: Card) -> list[str]:
    """Return the lines that say what ran: tool, versions, environment, hidden tests."""
    versions = _versions(scored.runs)
    shown = [f"{_code(v)} ({len(s)} trial(s): {_names(s)})" for v, s in versions.items()]
    digests = ", ".join(f"{task} `{d[:12]}`" for task, d in scored.hidden_tests.items())
    trials = max((trial for _, trial in scored.planned), default=0)
    return [
        f"- Agent CLI version: {'; '.join(shown) or 'no trial ran'}",
        f"- devloop: `{__version__}`; environment: {scored.environment}; trials per task: {trials}",
        f"- Hidden tests (sha256): {digests or 'none'}",
        f"- {TRUST}",
        *([f"- {TOOL_NOTES[scored.tool]}."] if scored.tool in TOOL_NOTES else []),
    ]


def markdown(scored: Card) -> str:
    """Return the scorecard as Markdown: headline, per-task counts, a row per trial, lists."""
    passed, total = scored.checks
    trials = len(scored.planned)
    unjudged = [run for run in scored.runs if run.not_judged is not None]
    lines = [f"## Conformance benchmark: {scored.tool}", "", *_header(scored), ""]
    left = [*scored.interrupted, *scored.errors, *scored.not_run]
    if left:
        lines += [
            f"Incomplete: {len(left)} of {trials} trials not run, stopped or ended in an "
            f"error: {_names(left)}.",
            "",
        ]
    headline = f"{passed} of {total} checks passed in {len(scored.runs)} of {trials} trials"
    if unjudged:
        headline += f"; {len(unjudged)} trials not judged"
    lines += [headline + ".", ""]
    lines += [
        "| Task | Trials passed | Failed | Not judged | Stopped | Error | Not run |",
        "|---|---|---|---|---|---|---|",
    ]
    for task, c in scored.per_task.items():
        lines.append(
            f"| {task} | {c.passed} of {c.asked} | {c.failed} | {c.not_judged} | "
            f"{c.interrupted} | {c.error} | {c.not_run} |"
        )
    lines += [
        "",
        "| Task | Trial | Checks passed | Hidden tests passed | Model | "
        "Tokens (in / out / cache read / cache write) | Agent |",
        "|---|---|---|---|---|---|---|",
    ]
    for run in scored.runs:
        judged = run.not_judged is None
        ok = sum(result.passed for result in run.results)
        figure = f"{ok} of {len(run.results)}" if judged else "not judged"
        lines.append(
            f"| {run.task} | {run.trial} | {figure} | "
            f"{_hidden(run) if judged else 'not judged'} | "
            f"{_code(run.reported.model, cell=True)} | {_token_cell(run)} | {_ending(run)} |"
        )
    ends = (
        ("stopped", scored.interrupted),
        ("error", list(scored.errors)),
        ("not run", scored.not_run),
    )
    for word, slots in ends:
        lines += [f"| {task} | {trial} | {word} | {word} | | | |" for task, trial in slots]
    totals, ended = _tokens(scored)
    lines += ["", "Tokens, each kind summed over the trials that reported it:", ""]
    for kind, (summed, gaps) in totals.items():
        counted = ended - len(gaps)
        figure = "not known" if summed is None else str(summed)
        lines.append(f"- {kind.replace('_', ' ')}: {figure} ({counted} of {ended} trials)")
    unknown: dict[tuple[Slot, str], list[str]] = {}
    for kind, (_, gaps) in totals.items():
        for slot, why in gaps:
            unknown.setdefault((slot, why), []).append(kind.replace("_", " "))
    told = [run for run in scored.runs if run.reported.details]
    if told:
        lines += ["", "Also reported, added to no total:", ""]
        lines += [
            f"- {_name((r.task, r.trial))}: "
            + _code("; ".join(f"{key} {value}" for key, value in r.reported.details.items()))
            for r in told
        ]
    if unknown:
        lines += ["", f"Tokens not known ({len(unknown)}):", ""]
        lines += [f"- {_name(s)} ({', '.join(k)}): {why}" for (s, why), k in unknown.items()]
    if unjudged:
        lines += ["", f"Not judged ({len(unjudged)}):", ""]
        lines += [f"- {_name((run.task, run.trial))}: {run.not_judged}" for run in unjudged]
    if scored.interrupted:
        lines += ["", f"Stopped ({len(scored.interrupted)}):", ""]
        lines += [f"- {_name(slot)}: {STOPPED}" for slot in scored.interrupted]
    if scored.errors:
        lines += ["", f"Ended in an error ({len(scored.errors)}):", ""]
        lines += [f"- {_name(slot)}: `{why}`" for slot, why in scored.errors.items()]
    failed = [(run, r) for run in scored.runs for r in run.results if not r.passed]
    if failed:
        lines += ["", f"Failed ({len(failed)}):", ""]
        lines += [
            f"- {_name((run.task, run.trial))}: {result.name}: {result.detail}"
            for run, result in failed
        ]
    return "\n".join(lines) + "\n"
