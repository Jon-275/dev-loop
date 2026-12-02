"""Tests for the session launcher (devloop.session), with scripted agents only."""

from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from devloop import session


def gone(pid: int, seconds: float = 5.0) -> bool:
    """Return whether process ``pid`` stopped within ``seconds``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.01)
    return False


def written(path: Path, seconds: float = 20.0) -> str:
    """Return the text of ``path`` once something is in it."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and path.read_text(encoding="utf-8"):
            return path.read_text(encoding="utf-8")
        time.sleep(0.01)
    raise AssertionError(f"{path} was never written")


def request(tmp_path: Path, code: str, timeout: float = 30, **env: str) -> session.Request:
    """Return a request to run ``code`` as the agent, in ``tmp_path/work``."""
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir(exist_ok=True)
    out.mkdir(exist_ok=True)
    agent = tmp_path / "agent.py"
    agent.write_text(code, encoding="utf-8")
    return session.Request(
        tool="fake",
        argv=(sys.executable, str(agent), "the prompt text"),
        cwd=work,
        timeout=timeout,
        log=out / "agent.log",
        environment=session.inherited_env({"PATH": os.environ["PATH"], **env}),
    )


def with_child(tmp_path: Path, then: str) -> str:
    """Return an agent that starts a child, prints once the child runs, then does ``then``."""
    pid_file = str(tmp_path / "child.pid")
    return f"""
import os, signal, subprocess, sys, time
child = "import os, time; open({pid_file!r}, 'w').write(str(os.getpid())); time.sleep(60)"
subprocess.Popen([sys.executable, "-c", child])
while not os.path.exists({pid_file!r}) or not open({pid_file!r}).read():
    time.sleep(0.01)
print("child started", flush=True)
{then}
"""


def child_gone(tmp_path: Path) -> bool:
    """Return whether the child of :func:`with_child`'s agent stopped."""
    return gone(int((tmp_path / "child.pid").read_text(encoding="utf-8")))


def end_state(tmp_path: Path) -> None:
    """Check what must hold however a session ended."""
    out = tmp_path / "out"
    assert child_gone(tmp_path)
    assert (out / "agent.log").read_text(encoding="utf-8") == "child started\n"
    assert [path.name for path in out.iterdir()] == ["agent.log"]


ENDINGS = [
    ("", 30, "exited", 0, None),
    ("sys.exit(3)", 30, "exited", 3, None),
    ("os.kill(os.getpid(), signal.SIGSEGV)", 30, "signalled", None, signal.SIGSEGV),
    ("time.sleep(60)", 0.5, "timed_out", None, None),
]


@pytest.mark.parametrize(("then", "timeout", "state", "code", "signalled"), ENDINGS)
def test_however_a_session_ends_its_group_is_gone_and_the_result_says_how(
    tmp_path: Path, then: str, timeout: float, state: str, code: int | None, signalled: int | None
) -> None:
    """Exit, a signal of its own or the time limit: one final state, no process left."""
    result = session.launch(request(tmp_path, with_child(tmp_path, then), timeout))
    assert (result.state, result.exit_code, result.signal) == (state, code, signalled)
    assert result.timed_out == (state == "timed_out") and result.kill_confirmed
    assert result.children_killed == (None if state == "timed_out" else True)
    end_state(tmp_path)


def test_an_agent_that_left_nothing_running_is_said_to_have_left_nothing(tmp_path: Path) -> None:
    """``children_killed`` is false only when the group was empty at the exit."""
    assert session.launch(request(tmp_path, "")).children_killed is False


def test_the_time_limit_is_kept_to_within_a_slice(tmp_path: Path) -> None:
    """A session stopped at 0.5 seconds has not run a second past it."""
    result = session.launch(request(tmp_path, "import time; time.sleep(60)", timeout=0.5))
    assert result.state == "timed_out" and result.seconds < 1.3


