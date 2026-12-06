"""Tests for the session launcher (devloop.session), with scripted agents only."""

from __future__ import annotations

import fcntl
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import tracemalloc
from collections.abc import Sequence
from pathlib import Path

import pytest
from fsize_helpers import fail_folder_flush
from process_helpers import gone, group_gone

from devloop import session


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
        prompt="the prompt text",
        cwd=work,
        timeout=timeout,
        log=out / "agent.log",
        record=out / "session.json",
        environment=session.minimal_env(extra=env, environ={"PATH": os.environ["PATH"]}),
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


def end_state(tmp_path: Path, state: str) -> dict[str, object]:
    """Check what must hold however a session ended, and return its record."""
    out = tmp_path / "out"
    record = session.read_record(out / "session.json")
    assert record["state"] == state
    assert child_gone(tmp_path)
    assert isinstance(record["pgid"], int) and group_gone(record["pgid"])
    assert (out / "agent.log").read_text(encoding="utf-8") == "child started\n"
    assert sorted(path.name for path in out.iterdir()) == [
        "agent.log",
        "session.json",
        "session.json.lock",
    ]
    return record


ENDINGS = [
    ("", 30, "exited", 0, None),
    ("sys.exit(3)", 30, "exited", 3, None),
    ("os.kill(os.getpid(), signal.SIGSEGV)", 30, "signalled", None, signal.SIGSEGV),
    ("time.sleep(60)", 0.5, "timed_out", None, None),
]


@pytest.mark.parametrize(("then", "timeout", "state", "code", "signalled"), ENDINGS)
def test_however_a_session_ends_its_group_is_gone_and_its_record_says_how(
    tmp_path: Path, then: str, timeout: float, state: str, code: int | None, signalled: int | None
) -> None:
    """Exit, a signal of its own or the time limit: one final state, no process left."""
    result = session.launch(request(tmp_path, with_child(tmp_path, then), timeout))
    assert (result.state, result.exit_code, result.signal) == (state, code, signalled)
    assert result.timed_out == (state == "timed_out") and result.kill_confirmed
    assert result.children_killed == (None if state == "timed_out" else True)
    record = end_state(tmp_path, state)
    measured = record["measured"]
    assert isinstance(measured, dict)
    assert (measured["exit_code"], measured["signal"]) == (code, signalled)
    assert measured["log_bytes"] == len("child started\n")
    assert measured["children_killed"] is result.children_killed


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
session.launch(session.Request("fake", (sys.executable, agent), "p", work, 60,
    out / "agent.log", out / "session.json", session.minimal_env()))
"""


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_a_harness_that_is_stopped_stops_its_agent_and_records_it(
    tmp_path: Path, number: signal.Signals
) -> None:
    """The group is killed, the record says interrupted, and the harness ends by the signal."""
    asked = request(tmp_path, with_child(tmp_path, "time.sleep(60)"))
    harness = subprocess.Popen(
        [sys.executable, "-c", HARNESS, str(asked.cwd), str(asked.log.parent), asked.argv[1]],
        env={**os.environ, "PYTHONPATH": str(Path(session.__file__).parents[1])},
    )
    written(asked.log)
    harness.send_signal(number)
    assert harness.wait(timeout=20) == -number
    record = end_state(tmp_path, "interrupted")
    assert record["reason"] == f"signal {int(number)} to the harness"
    assert record["harness_signals"] == "handled"


def _only_ignoring(number: signal.Signals) -> None:
    """In the child: ignore ``number`` alone, whatever the test runner itself ignores."""
    for each in session.STOPPING:
        signal.signal(each, signal.SIG_DFL)
    signal.signal(number, signal.SIG_IGN)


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
        preexec_fn=lambda: _only_ignoring(number),
    )
    written(asked.log)
    harness.send_signal(number)
    with pytest.raises(subprocess.TimeoutExpired):  # a handled signal ends it within 0.1 s
        harness.wait(timeout=1)
    go.write_text("go", encoding="utf-8")
    assert harness.wait(timeout=20) == 0
    assert asked.log.read_text(encoding="utf-8") == "child started\ndone\n"
    names = [item.name for item in session.STOPPING if item != number]
    assert session.read_record(asked.record)["harness_signals"] == (
        f"handled: {', '.join(names)}; ignored, as the caller had them: {number.name}"
    )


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


def test_a_harness_stopped_during_the_version_probe_never_starts_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop is seen before the agent would start: interrupted, with no group at all."""

    def probe(*_: object) -> tuple[None, str]:
        """Stand for a version command during which the harness is sent SIGTERM."""
        signal.raise_signal(signal.SIGTERM)  # as if sent while the probe ran
        return None, "stopped while it ran"

    monkeypatch.setattr(session, "cli_version", probe)
    asked = request(tmp_path, "open('started', 'w').close()")
    asked = session.Request(**{**asked.__dict__, "version_argv": ("probe",)})
    caller = signal.signal(signal.SIGTERM, lambda number, frame: None)
    try:
        assert session.launch(asked).state == "interrupted"
    finally:
        signal.signal(signal.SIGTERM, caller)
    record = session.read_record(asked.record)
    assert record["reason"] == "signal 15 to the harness before the agent started"
    assert "pgid" not in record and not (asked.cwd / "started").exists()
    said = record["reported"]
    assert isinstance(said, dict) and said["not_known"]["cli_version"] == "stopped while it ran"


