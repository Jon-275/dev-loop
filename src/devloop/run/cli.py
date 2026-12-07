"""``devloop run``: work through the task file on this machine until a stop rule fires.

Exit codes: 0 every task is merged; 1 a task used its budget or made no progress; 2 the
loop could not start (in GitHub Actions, no configuration, another run holds the lock);
3 it waits for the owner, or something could not be judged.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import signal
import sys
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager

from devloop.cli_args import add_root
from devloop.config import CONFIG_FILE, ConfigError, Run, load_config
from devloop.git import GitTimeout
from devloop.run.api import raise_stopped
from devloop.run.github import for_clone
from devloop.run.ledger import Ledger, LedgerError
from devloop.run.local import Clone
from devloop.run.machine import EXIT, Machine, WorldError
from devloop.run.world import Real, printable

ISOLATION = "Sessions are not isolated: an agent runs as you, with your files and your gh login."


def _tiers(tiers: Sequence[int]) -> str:
    """Return tiers as words: ``1``, ``2 and 3``, or ``1, 2 and 3``."""
    names = [str(t) for t in sorted(tiers)]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def authority(run: Run) -> str:
    """Say which tiers wait for a typed yes, which merge with none, and which you merge.

    Each of the tiers 1, 2 and 3 is named once, in the set ``Machine`` puts it in: asked
    (``merge_tiers`` and ``confirm_tiers``), merged with no yes (``Run.unconfirmed``), or
    never merged by the loop (not in ``merge_tiers``), so you merge it yourself.
    """
    asked = [t for t in run.merge_tiers if t in run.confirm_tiers]
    unasked = list(run.unconfirmed())
    yours = [t for t in (1, 2, 3) if t not in run.merge_tiers]
    if not run.merge_tiers:
        return f"The loop merges nothing: you merge tiers {_tiers(yours)} yourself."
    if len(asked) == 3:
        return "Every merge, tiers 1, 2 and 3, waits for you to type yes here."
    clauses = []
    if asked:
        clauses.append(f"tier {_tiers(asked)} merges wait for you to type yes here")
    if unasked:
        clauses.append(f"tier {_tiers(unasked)} merges need no typed yes")
    if yours:
        word = "tier" if len(yours) == 1 else "tiers"
        clauses.append(f"you merge {word} {_tiers(yours)} yourself")
    line = "; ".join(clauses)
    if not asked:
        line = f"No merge waits for a typed yes: {line}"
    return f"{line[0].upper()}{line[1:]}."


def _parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(prog="devloop run", description=__doc__)
    add_root(parser)
    owner = parser.add_mutually_exclusive_group()
    owner.add_argument(
        "--accept-unknown-tokens",
        metavar="TASK",
        help="count the task's sessions with tokens not known as accepted, and exit",
    )
    owner.add_argument(
        "--release",
        metavar="TASK",
        help="end the task's wait for you (you dealt with what it waited for), and exit",
    )
    return parser


def _fail(message: str) -> int:
    """Print why the loop could not start; return 2."""
    print(f"devloop run: {printable(message)}", file=sys.stderr)
    return 2


def main(argv: Sequence[str], environ: Mapping[str, str] | None = None) -> int:
    """Run ``devloop run``; return its exit code."""
    args = _parser().parse_args(argv)
    for given in (args.accept_unknown_tokens, args.release):
        if given is not None and not given.strip():
            return _fail("--accept-unknown-tokens and --release each need a task's id")
    if (os.environ if environ is None else environ).get("GITHUB_ACTIONS") == "true":
        return _fail("the loop runs on your own machine only, never in GitHub Actions")
    try:
        here = load_config(args.root / CONFIG_FILE).run
        clone = Clone(args.root, here.base)
        clone.home.mkdir(parents=True, exist_ok=True)
    except (ConfigError, WorldError, OSError) as error:
        return _fail(str(error))
    with open(clone.home / "lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _fail("another devloop run holds this clone's lock")
        ledger = Ledger(clone.home / "ledger.jsonl")
        if args.accept_unknown_tokens is not None or args.release is not None:
            return _owner(ledger, args.accept_unknown_tokens, args.release)
        return _run(clone, here.base, ledger)


def _run(clone: Clone, base: str, ledger: Ledger) -> int:
    """Check the clone, read the rules at the trusted commit, and run the loop."""
    try:
        dirty = clone.dirty()
        if dirty:
            return _fail(f"the checkout has changes not committed: {', '.join(dirty[:5])}")
        clone.snapshot()
        trusted = clone.trusted()
        rules = clone.rules(trusted).config
        origin = clone.git(clone.root, "config", "--local", "--get", "remote.origin.url").strip()
        github = for_clone(clone.root, base, origin)
    except (WorldError, GitTimeout) as error:
        return _fail(str(error))
    run = rules.run
    if run.base != base:
        return _fail(f"run.base at {trusted[:12]} is {run.base!r}, not {base!r}")
    print(f"{ISOLATION} {authority(run)}")
    world = Real(clone, github, run, rules.gate.context)
    with stops_raise():
        stop = Machine(run, rules.tiers, rules.council.require_status, world, ledger).loop()
    print(f"devloop run stopped ({stop.kind}): {printable(stop.reason)}")
    for wait in stop.waiting:
        print(f"  waiting for you: {printable(wait)}")
    for problem in (stop.ledger_error, stop.note_error):
        if problem:
            print(f"devloop run: {printable(problem)}", file=sys.stderr)
    return EXIT[stop.kind]


@contextmanager
def stops_raise() -> Iterator[None]:
    """Make SIGTERM and a hangup raise Stopped while the loop runs, as Ctrl-C raises.

    The loop then records the stop, not judged, and the run exits 3, instead of the
    process dying with nothing written. Only a signal at its default is taken: one the
    caller ignores stays ignored (a hangup under ``nohup``), and a caller's own handler
    keeps it. Judging and sessions still take the signal from this handler, kill their
    process group, and only then stop the run. The handlers are put back after. Off the
    main thread nothing is installed.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    before = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)}
    for number, handler in before.items():
        if handler == signal.SIG_DFL:
            signal.signal(number, raise_stopped)
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _owner(ledger: Ledger, accept: str | None, release: str | None) -> int:
    """Record the owner's word: unknown tokens accepted, or a task's wait ended."""
    try:
        if release:
            if release not in ledger.waiting():
                return _fail(f"{release} does not wait for you")
            kept = ledger.held(release)  # read before the release closes the wait
            ledger.append("release", release)
            print(f"{release}: released; the next devloop run takes it up again")
            if kept is not None:  # never silent: what the release lets go out
                print(
                    f"{release}: the replies its session {kept.n} left for #{kept.pr} are "
                    f"kept, and posted by the next run while #{kept.pr} is open and {release} "
                    "is not blocked"
                )
            gone = ledger.released_replies(release)
            if gone is not None:  # never silent: what the release gives up
                print(
                    f"{release}: the replies its session {gone.n} left for #{gone.pr} "
                    "will be dropped, not posted"
                )
            return 0
        accept = accept or ""
        unknown = ledger.spent(accept).unknown
        for number in unknown:
            ledger.append("accept-unknown", accept, n=number)
    except LedgerError as error:
        return _fail(str(error))
    print(f"{accept}: {len(unknown)} session(s) with tokens not known accepted")
    return 0