def test_a_group_that_refuses_the_kill_says_its_children_are_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS a group of only the unreaped agent refuses SIGKILL: that is not "none left"."""

    def refused(pgid: int, number: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    asked = request(tmp_path, "")
    monkeypatch.setattr(os, "killpg", refused)
    assert session.launch(asked).children_killed is None


def test_an_agent_still_there_after_the_kill_is_not_confirmed_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kill that did not take within the reap time is reported, never assumed."""
    kill, pgids = os.killpg, []
    monkeypatch.setattr(os, "killpg", lambda pgid, number: pgids.append(pgid))
    monkeypatch.setattr(session, "_REAP", 0.2)
    try:
        result = session.launch(request(tmp_path, "import time; time.sleep(60)", timeout=0.2))
    finally:
        for pgid in pgids:
            kill(pgid, signal.SIGKILL)
    assert (result.state, result.kill_confirmed, result.children_killed) == (
        "timed_out",
        False,
        None,
    )


HARNESS = """
import signal, sys
from pathlib import Path
from devloop import session
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
work, out, agent = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
session.launch(session.Request("fake", (sys.executable, agent), work, 60,
    out / "agent.log", session.inherited_env()))
"""


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_harness_that_is_stopped_stops_its_agent_first(
    tmp_path: Path, number: signal.Signals
) -> None:
    """The group is killed, and then the harness ends by the signal as it would have."""
    asked = request(tmp_path, with_child(tmp_path, "time.sleep(60)"))
    harness = subprocess.Popen(
        [sys.executable, "-c", HARNESS, str(asked.cwd), str(asked.log.parent), asked.argv[1]],
        env={**os.environ, "PYTHONPATH": str(Path(session.__file__).parents[1])},
    )
    written(asked.log)
    harness.send_signal(number)
    assert harness.wait(timeout=20) == -number
    end_state(tmp_path)


@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGINT])
def test_a_signal_the_harness_was_started_ignoring_stays_ignored(
    tmp_path: Path, number: signal.Signals
) -> None:
    """Under ``nohup`` (or SIGINT for a background job) the signal does not stop the session."""
    go = tmp_path / "go"
    then = f"while not os.path.exists({str(go)!r}):\n    time.sleep(0.01)\nprint('done')"
    asked = request(tmp_path, with_child(tmp_path, then))
    keeping = "\n".join(line for line in HARNESS.splitlines() if not line.startswith("signal."))
    harness = subprocess.Popen(
        [sys.executable, "-c", keeping, str(asked.cwd), str(asked.log.parent), asked.argv[1]],
        env={**os.environ, "PYTHONPATH": str(Path(session.__file__).parents[1])},
        preexec_fn=lambda: signal.signal(number, signal.SIG_IGN),
    )
    written(asked.log)
    harness.send_signal(number)
    with pytest.raises(subprocess.TimeoutExpired):  # a handled signal ends it within 0.1 s
        harness.wait(timeout=1)
    go.write_text("go", encoding="utf-8")
    assert harness.wait(timeout=20) == 0
    assert asked.log.read_text(encoding="utf-8") == "child started\ndone\n"


def test_the_caller_s_own_handlers_are_put_back(tmp_path: Path) -> None:
    """A handler the caller installed is in place again after the session, not the default."""

    def mine(number: int, frame: object) -> None:
        """Stand for the caller's own handler."""

    before = {number: signal.getsignal(number) for number in session.STOPPING}
    for number in session.STOPPING:
        signal.signal(number, mine)
    try:
        session.launch(request(tmp_path, ""))
        assert {number: signal.getsignal(number) for number in session.STOPPING} == {
            number: mine for number in session.STOPPING
        }
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def test_a_session_started_off_the_main_thread_still_runs_and_stops_its_group(
    tmp_path: Path,
) -> None:
    """Signals cannot be handled there; everything else holds."""
    asked = request(tmp_path, with_child(tmp_path, ""))
    results: list[session.Result] = []
    thread = threading.Thread(target=lambda: results.append(session.launch(asked)))
    thread.start()
    thread.join(timeout=20)
    assert results[0].state == "exited"
    end_state(tmp_path)


