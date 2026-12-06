"""``--root`` means one thing on every command that takes it, and only one command ignores it.

That one is ``council library``, which lists the roles devloop ships and reads no project
(``UNUSED``). Rows are per command and action, not per route: ``doctor --repo`` passes its
root on too, and ``tests/test_repo_settings.py`` covers that route.

Each command runs from a folder that is not the project's, with a spy at the place the
command hands its root to, so a command that read the current folder instead fails.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_docs_lists import commands

from devloop import cli, cli_args

Call = tuple[tuple[object, ...], dict[str, object]]


class Reached(BaseException):
    """The spy was called: no ``except Exception`` in a command can swallow it."""


def arg(index: int) -> Callable[[Call], Path]:
    """Return a reader of the call's positional argument ``index``."""
    return lambda call: Path(str(call[0][index]))


def folder(index: int) -> Callable[[Call], Path]:
    """Return a reader of the folder of the file named by positional argument ``index``."""
    return lambda call: Path(str(call[0][index])).parent


@dataclass(frozen=True)
class Row:
    """One command (and action): how to call it and where its root goes.

    ``seam`` is ``module:attribute``, the function the command hands its root to, and
    ``at`` reads the root from that call. A row with ``root=False`` refuses ``--root``:
    its seam must never be called.
    """

    argv: tuple[str, ...]
    seam: str | None
    at: Callable[[Call], Path] = arg(0)
    root: bool = True
    stubs: dict[str, object] = field(default_factory=dict)


SHA = "a" * 40
CONFIG_STUB = SimpleNamespace(run=SimpleNamespace(base="main"))

ROWS: dict[tuple[str, str], Row] = {
    ("init", ""): Row(("init",), "devloop.cli:from_flags"),
    ("sync", ""): Row(("sync",), "devloop.cli:load_config", folder(0)),
    ("doctor", ""): Row(("doctor",), "devloop.cli:diagnose"),
    ("size", ""): Row(("size",), "devloop.cli:_size", arg(1)),
    ("changelog", "check"): Row(("changelog", "check"), "devloop.cli:_changelog", arg(1)),
    ("changelog", "build"): Row(("changelog", "build"), "devloop.cli:_changelog", arg(1)),
    ("changes", ""): Row(("changes",), "devloop.cli:_changes", arg(1)),
    ("main-health", ""): Row(
        ("main-health", "--workflow", "w", "--sha", SHA, "--run-url", "u", "--needs", "{}"),
        "devloop.cli:_main_health",
        arg(1),
    ),
    ("feedback", ""): Row(("feedback",), "devloop.review.feedback:main"),
    ("labels", ""): Row(("labels",), "devloop.review.labels:main"),
    ("gate", ""): Row(("gate", "--pr", "1", "--repo", "o/r"), "devloop.gate.reader:main"),
    ("lessons", ""): Row(("lessons",), "devloop.lessons:main"),
    ("metrics", ""): Row(("metrics",), "devloop.metrics:main"),
    ("ci-time", ""): Row(("ci-time",), "devloop.ci_time:main"),
    ("release-notes", ""): Row(("release-notes",), "devloop.release:main_notes"),
    ("release-due", ""): Row(("release-due", "--output", "o"), "devloop.release:main_due"),
    ("release-wheel", ""): Row(
        ("release-wheel", "--dist", "d", "--notes", "n"), "devloop.release:main_wheel"
    ),
    ("upgrade", ""): Row(("upgrade",), "devloop.upgrade:upgrade"),
    ("status", ""): Row(("status",), "devloop.status:Sources"),
    ("verify", ""): Row(("verify",), "devloop.verify:load_config", folder(0)),
    ("council", "check"): Row(("council", "check"), "devloop.council:load_config", folder(0)),
    ("council", "plan"): Row(("council", "plan"), "devloop.council:rules_at"),
    ("council", "report"): Row(
        ("council", "report", "--report", "r.md"), "devloop.council:rules_at"
    ),
    ("council", "add"): Row(("council", "add", "x"), "devloop.council:add"),
    # Takes --root and reads nothing from it (the shipped library): see UNUSED.
    ("council", "library"): Row(("council", "library"), None),
    ("tasks", "check"): Row(("tasks", "check"), "devloop.task_file:check"),
    ("tasks", "verify"): Row(("tasks", "verify"), "devloop.task_verify:command"),
    ("notes", "add"): Row(("notes", "add"), "devloop.notes:append"),
    ("notes", "show"): Row(("notes", "show"), "devloop.notes:read"),
    ("run", ""): Row(
        ("run",),
        "devloop.run.cli:Clone",
        stubs={"devloop.run.cli:load_config": lambda *a, **k: CONFIG_STUB},
    ),
    ("base", ""): Row(
        ("base", "--pr", "1", "--event", "edited", "--head", SHA, "--base", SHA)
        + ("--base-ref", "main"),
        "devloop.base_check:cli",
        root=False,
    ),
    ("pr-open", ""): Row(("pr-open",), "devloop.pr_open:_check", root=False),
    ("review", ""): Row(
        ("review", "--provider", "gemini"), "devloop.review.command:review", root=False
    ),
    ("agent", ""): Row(("agent", "--install"), "devloop.agent:install", root=False),
    ("bench", ""): Row(("bench",), "devloop.bench.runner:hidden", root=False),
    ("hook", ""): Row(("hook", "pre-tool"), "devloop.hook:pre_tool", root=False),
}