def test_a_stop_during_a_slow_version_probe_is_seen_within_a_slice(tmp_path: Path) -> None:
    """The probe's five seconds are not waited out: the stop ends it at once."""
    binary = tmp_path / "tool.py"
    binary.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    asked = request(tmp_path, "open('started', 'w').close()")
    asked = session.Request(**{**asked.__dict__, "version_argv": (sys.executable, str(binary))})
    caller = signal.signal(signal.SIGTERM, lambda number, frame: None)
    timer = threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM))
    started = time.monotonic()
    timer.start()
    try:
        assert session.launch(asked).state == "interrupted"
    finally:
        timer.join()
        signal.signal(signal.SIGTERM, caller)
    assert time.monotonic() - started < 2
    said = session.read_record(asked.record)["reported"]
    stopped = "signal 15 to the harness stopped the version command"
    assert isinstance(said, dict) and said["not_known"]["cli_version"] == stopped


def test_a_session_started_off_the_main_thread_says_signals_are_not_handled(
    tmp_path: Path,
) -> None:
    """It still runs; while it does, its record reads running, and afterwards exited."""
    asked = request(tmp_path, with_child(tmp_path, f"written = {str(tmp_path / 'go')!r}\n" + WAIT))
    results: list[session.Result] = []
    thread = threading.Thread(target=lambda: results.append(session.launch(asked)))
    thread.start()
    written(asked.log)
    assert session.read_record(asked.record)["state"] == "running"
    (tmp_path / "go").write_text("go", encoding="utf-8")
    thread.join(timeout=20)
    assert results[0].state == "exited"
    record = end_state(tmp_path, "exited")
    assert record["harness_signals"] == "not handled: not on the main thread"


WAIT = "while not os.path.exists(written):\n    time.sleep(0.01)\n"


def _with_pgid(
    record: Path, harness: subprocess.Popen[bytes], seconds: float = 20.0
) -> dict[str, object]:
    """Return the record once it names the agent's group; the agent can print before that.

    If it never does, the harness is stopped with SIGINT, so its ``launch`` stops the
    agent's group before the test fails: no agent is left running.
    """
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        raw: dict[str, object] = json.loads(record.read_text(encoding="utf-8"))
        if "pgid" in raw:
            return raw
        time.sleep(0.01)
    harness.send_signal(signal.SIGINT)
    harness.wait(timeout=20)
    raise AssertionError(f"{record} never named the agent's group")


def test_a_record_left_running_by_a_dead_harness_reads_abandoned(tmp_path: Path) -> None:
    """SIGKILL of the harness cannot be handled: the record must not read as running."""
    asked = request(tmp_path, with_child(tmp_path, "time.sleep(60)"))
    harness = subprocess.Popen(
        [sys.executable, "-c", HARNESS, str(asked.cwd), str(asked.log.parent), asked.argv[1]],
        env={**os.environ, "PYTHONPATH": str(Path(session.__file__).parents[1])},
    )
    written(asked.log)
    raw = _with_pgid(asked.record, harness)
    harness.kill()
    harness.wait(timeout=20)
    try:
        assert raw["state"] == "running"
        assert session.read_record(asked.record)["state"] == "abandoned"
    finally:
        pgid = raw["pgid"]
        assert isinstance(pgid, int)
        os.killpg(pgid, signal.SIGKILL)  # the agent the dead harness left running


def test_a_binary_that_cannot_be_started_is_recorded_and_raised(tmp_path: Path) -> None:
    """Not started is a final state with the reason; the error is not swallowed."""
    asked = request(tmp_path, "")
    asked = session.Request(**{**asked.__dict__, "argv": (str(tmp_path / "no-such-agent"),)})
    with pytest.raises(FileNotFoundError):
        session.launch(asked)
    record = session.read_record(asked.record)
    assert record["state"] == "not_started"
    assert record["reason"] == "FileNotFoundError: No such file or directory"
    assert "measured" not in record


@pytest.mark.parametrize("failing", [1, 2, 3])
def test_a_record_that_cannot_be_written_still_stops_the_agent_and_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    """Disk full at any of the three writes: the error is raised and nothing keeps running."""
    asked = request(tmp_path, with_child(tmp_path, "time.sleep(60)"), timeout=1)
    replace, calls = os.replace, [0]

    def full(source: str, target: Path) -> None:
        calls[0] += 1
        if calls[0] == failing:
            raise OSError("disk full")
        replace(source, target)

    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(OSError, match="disk full"):
        session.launch(asked)
    monkeypatch.undo()
    # Exactly what a launch leaves: a glob for one temp name could miss another one.
    assert sorted(path.name for path in asked.record.parent.iterdir()) == [
        "agent.log",
        "session.json",
        "session.json.lock",
    ]
    if failing == 1:  # before the agent started: the record was never written
        assert not asked.log.read_text(encoding="utf-8")
        record = session.read_record(asked.record)
        assert record == {
            "state": "abandoned",
            "reason": "the record is empty or not JSON (JSONDecodeError)",
        }
        return
    record = session.read_record(asked.record)
    assert record["state"] == {2: "interrupted", 3: "abandoned"}[failing]
    assert isinstance(record["pgid"], int) and group_gone(record["pgid"])


