"""The ``devloop`` command line.

Exit codes: 0 success (or a report without ``--check``), 1 a check failed, 2 the
command could not run (bad configuration or sources), 3 nothing failed but something
could not be judged (``doctor --repo``).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import traceback
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path

from devloop import __version__, changelog, changes, job_log, main_health
from devloop.cli_args import add_root
from devloop.config import CONFIG_FILE, Config, ConfigError, load_config
from devloop.doctor import diagnose
from devloop.git import GitTimeout, failure
from devloop.init import CALLERS, from_flags
from devloop.merge_rev import PR_EVENTS, merge_doubt
from devloop.rules import base_config
from devloop.run.api import Stopped
from devloop.size import run as run_size
from devloop.sync import Change, SyncError, apply

#: What ``--merge`` does on ``changes`` and ``changelog check``.
MERGE_HELP = "in CI, read the pull request's merge REV as git objects, not the working tree"
CONFIG_FROM_HELP = (
    "in CI, read devloop.toml from this base revision (HEAD^1 on a merge ref), "
    "so a pull request is not judged by rules it changed"
)

#: The commands that parse their own arguments, each run by :func:`_own_main`. The
#: top-level parser lists them for ``devloop --help`` and gives them no options.
OWN_PARSERS = frozenset(
    {
        "pr-open",
        "hook",
        "agent",
        "council",
        "bench",
        "notes",
        "run",
        "tasks",
        "upgrade",
        "status",
        "verify",
        "review",
    }
)
#: Commands the top-level parser parses that read nothing from a project, so take no root.
NO_ROOT = frozenset({"base"})


def _revision(text: str) -> str:
    """Return ``text`` for ``--merge``; refuse one git would read as an option, or empty."""
    if not text or text.startswith("-"):
        raise argparse.ArgumentTypeError(f"{text!r} is not a revision")
    return text


def _merge_doubt(root: Path, rev: str) -> str:
    """Return why ``rev`` is not the event's pull request's merge, or ""; a git error is one."""
    try:
        return merge_doubt(root, rev, os.environ.get("GITHUB_EVENT_PATH"))
    except (OSError, subprocess.CalledProcessError) as error:
        return f"git could not read {rev} ({failure(error)})."


def _parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(
        prog="devloop", description="A standard review and delivery loop across coding agents."
    )
    parser.add_argument("--version", action="version", version=f"devloop {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("init", "write devloop.toml if absent and render the layout for every tool"),
        ("sync", "re-render AGENTS.md blocks, skills and adapters from their sources"),
        ("doctor", "check the project is set up and nothing has drifted"),
        ("upgrade", "move every devloop pin to the installed release and re-render"),
        ("size", "report a pull request's size (or, with --base, a branch's) against pr.max_lines"),
        ("verify", "run every local gate the way CI does, one result line each (not tasks verify)"),
        ("changelog", "check changelog fragments, or build them into the changelog"),
        ("changes", "say which tests a push runs: documents only, a selection, or all"),
        ("pr-open", "refuse a push to a branch whose PR already merged or closed"),
        ("main-health", "on a push to main, open or close the workflow's 'main is red' issue"),
        ("review", "review a pull request with a model and post each finding as a thread"),
        ("feedback", "collect accepted and rejected review findings into review.feedback"),
        ("labels", "in CI, check every review finding on a pull request has a labelled reply"),
        ("gate", "in CI, post the one merge status of a pull request: its lane and its reviews"),
        ("base", "in CI, say whether a head's checks ran against a base the current one contains"),
        ("lessons", "rank the bug classes review found and write the lessons and rules"),
        ("metrics", "measure the review loop over the pull requests merged in a window"),
        ("ci-time", "show how much of recent CI job time was waiting for a runner, not running"),
        ("agent", "add an opted-in commit trailer or install its commit-msg hook"),
        ("hook", "pre-tool: refuse a tool call [agents.permissions] does not allow"),
        ("council", "check the council's role cards, or plan which roles review a change"),
        ("bench", "run a coding agent on the conformance benchmark's tasks (local only)"),
        ("notes", "add to or show the branch's hand-off notes (never committed)"),
        ("tasks", "check a plan's task file, or run its acceptance commands (local only)"),
        ("status", "one screen to start a session: task, pull request, checks, threads, note"),
        ("run", "work through the task file with an agent, to merged pull requests (local only)"),
        ("release-notes", "print a version's section of the changelog, as its release notes"),
        ("release-due", "in CI, say whether a push to main is a new version to tag and publish"),
        ("release-wheel", "in CI, record the wheel built for a release: its hash and pin line"),
    ):
        sub = commands.add_parser(name, help=text)
        if name in OWN_PARSERS:
            continue
        if name not in NO_ROOT:
            add_root(sub)
        if name == "init":
            known = ", ".join(CALLERS)
            sub.add_argument("--callers", help=f"also write these caller workflows: {known}")
            sub.add_argument("--ref", help="the devloop commit (or release tag) they call")
            sub.add_argument("--default-branch", help="the default branch, where a caller names it")
            sub.add_argument("--reviewers", help="the model reviewers: gemini,other=SECRET_NAME")
        if name == "doctor":
            sub.add_argument("--check", action="store_true", help="exit 1 on any problem")
            sub.add_argument(
                "--repo",
                metavar="OWNER/NAME",
                help="instead, compare the repository's GitHub settings with [github] (read-only)",
            )
            sub.add_argument("--json", action="store_true", help="with --repo, print records")
            sub.add_argument(
                "--informational",
                action="append",
                choices=["pull_request_target_allowed"],
                default=[],
                help="with --repo, report this line but leave it out of the exit when not judged",
            )
        if name in ("size", "changes"):
            event = os.environ.get("GITHUB_EVENT_NAME", "")
            sub.add_argument("--event", default=event, help="github.event_name")
            sub.add_argument("--config-from", metavar="REV", help=CONFIG_FROM_HELP)
        if name == "size":
            sub.add_argument("--base", help="measure this branch locally from where it left BASE")
            sub.add_argument(
                "--merge",
                metavar="REV",
                default="HEAD",
                help="in CI, measure the pull request's merge REV instead of HEAD",
            )
        if name == "changes":
            sub.add_argument("--merge", metavar="REV", type=_revision, help=MERGE_HELP)
            sub.add_argument("--local", action="store_true", help="preview the working tree")
            sub.add_argument("--base", help="with --local: compare with where it left BASE")
            sub.add_argument("--selection", type=Path, help="write the selected test files here")
        if name == "lessons":
            notes = os.environ.get("REVIEW_NOTES_DIR") or None
            sub.add_argument("--notes", type=Path, default=notes, help="council notes folder")
        if name == "metrics":
            sub.add_argument("--days", type=int, default=7, help="the window, in days")
            sub.add_argument("--json", type=Path, default=None, help="also write the figures")
        if name == "ci-time":
            sub.add_argument("--repo", help="owner/name (default: GITHUB_REPOSITORY or origin)")
            sub.add_argument("--runs", type=int, default=20, help="completed runs to read")
            sub.add_argument("--workflow", help="only this workflow file, such as ci.yml")
        if name == "release-notes":
            sub.add_argument("--version", help="X.Y.Z (default: the version in pyproject.toml)")
        if name == "release-due":
            sub.add_argument("--output", required=True, type=Path, help="write the notes here")
        if name == "release-wheel":
            sub.add_argument("--dist", required=True, type=Path, help="the folder of the build")
            sub.add_argument("--notes", required=True, type=Path, help="add the pin line here")
        if name == "gate":
            sub.add_argument("--pr", required=True, type=int, help="the pull request number")
            sub.add_argument("--repo", required=True, help="owner/name")
            sub.add_argument("--run-url", default="", help="the run's URL, linked from the status")
            sub.add_argument(
                "--context",
                default=None,
                help="the status name the workflow expects; do not start if gate.context differs",
            )
        if name == "base":
            sub.add_argument("--pr", required=True, type=int, help="the pull request number")
            from devloop.base_check import EVENTS

            sub.add_argument("--event", required=True, choices=EVENTS, help="the event's action")
            sub.add_argument("--head", required=True, help="the event's head commit")
            sub.add_argument("--base", required=True, help="the event's base commit")
            sub.add_argument("--base-ref", required=True, help="the event's base branch")
            sub.add_argument("--repo", default="", help="owner/name (default: GITHUB_REPOSITORY)")
            sub.add_argument("--run-url", default="", help="the run's URL, linked from the status")
        if name == "main-health":
            sub.add_argument("--workflow", required=True, help="the workflow's name")
            sub.add_argument("--sha", required=True, help="the commit the run tested")
            sub.add_argument("--run-url", required=True, help="the run's URL")
            sub.add_argument("--needs", required=True, help="toJSON(needs)")
        if name == "changelog":
            actions = sub.add_subparsers(dest="action", required=True)
            check = actions.add_parser("check", help="validate the fragments")
            check.add_argument("--pr", action="store_true", help="note code with no entry")
            check.add_argument("--config-from", metavar="REV", help=CONFIG_FROM_HELP)
            check.add_argument("--merge", metavar="REV", type=_revision, help=MERGE_HELP)
            build = actions.add_parser("build", help="move the fragments into the changelog")
            build.add_argument("--dry-run", action="store_true", help="print, write nothing")
            for action in (check, build):
                add_root(action, inherited=True)
    return parser


def _main_health(args: argparse.Namespace, root: Path) -> int:
    """Bring the workflow's main-red issue in line with this run, with gh run in ``root``.

    Without ``GH_REPO``, gh names the repository from the remote of the folder it runs in.
    """
    try:
        needs = json.loads(args.needs)
    except ValueError:
        needs = None
    if (
        not isinstance(needs, dict)
        or not needs
        or not all(isinstance(job, dict) for job in needs.values())
    ):
        print(
            "devloop: --needs has no job results; list the workflow's jobs in needs",
            file=sys.stderr,
        )
        return 2
    try:
        gh = partial(main_health.run_gh, cwd=root)
        done = main_health.report(gh, args.workflow, args.sha, args.run_url, needs)
    except subprocess.CalledProcessError as exc:
        reason = (exc.stderr or "").strip().splitlines()
        command = " ".join(exc.cmd[:2]) if isinstance(exc.cmd, list) else "gh"
        print(f"devloop: {command} failed: {reason[0] if reason else exc}", file=sys.stderr)
        return 2
    print(f"{args.workflow} at {args.sha[:12]}: {done}")
    return 0


def _rules(root: Path, rev: str | None) -> Config:
    """Return the configuration that judges the change: the base's at ``rev`` when given.

    Without ``rev`` it is the working tree's file, as a local run reads it. A base with
    no ``devloop.toml`` falls back to the working tree's and prints that it did.
    """
    if rev is None:
        return load_config(root / CONFIG_FILE)
    config, note = base_config(root, rev)
    if note:
        print(note)
    return config


def _write_changes(values: Mapping[str, str]) -> None:
    """Write the ``changes`` outputs to the GitHub Actions output, or print them."""
    lines = [f"{key}={value}" for key, value in values.items()]
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    else:
        print("\n".join(lines))


def _changes_not_judged(doubt: str) -> int:
    """Answer "code changed" for a merge that is not judged, and return 3 so the check fails."""
    from devloop.scope import outputs
    from devloop.selection import Scope

    print(f"devloop changes: not judged: {doubt} Every check runs.")
    _write_changes(outputs(Scope("full", doubt), []))
    return 3


def _changes(args: argparse.Namespace, root: Path) -> int:
    """Write the scope of a push for GitHub Actions; 0 unless it is not judged.

    On a pull request, ``--config-from`` reads the rules from the base. If they cannot
    be read the answer is "code changed" and the exit code is 2: never docs-only, never
    a selection. With ``--merge``, any doubt about the merge or a git error answers
    "code changed" and exits 3, not judged. ``--local --base REV`` prints the working
    tree's scope as a preview.
    """
    from devloop import scope as push_scope

    if args.local:
        if os.environ.get("GITHUB_ACTIONS"):
            print(
                "devloop changes: --local is a preview; in CI, read the merge ref", file=sys.stderr
            )
            return 2
        if args.base is None:
            print("devloop changes: --local needs --base REV", file=sys.stderr)
            return 2
        found = push_scope.local(root, args.base, load_config(root / CONFIG_FILE))
        if args.selection is not None:
            args.selection.write_text("".join(f"{p}\n" for p in found.selected), encoding="utf-8")
        print(push_scope.summary(found, plain=True), end="")
        if found.kind == "selected":
            print("Run: python -m pytest " + " ".join(found.selected))
        return 0
    doubt = "" if args.merge is None else _merge_doubt(root, args.merge)
    if doubt:  # never docs-only, never a selection, and the check fails
        return _changes_not_judged(doubt)
    on_pr = args.event in PR_EVENTS  # no other event is ever docs-only or selected
    from_base = on_pr and args.config_from is not None
    try:
        if from_base:
            config, note = base_config(root, args.config_from)
            if note:
                print(note)
                from_base = False
        else:
            config = load_config(root / CONFIG_FILE)
    except ConfigError:
        if from_base:
            _write_changes({"code": "true", "doc_tests": "", "scope": "full"})
        raise
    try:  # without --merge, a git error is already "full"; with it, not judged
        found = push_scope.for_pull_request(args.event, root, config, from_base, args.merge)
        tests = changes.doc_tests(root, config.docs, args.merge) if found.kind == "docs" else []
    except (OSError, subprocess.CalledProcessError) as error:
        return _changes_not_judged(f"git could not read {args.merge} ({failure(error)}).")
    except ValueError as error:  # --merge with [checks]
        return _changes_not_judged(f"{error}.")
    print(push_scope.summary(found), end="")
    if found.kind == "docs":
        print(f"The {len(tests)} test files that read documents still run.")
    if args.selection is not None:
        args.selection.write_text("".join(f"{p}\n" for p in found.selected), encoding="utf-8")
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write(push_scope.summary(found))
    _write_changes(push_scope.outputs(found, tests))
    return 0


def _changelog(args: argparse.Namespace, root: Path) -> int:
    """Check or build the changelog fragments; 1 for invalid ones, 3 for a merge not judged."""
    if args.action == "build":
        log = load_config(root / CONFIG_FILE).changelog
        try:
            result = changelog.build(root, log, dry_run=args.dry_run)
        except ValueError as exc:
            print(f"devloop changelog: {exc}", file=sys.stderr)
            return 1
        if args.dry_run:
            print(result, end="")
        return 0
    log = _rules(root, args.config_from).changelog
    doubt = "" if args.merge is None else _merge_doubt(root, args.merge)
    errors: list[str] = []
    count = 0
    if not doubt:
        try:
            errors = changelog.check(root, log, args.merge)
            count = len(changelog.listed(root, log, args.merge))
        except (GitTimeout, subprocess.CalledProcessError) as exc:
            doubt = f"git could not read the fragments ({failure(exc)})."
    if doubt:
        print(job_log.error("Changelog", f"not judged: {doubt}"), file=sys.stderr)
        return 3
    for error in errors:
        print(job_log.error("Changelog fragment", error), file=sys.stderr)
    if not errors:
        print(f"devloop changelog: {count} fragment(s) valid.")
    if args.pr:
        try:
            changed = changelog.changed_files(root, args.merge or "HEAD")
        except (OSError, UnicodeDecodeError, subprocess.CalledProcessError) as exc:
            changed = None
            print(f"devloop changelog: cannot read the change ({exc}); skipping the note.")
        if changed is not None and changelog.needs_entry(changed, log):
            note = (
                "This pull request changes code but adds no "
                f"{log.dir}/<slug>.<section>.md fragment (see {log.dir}/README.md)."
            )
            print(job_log.notice("Changelog", note))
    return 1 if errors else 0


def _summary(title: str, lines: list[str]) -> None:
    """Append ``lines`` to the GitHub Actions step summary, when there is one."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"## {title}\n\n```\n" + "\n".join(lines) + "\n```\n")