def test_a_binary_that_cannot_be_started_raises(tmp_path: Path) -> None:
    """The error is not swallowed into a result."""
    asked = request(tmp_path, "")
    asked = session.Request(**{**asked.__dict__, "argv": (str(tmp_path / "no-such-agent"),)})
    with pytest.raises(FileNotFoundError):
        session.launch(asked)


@pytest.mark.parametrize("timeout", [0, -1, True, float("inf"), float("nan"), "60"])
def test_a_session_without_a_real_time_limit_is_refused(tmp_path: Path, timeout: float) -> None:
    """No agent starts without a finite time limit above zero."""
    asked = request(tmp_path, "open('started', 'w')", timeout)
    with pytest.raises(ValueError, match="time limit"):
        session.launch(asked)
    assert not (asked.cwd / "started").exists() and not asked.log.exists()


def test_a_log_inside_the_working_folder_is_refused(tmp_path: Path) -> None:
    """The agent works there, so what devloop writes about the session may not."""
    asked = request(tmp_path, "")
    asked = session.Request(**{**asked.__dict__, "log": asked.cwd / "x" / ".." / "file"})
    with pytest.raises(ValueError, match="inside the session's working folder"):
        session.launch(asked)


@pytest.mark.parametrize("kind", ["file", "link"])
def test_a_launch_never_writes_over_or_through_a_log_that_is_already_there(
    tmp_path: Path, kind: str
) -> None:
    """An earlier session's log, or a link left in its place, stops the launch untouched."""
    asked = request(tmp_path, "open('started', 'w')")
    outside = tmp_path / "outside.txt"
    if kind == "file":
        asked.log.write_text("earlier", encoding="utf-8")
    else:
        asked.log.symlink_to(outside)
    with pytest.raises(FileExistsError):
        session.launch(asked)
    assert not (asked.cwd / "started").exists() and not outside.exists()
    if kind == "file":
        assert asked.log.read_text(encoding="utf-8") == "earlier"


def test_the_log_is_private(tmp_path: Path) -> None:
    """Only the user can read what the agent printed."""
    asked = request(tmp_path, "print('x')")
    assert session.launch(asked).exit_code == 0
    assert stat.S_IMODE(asked.log.stat().st_mode) == 0o600


def test_the_inherited_environment_drops_git_and_the_virtualenv_only() -> None:
    """Everything else passes, a token included: the docs say so."""
    env = session.inherited_env(
        {"GIT_DIR": "x", "VIRTUAL_ENV": "v", "PATH": "/bin", "A_TOKEN": "t"}
    )
    first = f"{Path(sys.executable).parent}{os.pathsep}/bin"
    assert env.values == {"PATH": first, "A_TOKEN": "t"}
    assert (env.mode, env.not_passed) == ("inherited", 2)


def test_a_session_gets_only_its_environment_and_no_input(tmp_path: Path) -> None:
    """The caller's variables and whatever waits on the harness's input stay with the harness."""
    os.environ["NOT_FOR_THE_AGENT"] = "x"
    read, write = os.pipe()
    os.write(write, b"typed by someone")
    os.close(write)
    saved = os.dup(0)
    os.dup2(read, 0)
    leaked = "sys.stdin.read() or 'NOT_FOR_THE_AGENT' in os.environ"
    code = f"import os, sys; sys.exit(7 if {leaked} else 0)"
    try:
        result = session.launch(request(tmp_path, code))
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(read)
        del os.environ["NOT_FOR_THE_AGENT"]
    assert result.exit_code == 0


@pytest.mark.parametrize(
    ("state", "code", "number"),
    [
        ("exited", None, None),
        ("exited", -9, None),
        ("exited", 0, 9),
        ("timed_out", 0, None),
        ("timed_out", None, 9),
        ("signalled", None, None),
        ("signalled", 1, 9),
        ("interrupted", 0, None),
        ("signalled", None, 0),
    ],
)
def test_a_result_that_could_be_read_two_ways_cannot_be_built(
    tmp_path: Path, state: session.State, code: int | None, number: int | None
) -> None:
    """Timed out with exit 0, or exited with a negative code, is not a result."""
    with pytest.raises(ValueError, match="cannot have"):
        session.Result(state, code, number, 1.0, tmp_path, None, True)