def test_the_record_s_folder_is_flushed_after_each_record_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record that was written survives a power loss: its folder is flushed each time."""
    asked = request(tmp_path, "")
    folder = asked.record.parent.stat().st_ino
    events: list[str] = []
    real_sync, real_replace = os.fsync, os.replace

    def sync(handle: int) -> None:
        if os.fstat(handle).st_ino == folder:
            events.append("folder")
        real_sync(handle)

    def replace(source: str, target: str) -> None:
        real_replace(source, target)
        if Path(target) == asked.record:
            events.append("record")

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "replace", replace)
    assert session.launch(asked).state == "exited"
    assert events == ["record", "folder"] * 3


def test_a_folder_that_cannot_be_flushed_is_a_warning_and_the_session_still_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The record is in place, so the session runs to its end and says what was not proved."""
    fail_folder_flush(monkeypatch)
    asked = request(tmp_path, "")
    result = session.launch(asked)
    assert (result.state, result.exit_code) == ("exited", 0)
    assert session.read_record(asked.record)["state"] == "exited"
    assert f"{asked.record} was written, but its folder could not be flushed" in (
        capsys.readouterr().err
    )


def test_a_link_an_agent_leaves_at_the_record_is_replaced_and_never_written_through(
    tmp_path: Path,
) -> None:
    """The agent's process may change the output folder; the record's target stays put."""
    asked = request(tmp_path, "")
    outside = tmp_path / "outside.json"
    agent = f"""
import os, time
record = {str(asked.record)!r}
while '"pgid"' not in open(record).read():
    time.sleep(0.01)
os.unlink(record)
os.symlink({str(outside)!r}, record)
"""
    (tmp_path / "agent.py").write_text(agent, encoding="utf-8")
    assert session.launch(asked).state == "exited"
    assert not asked.record.is_symlink() and not outside.exists()
    assert stat.S_IMODE(asked.record.lstat().st_mode) == 0o600
    assert session.read_record(asked.record)["state"] == "exited"


def test_a_stop_signal_is_replayed_to_the_caller_also_when_the_final_record_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record's error is raised, and the caller's own handler still gets the signal."""
    agent = "import os, signal, time\nos.kill(os.getppid(), signal.SIGTERM)\ntime.sleep(60)"
    asked = request(tmp_path, agent)
    replace, calls, got = os.replace, [0], []

    def full(source: str, target: Path) -> None:
        calls[0] += 1
        if calls[0] == 3:  # the final record
            raise OSError("disk full")
        replace(source, target)

    def mine(number: int, frame: object) -> None:
        """Stand for the caller's own handler."""
        got.append(number)

    before = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, mine)
    monkeypatch.setattr(os, "replace", full)
    try:
        with pytest.raises(OSError, match="disk full"):
            session.launch(asked)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert got == [signal.SIGTERM]


def test_a_log_that_cannot_be_opened_leaves_nothing_and_a_retry_starts(tmp_path: Path) -> None:
    """No empty record and no lock are left behind, so the same session can be started again."""
    asked = request(tmp_path, "print('x')")
    asked = session.Request(**{**asked.__dict__, "log": tmp_path / "absent" / "agent.log"})
    with pytest.raises(FileNotFoundError):
        session.launch(asked)
    assert list(asked.record.parent.iterdir()) == []
    asked.log.parent.mkdir()
    assert session.launch(asked).exit_code == 0


def test_a_session_that_ends_while_its_record_is_read_is_not_called_abandoned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read ``running``, then the harness writes ``exited`` and lets go of the lock."""
    record = tmp_path / "session.json"
    record.write_text('{"state": "running"}', encoding="utf-8")

    def ended(path: Path) -> bool:
        """Stand for a harness that finished between the read and the lock's check."""
        path.write_text('{"state": "exited"}', encoding="utf-8")
        return False

    monkeypatch.setattr(session, "_live", ended)
    assert session.read_record(record) == {"state": "exited"}