def _size(args: argparse.Namespace, root: Path) -> int:
    """Print the PR's size; 1 for an unapproved oversize PR, 3 when it is not judged."""
    config = _rules(root, args.config_from)
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    code, lines = run_size(args.event, event_path, root, config, os.environ, args.base, args.merge)
    print("\n".join(lines))
    if code:
        print(job_log.error("PR size", lines[-1]), file=sys.stderr)
    _summary("PR size", lines)
    return code


def _report(changes: list[Change]) -> None:
    """Print each change, or that there was nothing to do."""
    for change in changes:
        print(f"{change.action} {change.path}")
    if not changes:
        print("up to date")


def _own_main(name: str) -> Callable[[list[str]], int]:
    """Return the function that parses and runs the command ``name`` of OWN_PARSERS.

    Each is imported only when its command runs, by name in the source, so the scan
    for modules that open a connection reads every import.
    """
    if name == "pr-open":
        from devloop.pr_open import main as pr_open_main

        return pr_open_main
    if name == "hook":
        from devloop.hook import main as hook_main

        return hook_main
    if name == "agent":
        from devloop.agent import main as agent_main

        return agent_main
    if name == "council":
        from devloop.council import main as council_main

        return council_main
    if name == "bench":
        from devloop.bench.runner import main as bench_main

        return bench_main
    if name == "notes":
        from devloop.notes import main as notes_main

        return notes_main
    if name == "run":
        from devloop.run.cli import main as run_main

        return run_main
    if name == "tasks":
        from devloop.task_file import main as tasks_main

        return tasks_main
    if name == "upgrade":
        from devloop.upgrade import main as upgrade_main

        return upgrade_main
    if name == "status":
        from devloop.status import main as status_main

        return status_main
    if name == "verify":
        from devloop.verify import main as verify_main

        return verify_main
    if name == "review":
        from devloop.review.command import main as review_main

        return review_main
    raise ValueError(f"{name} is not a command that parses its own arguments")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return its exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] and argv[0] in OWN_PARSERS:
        return _own_main(argv[0])(argv[1:])
    args = _parser().parse_args(argv)
    if args.command == "base":
        from devloop.base_check import cli as base_cli

        return base_cli(args)
    root: Path = args.root
    if args.command == "feedback":
        from devloop.review.feedback import main as feedback_main

        return feedback_main(root, os.environ)
    if args.command == "labels":
        from devloop.review.labels import main as labels_main

        return labels_main(root, os.environ)
    if args.command == "gate":
        from devloop.gate.reader import main as gate_main

        return gate_main(root, args.repo, args.pr, args.run_url, os.environ, args.context)
    if args.command in ("release-notes", "release-due", "release-wheel"):
        from devloop import release

        try:
            if args.command == "release-notes":
                return release.main_notes(root, args.version)
            if args.command == "release-wheel":
                return release.main_wheel(root, args.dist, args.notes, os.environ)
            return release.main_due(root, args.output, os.environ)
        except ConfigError as exc:
            print(f"devloop: {exc}", file=sys.stderr)
            return 2
    if args.command == "lessons":
        from devloop.lessons import main as lessons_main

        return lessons_main(root, args.notes)
    if args.command == "metrics":
        from devloop.metrics import main as metrics_main

        return metrics_main(root, args.days, args.json, os.environ)
    if args.command == "ci-time":
        from devloop.ci_time import main as ci_time_main

        say = partial(print, file=sys.stderr)
        return ci_time_main(root, args.repo, args.runs, args.workflow, os.environ, err=say)
    if args.command == "doctor" and (args.repo is not None or args.json or args.informational):
        if args.repo is None:
            print("devloop doctor: --json and --informational need --repo", file=sys.stderr)
            return 2
        from devloop.repo_settings import main as settings_main

        return settings_main(
            root, args.repo, args.json, os.environ, informational=frozenset(args.informational)
        )
    try:
        if args.command == "init":
            outcome = from_flags(root, args.callers, args.ref, args.default_branch, args.reviewers)
            _report(outcome.changes)
            for note in outcome.notes:
                print(f"note: {note}")
        elif args.command == "sync":
            config = load_config(root / CONFIG_FILE)
            _report(apply(root, config))
            if config.agents.permissions is not None:  # what would get round them
                from devloop.hook import git_warnings
                from devloop.hook.settings import project_warnings

                for warning in [*git_warnings(root), *project_warnings(root, config)]:
                    print(f"warning: {warning}")
        elif args.command == "size":
            return _size(args, root)
        elif args.command == "changelog":
            return _changelog(args, root)
        elif args.command == "changes":
            return _changes(args, root)
        elif args.command == "main-health":
            if not root.is_dir():  # gh runs there; say so plainly, not as an OSError
                print(f"devloop main-health: --root {root} is not a folder", file=sys.stderr)
                return 2
            return _main_health(args, root)
        else:
            problems = diagnose(root)
            from devloop.council import warnings

            for warning in warnings(root):
                print(f"warning: {warning}")
            for problem in problems:
                print(f"problem: {problem}")
            print(f"{len(problems)} problem(s) found" if problems else "healthy")
            return 1 if problems and args.check else 0
    except (ConfigError, SyncError) as exc:
        print(f"devloop: {exc}", file=sys.stderr)
        return 2
    except UnicodeDecodeError as exc:
        print(f"devloop: a project file is not UTF-8 text: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"devloop: {exc}", file=sys.stderr)
        return 2
    return 0


def entry(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Run the command line as a process does, and return its exit code.

    In GitHub Actions everything written is guarded (:func:`devloop.job_log.guard`),
    an error's traceback and an exit's message included, so text from a pull request
    cannot reach the job log as a workflow command. The exit codes are ``main``'s own;
    a git that did not answer is 2 with git's command named (never a traceback), any
    other uncaught error 1, an interrupt 130, and SIGTERM or a hangup that ``devloop
    run`` did not record 128 plus the signal's number.
    """
    with job_log.guard(os.environ if environ is None else environ):
        try:
            return main(argv)
        except SystemExit as stop:
            if stop.code is None or isinstance(stop.code, int):
                return stop.code or 0
            print(stop.code, file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            traceback.print_exc()
            return 130
        except Stopped as stop:  # SIGTERM or a hangup, outside where devloop run records it
            print(f"devloop: {stop}", file=sys.stderr)
            return 128 + stop.number
        except GitTimeout as error:  # an error, never an answer: plain, like the others
            print(f"devloop: {error}", file=sys.stderr)
            return 2
        except BaseException:  # main's own failure is never left for the interpreter to print
            traceback.print_exc()
            return 1


if __name__ == "__main__":
    sys.exit(entry())