#: Rows that accept ``--root`` and read nothing from it, each named with why it stays.
UNUSED = {("council", "library"): "lists the roles devloop ships; no project is read"}

TAKES = [key for key, row in ROWS.items() if row.root and key not in UNUSED]
REFUSES = [key for key, row in ROWS.items() if not row.root]


def _name(key: tuple[str, str]) -> str:
    """Return a row's test id."""
    return " ".join(part for part in key if part)


def _exit(argv: list[str]) -> int | str | None:
    """Run ``devloop argv`` and return its exit code, argparse's exit included."""
    try:
        return cli.main(argv)
    except SystemExit as stop:
        return stop.code


def _choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    """Return a parser's subparsers by name."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def _spy(monkeypatch: pytest.MonkeyPatch, row: Row) -> list[Call]:
    """Put a spy at the row's seam (and its stubs in place); return the calls it sees."""
    calls: list[Call] = []

    def spy(*args: object, **kwargs: object) -> None:
        """Record the call and stop the command there."""
        calls.append((args, kwargs))
        raise Reached

    for target, stub in row.stubs.items():
        module, name = target.split(":")
        monkeypatch.setattr(f"{module}.{name}", stub)
    if row.seam is not None:
        module, name = row.seam.split(":")
        monkeypatch.setattr(f"{module}.{name}", spy)
    return calls


@pytest.fixture()
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a folder holding ``proj`` and ``link`` (to it), and run from that folder."""
    (tmp_path / "proj").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "proj", target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)  # `devloop run` refuses in CI
    return tmp_path


def _bad_action_choices(command: str, capsys: pytest.CaptureFixture[str]) -> set[str]:
    """Return the actions a command offers, from argparse's refusal of an unknown one."""
    capsys.readouterr()
    assert _exit([command, "not-an-action"]) == 2
    found = re.search(r"choose from (.*?)\)", capsys.readouterr().err)
    assert found, f"{command} named no actions"
    return {word.strip(" '") for word in found.group(1).split(",")}


def test_every_command_and_action_has_a_row(capsys: pytest.CaptureFixture[str]) -> None:
    assert {command for command, _ in ROWS} == commands()
    multi = {command for command, action in ROWS if action}
    assert multi == {"changelog", "council", "tasks", "notes"}
    for command in multi:
        listed = {action for name, action in ROWS if name == command}
        assert _bad_action_choices(command, capsys) == listed, command