def test_a_lock_put_in_place_of_the_held_one_is_not_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a failed log open, only the lock file this launch holds is removed."""
    asked = request(tmp_path, "print('x')")
    lock, opened = session._lock_path(asked.record), os.open

    def swapped(path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        """Stand for another process replacing the lock just before the log fails to open."""
        if path == asked.log:
            lock.unlink()
            lock.write_text("theirs", encoding="utf-8")
            raise PermissionError(13, "Permission denied")
        return opened(path, flags, mode)

    monkeypatch.setattr(os, "open", swapped)
    with pytest.raises(PermissionError):
        session.launch(asked)
    assert lock.read_text(encoding="utf-8") == "theirs"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (b"", "empty or not JSON (JSONDecodeError)"),
        (b'{"state": "runn', "empty or not JSON (JSONDecodeError)"),
        (b"\xff", "empty or not JSON (UnicodeDecodeError)"),
        (b"[1]", "not a JSON object"),
    ],
)
def test_a_record_that_was_never_written_reads_abandoned_with_the_reason(
    tmp_path: Path, text: bytes, reason: str
) -> None:
    """A harness stopped before its first write leaves an empty record: not judged, no error."""
    record = tmp_path / "session.json"
    record.write_bytes(text)
    assert session.read_record(record) == {
        "state": "abandoned",
        "reason": f"the record is {reason}",
    }
    with open(tmp_path / "session.json.lock", "w") as lock:  # a harness about to write it
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert session.read_record(record)["state"] == "running"


@pytest.mark.parametrize("timeout", [0, -1, True, float("inf"), float("nan"), "60"])
def test_a_session_without_a_real_time_limit_is_refused(tmp_path: Path, timeout: float) -> None:
    """No agent starts without a finite time limit above zero."""
    asked = request(tmp_path, "open('started', 'w')", timeout)
    with pytest.raises(ValueError, match="time limit"):
        session.launch(asked)
    assert not (asked.cwd / "started").exists() and not asked.record.exists()


@pytest.mark.parametrize("field", ["log", "record"])
def test_a_log_or_record_inside_the_working_folder_is_refused(tmp_path: Path, field: str) -> None:
    """The agent works there, so nothing devloop writes about the session may."""
    asked = request(tmp_path, "")
    asked = session.Request(**{**asked.__dict__, field: asked.cwd / "x" / ".." / "file"})
    with pytest.raises(ValueError, match="inside the session's working folder"):
        session.launch(asked)


@pytest.mark.parametrize("name", ["agent.log", "session.json", "session.json.lock"])
@pytest.mark.parametrize("kind", ["file", "link"])
def test_a_launch_never_writes_over_or_through_what_is_already_there(
    tmp_path: Path, name: str, kind: str
) -> None:
    """An earlier session's file, or a link left in its place, stops the launch untouched."""
    asked = request(tmp_path, "open('started', 'w')")
    outside = tmp_path / "outside.txt"
    if kind == "file":
        (asked.log.parent / name).write_text("earlier", encoding="utf-8")
    else:
        (asked.log.parent / name).symlink_to(outside)
    with pytest.raises(FileExistsError):
        session.launch(asked)
    assert not (asked.cwd / "started").exists() and not outside.exists()
    assert [path.name for path in asked.log.parent.iterdir()] == [name]  # nothing left behind
    if kind == "file":
        assert (asked.log.parent / name).read_text(encoding="utf-8") == "earlier"


@pytest.mark.parametrize("name", ["agent.log", "session.json", "session.json.lock"])
def test_a_file_that_appears_after_the_check_is_still_not_written_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Each file is created exclusively, so losing a race is a refusal too."""
    asked = request(tmp_path, "")
    (asked.log.parent / name).write_text("earlier", encoding="utf-8")
    monkeypatch.setattr(os.path, "lexists", lambda path: False)
    with pytest.raises(FileExistsError):
        session.launch(asked)
    assert (asked.log.parent / name).read_text(encoding="utf-8") == "earlier"


def test_the_log_and_record_are_private_and_hold_no_value_and_no_prompt(tmp_path: Path) -> None:
    """Names, a length and a hash: never a variable's value or the prompt's text."""
    code = "import os; print(os.environ['A_LOGIN'] == 'sentinel-value', sorted(os.environ))"
    asked = request(tmp_path, code, A_LOGIN="sentinel-value")
    assert session.launch(asked).exit_code == 0
    text = asked.record.read_text(encoding="utf-8")
    assert "sentinel-value" not in text and "the prompt text" not in text
    record = json.loads(text)
    assert record["command"][2] == "<prompt: 15 characters>"
    assert record["prompt"]["characters"] == 15 and len(record["prompt"]["sha256"]) == 64
    assert "A_LOGIN" in record["environment"]["names"]
    assert record["permissions"]["sandbox"] == "none"
    assert record["permissions"]["enforced_by_devloop"] == "nothing"
    for path in (asked.log, asked.record):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert asked.log.read_text(encoding="utf-8").startswith("True ")


SHOWN = "<prompt: 15 characters>"


@pytest.mark.parametrize(
    ("argument", "shown"),
    [
        ("--prompt=the prompt text", f"--prompt={SHOWN}"),
        ("a:the prompt text:b:the prompt text", f"a:{SHOWN}:b:{SHOWN}"),
    ],
)
def test_a_prompt_inside_an_argument_is_left_out_of_the_record(
    tmp_path: Path, argument: str, shown: str
) -> None:
    """The prompt's text is replaced wherever it is in an argument, not only as a whole one."""
    asked = request(tmp_path, "")
    asked = session.Request(**{**asked.__dict__, "argv": (*asked.argv[:2], argument)})
    assert session.launch(asked).exit_code == 0
    text = asked.record.read_text(encoding="utf-8")
    assert "the prompt text" not in text
    assert json.loads(text)["command"][2] == shown


def test_an_empty_prompt_replaces_only_an_empty_argument(tmp_path: Path) -> None:
    """An empty prompt is in every string; the other arguments are kept as they are."""
    asked = request(tmp_path, "")
    asked = session.Request(**{**asked.__dict__, "argv": (*asked.argv[:2], ""), "prompt": ""})
    assert session.launch(asked).exit_code == 0
    command = json.loads(asked.record.read_text(encoding="utf-8"))["command"]
    assert command == [*asked.argv[:2], "<prompt: 0 characters>"]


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
        session.Result(state, code, number, 1.0, tmp_path, tmp_path, None, True)


