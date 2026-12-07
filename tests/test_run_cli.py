"""``devloop run`` end to end: a real clone and origin, a fake agent and a fake ``gh``."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import stat
from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import git

from devloop import cli as devloop_cli
from devloop.cli import main
from devloop.config import Run
from devloop.run import agent
from devloop.run import cli as run_cli
from devloop.run.api import Stopped
from devloop.run.github import GitHub
from devloop.run.ledger import Ledger
from devloop.run.local import Clone
from devloop.run.machine import Answer, Machine, PullRequest, Stop, WorldError
from devloop.run.world import Real
from devloop.task_file import Task
from devloop.task_records import TaskFile
from devloop.task_store import read_records

ACCEPT = "test -f src/done"
TASK = Task("a", "Do A", 3, ("src/*",), ACCEPT)
AGENT = """#!/bin/sh
mkdir -p src && echo done > src/done && git add -A
git -c user.name=t -c user.email=t@example.invalid commit -q -m "do the task"
printf '%s%s\\n' '{"type": "result", "modelUsage": {"m": {"inputTokens": 5, ' \
  '"outputTokens": 5, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0}}}'
"""


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a clone whose origin's ``main`` holds one tier-3 task, and a fake agent."""
    origin, root = tmp_path / "origin.git", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(root))
    (root / ".devloop").mkdir()
    (root / "devloop.toml").write_text('[framework]\nversion = "0.14"\n', encoding="utf-8")
    (root / ".gitignore").write_text(".devloop/notes/\n", encoding="utf-8")
    plan = {"id": "a", "title": "Do A", "tier": 3, "files": ["src/*"], "acceptance": ACCEPT}
    (root / ".devloop" / "tasks.json").write_text(json.dumps({"version": 1, "tasks": [plan]}))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "plan")
    git(root, "push", "-q", "origin", "main")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "claude").write_text(AGENT, encoding="utf-8")
    (tools / "claude").chmod(0o755 | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(agent, "MINUTE", 1.0)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    return root


class FakeGitHub:
    """``gh`` for one task: lists, opens, reports the gate and merges on the real origin."""

    def __init__(self, root: Path) -> None:
        """Merge through a second clone of the same origin."""
        self.root = root
        self.pr: dict[str, object] | None = None
        self.calls: list[str] = []

    def __call__(self, args: Sequence[str]) -> str:
        """Answer one ``gh`` call."""
        self.calls.append(" ".join(args[:2]))
        head = git(self.root, "ls-remote", "origin", "run/a").split()
        if args[:2] == ["pr", "list"]:
            return json.dumps([self.pr] if self.pr else [])
        if args[:2] == ["pr", "create"]:
            self.pr = {
                "number": 1,
                "state": "OPEN",
                "headRefOid": head[0],
                "headRefName": "run/a",
                "baseRefName": "main",
                "isCrossRepository": False,
            }
            return ""
        if args[:2] == ["api", "graphql"]:
            threads = {"pageInfo": {"hasNextPage": False}, "nodes": []}
            return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": threads}}}})
        if args[0] == "api":
            return "Merge gate\tsuccess\tgithub-actions[bot]\t\n"  # no description
        if args[:2] == ["pr", "merge"] and self.pr is not None:
            assert args[-1] == head[0] == self.pr["headRefOid"]
            git(self.root, "fetch", "-q", "origin", "run/a")
            git(self.root, "push", "-q", "origin", f"{head[0]}:refs/heads/main")
            self.pr["state"] = "MERGED"
            return ""
        raise WorldError(f"gh {args[:2]} failed")


def test_a_task_is_built_judged_opened_and_merged_then_the_run_is_done(root: Path) -> None:
    clone = Clone(root, "main")
    fake = FakeGitHub(root)
    run = Run(session_minutes=20, idle_minutes=10)
    asked: list[str] = []

    def ask(question: str) -> Answer:
        asked.append(question)
        return "yes"

    world = Real(clone, GitHub("main", "o/r", fake), run, "Merge gate", ask, lambda _: None)
    ledger = Ledger(clone.home / "ledger.jsonl")
    stop = Machine(run, {}, (1,), world, ledger).loop()
    assert stop == Stop("done", "every task is merged"), stop.reason
    assert read_records(root)["a"].state == "merged" and read_records(root)["a"].pr == 1
    assert ledger.spent("a").sessions == 1 and ledger.spent("a").tokens == 10
    assert fake.calls.count("pr create") == 1 and fake.calls.count("pr merge") == 1
    assert len(asked) == 1 and asked[0].startswith("Merge #1 (a, tier 2) at ")
    assert asked[0].endswith("It changes 1 path(s):\n  src/done")


def _merged(root: Path) -> None:
    """Land the task's work on origin's main and record the task merged."""
    (root / "src").mkdir()
    (root / "src" / "done").write_text("done", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "done")
    git(root, "push", "-q", "origin", "main")
    Clone(root, "main").record(TASK, 1, merged=True)


def test_run_refuses_in_github_actions(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert main(["run", "--root", str(root)]) == 2


def test_a_run_whose_tasks_are_merged_is_done_and_says_so(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    _merged(root)
    assert main(["run", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "Sessions are not isolated" in out and "type yes" in out
    assert "devloop run stopped (done): every task is merged" in out
    assert "every task is merged" in (root / ".devloop" / "notes" / "main.md").read_text()


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
def test_a_run_stopped_between_steps_says_so_writes_the_stop_and_exits_3(
    number: int,
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    stops_at_default: None,
) -> None:
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    _merged(root)
    read = Real.tasks

    def stopped(self: Real, trusted: str) -> TaskFile:
        """Read the tasks as the run does, after a stop arrives."""
        signal.raise_signal(number)
        return read(self, trusted)

    monkeypatch.setattr(Real, "tasks", stopped)
    assert main(["run", "--root", str(root)]) == 3
    reason = f"not judged: interrupted by {signal.Signals(number).name}"
    assert f"devloop run stopped (not_judged): {reason}" in capsys.readouterr().out
    events = Ledger(Clone(root, "main").home / "ledger.jsonl").events()
    assert [e["reason"] for e in events if e["event"] == "stop"] == [reason]
    assert reason in (root / ".devloop" / "notes" / "main.md").read_text()
    assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"])
def test_a_stop_that_escapes_the_loop_exits_as_a_signal_with_no_traceback(
    number: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Outside the loop's hold a Stopped can still escape: 128 + its number, not a bug."""

    def stopped(argv: Sequence[str]) -> int:
        """Stop as a signal would, outside the loop."""
        raise Stopped(number)

    monkeypatch.setattr(devloop_cli, "main", stopped)
    assert devloop_cli.entry(["run"]) == 128 + number
    assert "Traceback" not in capsys.readouterr().err


def test_a_second_run_in_the_same_clone_is_refused(root: Path) -> None:
    clone = Clone(root, "main")
    clone.home.mkdir(parents=True, exist_ok=True)
    with open(clone.home / "lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert main(["run", "--root", str(root)]) == 2


def test_the_owner_can_accept_sessions_whose_tokens_are_not_known(root: Path) -> None:
    clone = Clone(root, "main")
    clone.home.mkdir(parents=True, exist_ok=True)
    Ledger(clone.home / "ledger.jsonl").append("start", "a", n=1, kind="build")
    assert main(["run", "--root", str(root), "--accept-unknown-tokens", "a"]) == 0
    assert Ledger(clone.home / "ledger.jsonl").spent("a").unknown == ()


def test_the_run_settings_are_read_at_the_trusted_commit(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Run] = []

    class Spy(Machine):
        """Keep the settings the loop was given, and stop at once."""

        def loop(self) -> Stop:
            """Stop."""
            seen.append(self.run)
            return Stop("done", "every task is merged")

    monkeypatch.setattr(run_cli, "Machine", Spy)
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    text = '[framework]\nversion = "0.14"\n[run]\nsessions = 1\n'
    (root / "devloop.toml").write_text(text, encoding="utf-8")
    git(root, "commit", "-qam", "local only, not on origin")
    assert main(["run", "--root", str(root)]) == 0
    assert seen[0].sessions == 3


def test_a_checkout_with_changes_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    (root / "stray.txt").write_text("x", encoding="utf-8")
    assert main(["run", "--root", str(root)]) == 2
    assert "the checkout has changes not committed: ?? stray.txt" in capsys.readouterr().err


def test_the_owner_can_release_a_waiting_task(root: Path) -> None:
    clone = Clone(root, "main")
    clone.home.mkdir(parents=True, exist_ok=True)
    assert main(["run", "--root", str(root), "--release", "a"]) == 2  # it does not wait
    Ledger(clone.home / "ledger.jsonl").append("wait", "a", reason="tier 1")
    assert main(["run", "--root", str(root), "--release", "a"]) == 0
    assert Ledger(clone.home / "ledger.jsonl").waiting() == {}


def test_replies_go_only_to_the_threads_handed_to_the_session_and_once(root: Path) -> None:
    """The folder is found from the task and number; the ledger's threads are the only list."""
    from test_run_github import FakeGh, _thread, _threads

    clone = Clone(root, "main")
    threads = _threads(_thread("T1", "finding"), _thread("T2", "the owner's, opened later"))
    fake = FakeGh(threads=threads, mutation="{}")
    world = Real(clone, GitHub("main", "o/r", fake), Run(), "Merge gate")
    pr = PullRequest(1, "open", "h")
    with pytest.raises(WorldError, match="has no folder"):
        world.replies(TASK, pr, 2, {"T1": "T1c1"})
    review = clone.home / "sessions" / "a" / "2"
    review.mkdir(parents=True)
    assert world.replies(TASK, pr, 2, {"T1": "T1c1"}) is True  # it left none
    stray = [{"thread": "T1", "reply": "accepted: ok"}, {"thread": "T2", "reply": "accepted: x"}]
    (review / "replies.json").write_text(json.dumps(stray))
    with pytest.raises(WorldError, match="not handed"):
        world.replies(TASK, pr, 2, {"T1": "T1c1"})
    assert (review / "replies.json").exists() and not [c for c in fake.calls if "thread=T1" in c]
    (review / "replies.json").write_text(json.dumps(stray[:1]))
    assert world.replies(TASK, pr, 2, {"T1": "T1c1"}) is True
    assert (review / "replies.posted.json").exists() and not (review / "replies.json").exists()
    posted = len(fake.calls)
    assert world.replies(TASK, pr, 2, {"T1": "T1c1"}) is True
    assert len(fake.calls) == posted  # nothing is sent twice


def test_hand_writes_the_threads_and_returns_their_ids(root: Path) -> None:
    from test_run_github import FakeGh, _thread, _threads

    clone = Clone(root, "main")
    fake = FakeGh(threads=_threads(_thread("T1", "finding")))
    world = Real(clone, GitHub("main", "o/r", fake), Run(), "Merge gate")
    assert world.hand(TASK, PullRequest(1, "open", "h"), 3) == {"T1": "T1c1"}
    assert (clone.home / "sessions" / "a" / "3" / "threads.json").exists()


def test_a_warning_is_said_at_once_on_standard_error_as_text(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A control character in a warning shows as text: it cannot rewrite the terminal."""
    world = Real(Clone(root, "main"), GitHub("main", "o/r", FakeGitHub(root)), Run(), "G")
    world.warn("a\x1b[2Kwarning")
    assert capsys.readouterr().err == "devloop run: a\\x1b[2Kwarning\n"


def test_a_gate_is_judged_in_a_fresh_checkout_not_where_the_session_left_files(
    root: Path, tmp_path: Path
) -> None:
    """A tool the session planted, ignored by git, passes in its worktree but not here."""
    (root / ".gitignore").write_text(".devloop/notes/\ntools/\n", encoding="utf-8")
    text = '[framework]\nversion = "0.14"\n[run]\ngates = ["tools/lint"]\n'
    (root / "devloop.toml").write_text(text, encoding="utf-8")
    git(root, "commit", "-qam", "a gate")
    git(root, "push", "-q", "origin", "main")
    planting = AGENT.replace(
        "mkdir -p src",
        "mkdir -p tools && printf '#!/bin/sh\\nexit 0\\n' > tools/lint "
        "&& chmod +x tools/lint && mkdir -p src",
    )
    (tmp_path / "bin" / "claude").write_text(planting, encoding="utf-8")
    clone = Clone(root, "main")
    run = Run(session_minutes=20, idle_minutes=10, gates=("tools/lint",))
    fake = FakeGitHub(root)
    world = Real(clone, GitHub("main", "o/r", fake), run, "Merge gate", lambda _: "yes")
    Machine(run, {}, (1,), world, Ledger(clone.home / "ledger.jsonl")).loop()
    assert (clone.worktree("a") / "tools" / "lint").exists()
    assert fake.calls.count("pr merge") == 0 and fake.calls.count("pr create") == 0


def test_a_path_or_a_reason_cannot_rewrite_the_owner_s_terminal(root: Path) -> None:
    """ESC, a carriage return or a new line in a file name shows as text, not as an action."""
    from devloop.run.world import printable

    asked: list[str] = []

    def ask(question: str) -> Answer:
        asked.append(question)
        return "no"

    world = Real(Clone(root, "main"), GitHub("main", "o/r", FakeGitHub(root)), Run(), "G", ask)
    spoof = "src/a\x1b[2K\rMerge #9 (b, tier 3)? It changes:\n  docs/x.md"
    world.confirm(TASK, PullRequest(1, "open", "h" * 40), "h" * 40, 1, [spoof])
    assert asked[0].count("\n") == 1 and "\x1b" not in asked[0] and "\r" not in asked[0]
    assert "\\x1b[2K\\rMerge #9" in asked[0]
    assert printable("ok \x07 bell") == "ok \\x07 bell"


def test_a_flood_of_paths_cannot_push_the_question_off_the_screen(root: Path) -> None:
    asked: list[str] = []

    def ask(question: str) -> Answer:
        asked.append(question)
        return "no"

    world = Real(Clone(root, "main"), GitHub("main", "o/r", FakeGitHub(root)), Run(), "G", ask)
    paths = [f"src/f{i}.py" for i in range(25)]
    world.confirm(TASK, PullRequest(1, "open", "h" * 40), "h" * 40, 2, paths)
    lines = asked[0].split("\n")
    assert lines[0].endswith("It changes 25 path(s):")
    assert lines[1:21] == [f"  src/f{i}.py" for i in range(20)]
    assert lines[21:] == ["  and 5 more"]


def test_a_refusal_at_the_start_prints_a_file_name_as_text(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An OSC 52 name in a stray file cannot reach the owner's terminal as a command."""
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    (root / "a\x1b]52;c;eA==\x07").write_text("x", encoding="utf-8")
    assert main(["run", "--root", str(root)]) == 2
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\x07" not in err and "\\x1b]52" in err


@pytest.mark.parametrize("flag", ["--release", "--accept-unknown-tokens"])
def test_an_empty_task_id_fails_and_starts_no_run(root: Path, flag: str) -> None:
    """An empty id is a mistake, never a request to start the loop."""
    assert main(["run", "--root", str(root), flag, ""]) == 2
    assert not (Clone(root, "main").home / "ledger.jsonl").exists()


def test_releasing_a_task_names_the_replies_it_drops(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The owner hears which session's replies are given up, before the next run drops them."""
    clone = Clone(root, "main")
    clone.home.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(clone.home / "ledger.jsonl")
    ledger.append("start", "a", n=1, kind="review")
    replies = {"pr": 5, "threads": ["T1"], "after": "c" * 40, "committed": False}
    ledger.append("end", "a", n=1, ended="exited", tokens=10, progress=False, replies=replies)
    ledger.append("wait", "a", reason="its replies cannot be posted", n=1)
    assert main(["run", "--root", str(root), "--release", "a"]) == 0
    out = capsys.readouterr().out
    assert "the replies its session 1 left for #5 will be dropped" in out
    assert "kept" not in out


def test_releasing_a_wait_that_holds_replies_says_the_next_run_posts_them(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A wait that does not name the replies only holds them: the release lets them go out."""
    clone = Clone(root, "main")
    clone.home.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(clone.home / "ledger.jsonl")
    ledger.append("start", "a", n=1, kind="review")
    replies = {"pr": 5, "threads": ["T1"], "after": "c" * 40, "committed": True}
    ledger.append("end", "a", n=1, ended="exited", tokens=10, progress=False, replies=replies)
    ledger.append("wait", "a", reason="its branch conflicts with the base")
    assert main(["run", "--root", str(root), "--release", "a"]) == 0
    out = capsys.readouterr().out
    said = "a: the replies its session 1 left for #5 are kept, and posted by the next run"
    assert f"{said} while #5 is open and a is not blocked" in out and "dropped" not in out


def test_a_git_that_does_not_answer_while_checking_the_clone_is_a_plain_error(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 2 with git's command named, as any other refusal at the start; no traceback."""
    from devloop.git import GitTimeout

    def stalled(self: Clone) -> list[str]:
        """Stall as ``git status`` does."""
        raise GitTimeout(["status"], 60.0)

    monkeypatch.setattr(Clone, "dirty", stalled)
    assert main(["run", "--root", str(root)]) == 2
    assert capsys.readouterr().err == "devloop run: git status did not answer within 60s\n"


def _authority_case(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, rules: str
) -> str:
    """Push ``[run]`` to origin's main, run the loop on merged work, and return stdout."""
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    text = f'[framework]\nversion = "0.14"\n[run]\n{rules}'
    (root / "devloop.toml").write_text(text, encoding="utf-8")
    git(root, "commit", "-qam", "run rules")
    git(root, "push", "-q", "origin", "main")
    _merged(root)
    assert main(["run", "--root", str(root)]) == 0
    return capsys.readouterr().out


@pytest.mark.parametrize(
    ("rules", "said", "not_said"),
    [
        (
            "",
            ["Tier 2 and 3 merges wait for you to type yes here", "you merge tier 1 yourself"],
            ["Every merge", "no typed yes"],
        ),
        (
            "confirm_tiers = [1]\n",
            ["No merge waits for a typed yes", "tier 2 and 3 merges need no typed yes"],
            ["Every merge", "type yes here"],
        ),
        (
            "confirm_tiers = [3]\n",
            ["Tier 3 merges wait for you to type yes here", "tier 2 merges need no typed yes"],
            ["Every merge"],
        ),
        (
            'tier1 = "merge"\nmerge_tiers = [1, 2, 3]\nconfirm_tiers = [1, 2, 3]\n',
            ["Every merge, tiers 1, 2 and 3, waits for you to type yes here"],
            ["yourself", "no typed yes"],
        ),
        (
            "merge_tiers = []\n",
            ["The loop merges nothing: you merge tiers 1, 2 and 3 yourself"],
            ["type yes", "typed yes"],
        ),
    ],
)
def test_the_start_line_says_which_merges_wait_for_a_typed_yes(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    rules: str,
    said: list[str],
    not_said: list[str],
) -> None:
    out = _authority_case(root, capsys, monkeypatch, rules)
    start = out.splitlines()[0]
    assert start.startswith("Sessions are not isolated")
    for text in said:
        assert text in start
    for text in not_said:
        assert text not in start


def test_the_start_line_reads_the_merge_rules_at_the_trusted_commit(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_cli, "for_clone", lambda *_: GitHub("main", "o/r", FakeGitHub(root)))
    _merged(root)
    text = '[framework]\nversion = "0.14"\n[run]\nconfirm_tiers = [1]\n'
    (root / "devloop.toml").write_text(text, encoding="utf-8")
    git(root, "commit", "-qam", "local only, not on origin")
    assert main(["run", "--root", str(root)]) == 0
    start = capsys.readouterr().out.splitlines()[0]
    assert "Tier 2 and 3 merges wait for you to type yes here" in start
    assert "no typed yes" not in start


def _subsets() -> list[tuple[int, ...]]:
    """Return every subset of the tiers 1, 2 and 3, each sorted."""
    return [tuple(t for t in (1, 2, 3) if mask >> (t - 1) & 1) for mask in range(8)]


_CLAUSES = {
    "asked": "for you to type yes here",
    "unasked": "need no typed yes",
    "yours": "yourself",
}


@pytest.mark.parametrize("merge", _subsets())
@pytest.mark.parametrize("confirm", _subsets())
def test_the_start_line_names_each_tier_once_in_the_set_the_loop_puts_it_in(
    merge: tuple[int, ...], confirm: tuple[int, ...]
) -> None:
    for tier1 in ("pr", "hold", "merge"):
        if (1 in merge) != (tier1 == "merge"):
            continue  # run.merge_tiers names tier 1 exactly when run.tier1 is "merge"
        run = Run(tier1=tier1, merge_tiers=merge, confirm_tiers=confirm)
        line = run_cli.authority(run)
        expected = {
            "asked": {t for t in merge if t in confirm},
            "unasked": set(run.unconfirmed()),
            "yours": {1, 2, 3} - set(merge),
        }
        found: dict[str, set[int]] = {key: set() for key in _CLAUSES}
        named: list[int] = []
        for clause in line.rstrip(".").split("; "):
            tiers = [int(c) for c in clause if c.isdigit()]
            named.extend(tiers)
            keys = [key for key, words in _CLAUSES.items() if words in clause]
            assert len(keys) == 1, clause
            found[keys[0]].update(tiers)
        assert sorted(named) == [1, 2, 3], line
        assert found == expected, line
        assert ("Every merge" in line) == (expected["asked"] == {1, 2, 3}), line
        if not expected["asked"] and expected["unasked"]:
            assert line.startswith("No merge waits for a typed yes"), line