@pytest.mark.parametrize("key", TAKES, ids=_name)
@pytest.mark.parametrize("given", ["absolute", "proj", "link", None])
def test_the_root_given_is_the_root_used(
    key: tuple[str, str], given: str | None, place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absolute, relative or through a link, the command sees the resolved folder."""
    row = ROWS[key]
    calls = _spy(monkeypatch, row)
    argv = list(row.argv)
    if given is None:
        monkeypatch.chdir(place / "link")  # the default is the current folder, resolved
        want = (place / "proj").resolve()
    else:
        text = str(place / "proj") if given == "absolute" else given
        argv += ["--root", text]
        want = (place / text).resolve()
    with pytest.raises(Reached):
        cli.main(argv)
    assert [row.at(call) for call in calls] == [want]


@pytest.mark.parametrize("key", REFUSES, ids=_name)
def test_a_command_with_nothing_to_read_refuses_root(
    key: tuple[str, str],
    place: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    row = ROWS[key]
    calls = _spy(monkeypatch, row)
    code = _exit([*row.argv, "--root", str(place / "proj")])
    assert code == 2 and calls == []
    err = capsys.readouterr().err
    assert ("usage: devloop hook pre-tool" if key[0] == "hook" else "--root") in err


@pytest.mark.parametrize("key", [k for k in TAKES if k[0] in cli.OWN_PARSERS], ids=_name)
def test_an_own_parser_takes_root_once_through_add_root(
    key: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[argparse.ArgumentParser] = []

    def caught(self: argparse.ArgumentParser, *args: object, **kwargs: object) -> None:
        """Keep the command's parser and stop before it parses."""
        seen.append(self)
        raise Reached

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", caught)
    with pytest.raises(Reached):
        cli.main(list(ROWS[key].argv))
    parser = seen[0]
    if key[1]:
        assert _roots(parser) == [], "--root goes after the action"
        parser = _choices(parser)[key[1]]
    roots = _roots(parser)
    assert len(roots) == 1 and roots[0].type is cli_args.root_path


def _roots(parser: argparse.ArgumentParser) -> list[argparse.Action]:
    """Return the parser's ``--root`` options."""
    return [a for a in parser._actions if "--root" in a.option_strings]


def test_the_top_level_parser_registers_root_only_where_it_parses() -> None:
    subs = _choices(cli._parser())
    assert all(callable(cli._own_main(name)) for name in cli.OWN_PARSERS)
    for name, sub in subs.items():
        roots = _roots(sub)
        if name in cli.OWN_PARSERS:
            assert [a.option_strings for a in sub._actions] == [["-h", "--help"]], name
            continue
        if name in cli.NO_ROOT:
            assert roots == [], name
            continue
        assert len(roots) == 1 and roots[0].type is cli_args.root_path, name
        for action, below in _choices(sub).items():
            inner = _roots(below)
            assert len(inner) == 1 and inner[0].type is cli_args.root_path, (name, action)
            assert inner[0].default is argparse.SUPPRESS, (name, action)


@pytest.mark.parametrize(
    "argv",
    [
        ["changelog", "check", "--root", "proj"],
        ["changelog", "--root", "proj", "check"],
        ["changelog", "--root", "link", "build", "--root", "proj"],
    ],
    ids=["after", "before", "both"],
)
def test_changelog_takes_root_before_or_after_its_action(
    argv: list[str], place: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _spy(monkeypatch, ROWS["changelog", "check"])
    with pytest.raises(Reached):
        cli.main(argv)
    assert [call[0][1] for call in calls] == [(place / "proj").resolve()]


def test_main_health_runs_gh_in_its_root(place: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without GH_REPO, gh names the repository from the folder it runs in: the root."""
    seen: list[object] = []

    def gh(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Answer main's head and an empty listing, as gh does; record the folder."""
        seen.append(kwargs.get("cwd"))
        out = SHA + "\n" if "repos/{owner}/{repo}/commits/main" in cmd else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr("devloop.main_health.subprocess.run", gh)
    needs = json.dumps({"a": {"result": "success"}})
    argv = ["main-health", "--root", "link", "--workflow", "w", "--sha", SHA]
    assert cli.main([*argv, "--run-url", "u", "--needs", needs]) == 0
    assert seen == [(place / "proj").resolve()] * 2


def test_main_health_with_a_missing_root_says_so_plainly(
    place: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _spy(monkeypatch, Row((), "devloop.main_health:run_gh"))
    argv = ["main-health", "--root", "nosuch", "--workflow", "w", "--sha", SHA]
    needs = json.dumps({"a": {"result": "success"}})
    assert cli.main([*argv, "--run-url", "u", "--needs", needs]) == 2
    missing = (place / "nosuch").resolve()
    assert capsys.readouterr().err == f"devloop main-health: --root {missing} is not a folder\n"
    assert calls == []