def test_the_minimal_environment_inherits_only_the_listed_and_named_variables() -> None:
    """A token in the caller's shell is not passed unless the caller names it."""
    shell = {"PATH": "/bin", "HOME": "/h", "A_TOKEN": "t", "GIT_DIR": "g", "PROXY": "p"}
    env = session.minimal_env(inherit=["PROXY", "ABSENT"], extra={"SET": "s"}, environ=shell)
    first = f"{Path(sys.executable).parent}{os.pathsep}/bin"
    assert env.values == {"PATH": first, "HOME": "/h", "PROXY": "p", "SET": "s"}
    assert (env.mode, env.not_passed) == ("minimal", 2)


INIT = {"type": "system", "subtype": "init", "model": "model-a", "claude_code_version": "1"}
ONE = {
    "inputTokens": 1,
    "outputTokens": 2,
    "cacheReadInputTokens": 3,
    "cacheCreationInputTokens": 4,
}
NO_RESULT = "the log has no result line, so the tool reported no tokens"
BAD_USAGE = "the result line's modelUsage is missing or not token counts"


def lines(*events: object) -> list[bytes]:
    """Return a log's lines: each event as JSON, bytes as they are."""
    return [e if isinstance(e, bytes) else json.dumps(e).encode() + b"\n" for e in events]


def test_claude_s_model_and_whole_session_tokens_are_read_from_its_log() -> None:
    """The first init line's model; the last result line's usage, summed over its models."""
    other = {**ONE, "inputTokens": 10, "costUSD": 0.5}
    found = session.claude_report(
        lines(
            b"not json\n",
            b"\xff\xfe\n",
            b"[" * 100_000 + b"\n",  # nested past Python's recursion limit
            [1],
            INIT,
            {**INIT, "model": "later"},
            {"type": "result", "modelUsage": {"model-a": ONE}},
            {"type": "result", "usage": {"input_tokens": 99}, "modelUsage": {"a": ONE, "b": other}},
        )
    )
    assert (found.model, found.tokens) == ("model-a", session.Tokens(11, 4, 6, 8))
    assert found.not_known == {} and found.cli_version is None


@pytest.mark.parametrize(
    ("usage", "tokens", "reason"),
    [
        ({"m": {k: 0 for k in ONE}}, session.Tokens(0, 0, 0, 0), None),  # 0 because it said 0
        (None, None, BAD_USAGE),
        ({}, None, BAD_USAGE),
        ({"m": {**ONE, "outputTokens": True}}, None, BAD_USAGE),
        ({"m": {**ONE, "outputTokens": -1}}, None, BAD_USAGE),
        ({"m": {**ONE, "outputTokens": "7"}}, None, BAD_USAGE),
        ({"m": {"inputTokens": 1}}, None, BAD_USAGE),
        ({"m": ONE, "n": 5}, None, BAD_USAGE),
    ],
)
def test_tokens_are_zero_only_when_the_tool_said_zero(
    usage: object, tokens: session.Tokens | None, reason: str | None
) -> None:
    """Anything missing or malformed is not known, with the reason; never a partial sum."""
    found = session.claude_report(lines(INIT, {"type": "result", "modelUsage": usage}))
    assert found.tokens == tokens and found.not_known.get("tokens") == reason


def test_a_log_with_no_result_or_no_init_line_gives_none_with_the_reason() -> None:
    """A session that did not finish reported no tokens; that is not 0."""
    found = session.claude_report(lines(INIT, {"type": "assistant", "usage": {"input_tokens": 9}}))
    assert (found.model, found.tokens) == ("model-a", None)
    assert found.not_known == {"tokens": NO_RESULT}
    found = session.claude_report(lines({"type": "system", "subtype": "init", "model": 5}))
    assert found.model is None and found.not_known["model"].startswith("the log has no init line")


def claude_request(tmp_path: Path, code: str, timeout: float = 30) -> session.Request:
    """Return a request whose tool is ``claude`` and whose agent runs ``code``."""
    return session.Request(**{**request(tmp_path, code, timeout).__dict__, "tool": "claude"})


def test_a_stopped_session_still_names_its_model_and_its_tokens_are_not_known(
    tmp_path: Path,
) -> None:
    """The init line was written before the stop; no result line was."""
    code = f"import json, time\nprint(json.dumps({INIT!r}), flush=True)\ntime.sleep(60)\n"
    asked = claude_request(tmp_path, code, timeout=0.5)
    result = session.launch(asked)
    assert result.state == "timed_out"
    assert (result.reported.model, result.reported.tokens) == ("model-a", None)
    assert result.reported.not_known == {
        "tokens": NO_RESULT,
        "cli_version": "the request names no version command",
    }
    said = session.read_record(asked.record)["reported"]
    assert isinstance(said, dict) and said["tokens"] is None and said["model"] == "model-a"
    assert said["not_known"] == dict(result.reported.not_known)


def test_the_report_is_read_from_the_file_the_session_wrote_not_from_its_path(
    tmp_path: Path,
) -> None:
    """A file the agent put where the log was is not what devloop reads."""
    forged = json.dumps({**INIT, "model": "forged"})
    code = (
        "import json, os, sys\n"
        f"print(json.dumps({INIT!r}), flush=True)\n"
        "log = sys.argv[2]\n"
        "os.unlink(log)\n"
        f"open(log, 'w').write({forged!r} + chr(10))\n"
    )
    asked = claude_request(tmp_path, code)
    asked = session.Request(**{**asked.__dict__, "argv": (*asked.argv, str(asked.log))})
    assert session.launch(asked).reported.model == "model-a"
    assert "forged" in asked.log.read_text(encoding="utf-8")


def test_a_log_line_nested_too_deep_to_parse_still_leaves_a_final_record(
    tmp_path: Path,
) -> None:
    """The agent writes the log: a line no parser can read is skipped, never raised."""
    code = f"import json\nprint(json.dumps({INIT!r}))\nprint('[' * 100000)\n"
    asked = claude_request(tmp_path, code)
    result = session.launch(asked)
    assert (result.state, result.reported.model) == ("exited", "model-a")
    assert session.read_record(asked.record)["state"] == "exited"


HUGE = 10**4299  # 4300 digits: Python reads it, but not the sum of two


COUNTS = [([2**63 - 1], True), ([2**63], False), ([2**62, 2**62], False), ([HUGE, HUGE], False)]


@pytest.mark.parametrize(("counts", "known"), COUNTS)
def test_a_count_too_large_to_be_real_is_not_known(counts: list[int], known: bool) -> None:
    """A count or a sum at 2**63 or more is not known, with the reason, never a figure."""
    usage = {f"m{index}": {**ONE, "inputTokens": count} for index, count in enumerate(counts)}
    found = session.claude_report(lines(INIT, {"type": "result", "modelUsage": usage}))
    assert found.tokens == (session.Tokens(sum(counts), 2, 3, 4) if known else None)
    reason = "the result line's modelUsage has a count or a sum of 2**63 or more"
    assert found.not_known.get("tokens") == (None if known else reason)


def test_whatever_the_log_holds_the_final_record_is_written(tmp_path: Path) -> None:
    """Counts too long to write back, a lone surrogate, NaN: the record is still final."""
    usage = {"a": {**ONE, "inputTokens": HUGE}, "b": {**ONE, "inputTokens": HUGE}}
    log = [
        json.dumps({**INIT, "model": "\ud800"}),
        json.dumps({"type": "result", "modelUsage": usage}),
    ]
    asked = claude_request(tmp_path, f"print({chr(10).join(log)!r})")
    result = session.launch(asked)
    assert (result.state, result.reported.model, result.reported.tokens) == ("exited", None, None)
    assert session.read_record(asked.record)["state"] == "exited"


def test_a_model_name_keeps_only_printable_characters_and_100_of_them() -> None:
    """The name goes into the record and onto a terminal: no escapes, no 20 MB name."""
    found = session.claude_report(lines({**INIT, "model": "\x1b]0;x\x07" + "m" * 20_000_000}))
    assert found.model == "]0;x" + "m" * 96
    found = session.claude_report(lines({**INIT, "model": "\x1b\x07 "}))
    assert found.model is None and "model" in found.not_known


def test_a_log_line_over_the_limit_is_skipped_counted_and_tokens_are_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Memory stays bounded; a skipped line could be the last result line, so no figure."""
    monkeypatch.setattr(session, "_LINE_BYTES", 300)
    monkeypatch.setattr(session, "_CHUNK", 64)
    result_line = json.dumps({"type": "result", "modelUsage": {"m": ONE}})
    code = (
        f"print({json.dumps(INIT)!r})\nprint('x' * 1000)\nprint({result_line!r})\n"
        "import sys; sys.stdout.write('y' * 1000)\n"
    )
    asked = claude_request(tmp_path, code)
    reported = session.launch(asked).reported
    assert (reported.model, reported.tokens, reported.lines_skipped) == ("model-a", None, 2)
    assert reported.not_known["tokens"].startswith("2 log lines over 0 MiB were not read")
    said = session.read_record(asked.record)["reported"]
    assert isinstance(said, dict) and said["lines_skipped"] == 2


def test_log_lines_are_read_whole_in_bounded_memory_up_to_the_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lines span reads; a line with no end is dropped as it is read; later bytes are not read."""
    monkeypatch.setattr(session, "_CHUNK", 3)
    monkeypatch.setattr(session, "_LINE_BYTES", 1000)
    log = tmp_path / "log"
    read = b"first line\nsecond\n\n" + b"a" * 1_000_000 + b"\nlast, no end"
    log.write_bytes(read + b"\nwritten later\n")
    reading = session._Reading()
    tracemalloc.start()
    with open(log, "rb") as handle:
        found = list(session._lines(handle.fileno(), len(read), reading))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert found == [b"first line", b"second", b"", b"last, no end"]
    assert (reading.skipped, reading.read, reading.stopped) == (1, len(read), False)
    assert peak < 500_000  # the line alone is 1 MB


def read_lines(tmp_path: Path, data: bytes, size: int) -> tuple[list[bytes], int]:
    """Return the lines :func:`session._lines` finds in ``data``'s first ``size`` bytes."""
    log = tmp_path / "log"
    log.write_bytes(data)
    reading = session._Reading()
    with open(log, "rb") as handle:
        return list(session._lines(handle.fileno(), size, reading)), reading.skipped


def test_a_size_that_ends_inside_a_chunk_is_not_read_past(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last read is cut to the size, so bytes written after it never join a line."""
    monkeypatch.setattr(session, "_CHUNK", 4)
    assert read_lines(tmp_path, b"ab\ncdefg\n", 6) == ([b"ab", b"cde"], 0)


def test_a_line_of_exactly_the_limit_is_read_and_one_byte_more_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit is the longest line kept, with or without its line end."""
    monkeypatch.setattr(session, "_CHUNK", 3)
    monkeypatch.setattr(session, "_LINE_BYTES", 10)
    data = b"x" * 10 + b"\n" + b"z" * 11 + b"\n" + b"y" * 10
    assert read_lines(tmp_path, data, len(data)) == ([b"x" * 10, b"y" * 10], 1)
    over = b"y" * 11
    assert read_lines(tmp_path, over, len(over)) == ([], 1)


RESULT = json.dumps({"type": "result", "modelUsage": {"m": ONE}})
VERSION = tuple[str | None, str]


def test_a_log_grown_after_the_stop_is_read_and_counted_only_to_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``log_bytes`` is the size when the group was killed; later bytes are not the session's."""
    report = session._reported

    def grown(
        asked: session.Request, sink: int, size: int, version: VERSION, pending: Sequence[int]
    ) -> session.Reported:
        """Stand for a process outside the group that writes once the session is over."""
        asked.log.open("a", encoding="utf-8").write(RESULT + "\n")
        return report(asked, sink, size, version, pending)

    monkeypatch.setattr(session, "_reported", grown)
    asked = claude_request(tmp_path, f"print({json.dumps(INIT)!r})")
    result = session.launch(asked)
    assert (result.reported.model, result.reported.tokens) == ("model-a", None)
    measured = session.read_record(asked.record)["measured"]
    assert isinstance(measured, dict) and measured["log_bytes"] == len(json.dumps(INIT)) + 1


def test_a_log_cut_short_after_the_stop_is_said_to_be_read_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A log cut after the session ended may have lost its result line: tokens not known."""
    report = session._reported
    keep = len(json.dumps(INIT)) + 1

    def cut(
        asked: session.Request, sink: int, size: int, version: VERSION, pending: Sequence[int]
    ) -> session.Reported:
        """Stand for a process outside the group that cuts the log once the session is over."""
        os.truncate(asked.log, keep)
        return report(asked, sink, size, version, pending)

    monkeypatch.setattr(session, "_reported", cut)
    asked = claude_request(tmp_path, f"print({json.dumps(INIT)!r})\nprint({RESULT!r})")
    reported = session.launch(asked).reported
    size = keep + len(RESULT) + 1
    assert (reported.model, reported.tokens) == ("model-a", None)
    assert reported.not_known["tokens"] == (
        f"the log was cut after the session ended: {keep} of {size} bytes were read"
    )


def test_a_log_grown_to_any_size_is_read_only_to_its_cap(tmp_path: Path) -> None:
    """An agent that makes its log 8 TiB long (one call, a sparse file) cannot stall the end."""
    code = f"import os\nprint({json.dumps(INIT)!r})\nprint({RESULT!r}, flush=True)\n"
    asked = claude_request(tmp_path, code + "os.ftruncate(1, 2**43)\n")  # 2**50 is over ext4's
    results: list[session.Result] = []
    thread = threading.Thread(target=lambda: results.append(session.launch(asked)), daemon=True)
    thread.start()
    thread.join(timeout=15)
    assert results, "the launch was still reading the log"
    reported = results[0].reported
    assert (results[0].state, reported.model, reported.tokens) == ("exited", "model-a", None)
    assert reported.not_known["tokens"] == (
        f"the log is over 256 MiB ({2**43} bytes); only its start was read"
    )
    assert session.read_record(asked.record)["state"] == "exited"


def test_a_stop_during_a_long_read_of_the_log_is_obeyed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read ends at the next chunk, the record is final and the signal is delivered."""
    monkeypatch.setattr(session, "_LOG_BYTES", 2**43)
    pread, reads = os.pread, [0]

    def slow(handle: int, length: int, offset: int) -> bytes:
        """Read, and be sent SIGTERM on the third read; refuse to read on for ever."""
        reads[0] += 1
        assert reads[0] < 1000, "the read went on after the stop"
        if reads[0] == 3:
            signal.raise_signal(signal.SIGTERM)
        return pread(handle, length, offset)

    monkeypatch.setattr(os, "pread", slow)
    asked = claude_request(tmp_path, "import os\nos.ftruncate(1, 2**43)\n")
    stops: list[int] = []
    caller = signal.signal(signal.SIGTERM, lambda number, frame: stops.append(number))
    try:
        reported = session.launch(asked).reported
    finally:
        signal.signal(signal.SIGTERM, caller)
    gap = f"a signal to the harness stopped the log's read after {3 * session._CHUNK} bytes"
    assert (reads[0], stops, reported.tokens) == (3, [signal.SIGTERM], None)
    assert reported.not_known["tokens"] == reported.not_known["model"] == gap
    assert session.read_record(asked.record)["state"] == "exited"


#: The agent forks a child that leaves its group, then exits only once the child has left:
#: the launch kills the group when the agent ends, and a child still in it would die
#: before it could escape (the test then waited for a pid file never written).
ESCAPER = """
import os, sys, time
os.write(1, {init!r} + b"\\n" + b"x\\n" * 100000)
if os.fork() == 0:
    os.setsid()
    open({pid!r} + ".new", "w").write(str(os.getpid()))
    os.rename({pid!r} + ".new", {pid!r})
    while True:
        os.lseek(1, 0, os.SEEK_SET)
while not os.path.exists({pid!r}):
    time.sleep(0.01)
"""


def test_a_process_that_left_the_group_and_seeks_the_log_cannot_hold_the_launch(
    tmp_path: Path,
) -> None:
    """The log is read at devloop's own offsets, up to its size when the session stopped."""
    pid = str(tmp_path / "escaped.pid")
    asked = claude_request(tmp_path, ESCAPER.format(init=json.dumps(INIT).encode(), pid=pid))
    results: list[session.Result] = []
    thread = threading.Thread(target=lambda: results.append(session.launch(asked)), daemon=True)
    thread.start()
    thread.join(timeout=20)
    returned = bool(results)  # before the escaped process is stopped
    os.kill(int(written(Path(pid))), signal.SIGKILL)
    thread.join(timeout=20)
    assert returned and results[0].reported.model == "model-a"


def test_a_tool_devloop_cannot_read_reports_nothing_known(tmp_path: Path) -> None:
    """No reader for the tool is a reason, not an empty report."""
    reported = session.launch(request(tmp_path, f"print({json.dumps(INIT)!r})")).reported
    assert (reported.model, reported.tokens) == (None, None)
    assert reported.not_known["tokens"] == "devloop has no reader for the tool 'fake'"


VERSIONS = [
    ("print('2.1.0 (Some Code)'); print('more')", "2.1.0 (Some Code)", ""),
    ("print('  1.2\\x1b[0m\\x07  ')", "1.2[0m", ""),
    ("print('v' * 5000)", "v" * 100, ""),
    ("", None, "the version command printed nothing in time"),
    (
        "import sys; print('on stderr', file=sys.stderr)",
        None,
        "the version command printed nothing",
    ),
    ("import time; time.sleep(60)", None, "the version command printed nothing in time"),
    ("import sys\nwhile True: sys.stdout.write('x' * 65536)", "x" * 100, ""),
]


@pytest.mark.parametrize(("code", "version", "reason"), VERSIONS)
def test_the_version_is_the_first_line_bounded_or_not_known_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, version: str | None, reason: str
) -> None:
    """A binary that hangs, floods or prints nothing cannot hold up or fill anything."""
    monkeypatch.setattr(session, "_REAP", 0.5)
    pid_file = tmp_path / "pid"
    binary = tmp_path / "tool.py"
    binary.write_text(
        f"import os\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\n{code}\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    found = session.cli_version([sys.executable, str(binary)], {"PATH": os.environ["PATH"]})
    assert time.monotonic() - started < 10
    assert found[0] == version and found[1].startswith(reason)
    assert gone(int(written(pid_file)))


def test_the_version_read_stops_at_its_byte_limit_without_waiting(tmp_path: Path) -> None:
    """4 KiB with no line end is enough: the probe is stopped then, not at its time limit."""
    binary = tmp_path / "tool.py"
    binary.write_text(
        "import sys, time\nsys.stdout.write('v' * 5000)\nsys.stdout.flush()\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    found = session.cli_version([sys.executable, str(binary)], {"PATH": os.environ["PATH"]})
    assert time.monotonic() - started < session._REAP / 2
    assert found == ("v" * 100, "")


def test_a_version_command_that_cannot_be_run_is_not_known(tmp_path: Path) -> None:
    """The launch goes on: the version is None, with the reason."""
    found = session.cli_version([str(tmp_path / "absent"), "--version"], {})
    assert found == (None, "the version command could not be run: FileNotFoundError")


def test_a_request_for_a_tool_holds_its_full_path_and_the_minimal_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The binary is looked up once on the session's own PATH; a token is not inherited."""
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent))
    monkeypatch.setenv("A_TOKEN", "t")
    settings = session.Settings(("Read", "Bash(git *)"), 7)
    asked = session.request("claude", "do it", tmp_path / "w", 60, settings, tmp_path / "o")
    assert asked.argv == tuple(session.claude_argv(str(binary), "do it", settings.allowed_tools, 7))
    assert asked.version_argv == (str(binary), "--version")
    assert (asked.log, asked.record) == (tmp_path / "o/agent.log", tmp_path / "o/session.json")
    assert asked.environment.mode == "minimal" and "A_TOKEN" not in asked.environment.values
    assert (asked.tool, asked.prompt, asked.cwd, asked.timeout) == (
        "claude",
        "do it",
        tmp_path / "w",
        60,
    )
    elsewhere = session.minimal_env(extra={"PATH": str(tmp_path)})
    with pytest.raises(FileNotFoundError, match="claude not found; install Claude Code"):
        session.request("claude", "do it", tmp_path, 60, settings, tmp_path, environment=elsewhere)


@pytest.mark.parametrize(
    ("tool", "prompt", "message"),
    [
        ("nosuchtool", "do it", "unknown tool 'nosuchtool'; the tools are: claude, gemini"),
        ("claude", "--dangerously-skip-permissions", "cannot be empty or start with '-'"),
        ("claude", " \n", "cannot be empty or start with '-'"),
    ],
)
def test_a_request_for_an_unknown_tool_or_an_option_like_prompt_is_refused(
    tmp_path: Path, tool: str, prompt: str, message: str
) -> None:
    """Only a tool in the table is ever run, and a prompt is never read as an option."""
    settings = session.Settings((), 1)
    with pytest.raises(ValueError, match=message):
        session.request(tool, prompt, tmp_path, 60, settings, tmp_path)
