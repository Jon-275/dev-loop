"""In GitHub Actions, the ``devloop`` command writes no line a runner reads as a command.

Except its own ``::error`` and ``::notice`` lines, and only through ``cli.entry``.

The runner reads ``::name::`` at the start of a line and ``##[name]`` anywhere in one
(``design-job-log-lines.md``). States: the text held for an unfinished line, the count of
altered lines, and the lines devloop's own functions returned. Invariants I1 to I7 are
named beside the test that holds each.
"""

from __future__ import annotations

import io
import os
import random
import re
import subprocess
import sys
import threading
import time
import tomllib
import unicodedata
from importlib import metadata
from pathlib import Path

import pytest

from devloop import cli, job_log
from devloop.review import gitread

ON = {"GITHUB_ACTIONS": "true"}
ALPHABET = ["#", "[", ":", " ", "\t", "\n", "\r", "%", ">", "a", "\x0b", "\u2028", "\x1b"]
ALPHABET += ["\u200b", "\u00a0", "\udcc2", "]", "e", "\ufeff", "\ufe0f", "\u3164", "\u00e9"]


def _lines(text: str) -> list[str]:
    """Return ``text`` cut where a runner cuts it: at a carriage return or a line feed."""
    return re.split(r"[\r\n]", text)


def _is_command(line: str) -> bool:
    """Return whether a runner could read ``line`` as a command, or part of it unseen."""
    hidden = any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char != "\t" for char in line)
    ascii_only = "".join(char for char in line if ord(char) < 0x80)  # what a loose match sees
    return hidden or "##[" in ascii_only or ascii_only.lstrip().startswith("::")


def _through(chunks: list[str], flush: bool = True) -> tuple[str, int]:
    """Write ``chunks`` through a guarded stream; return what came out and the altered count."""
    raw = io.StringIO()
    stream = job_log._Guarded(raw)
    for chunk in chunks:
        stream.write(chunk)
        if flush:
            stream.flush()
    stream.finish()
    return raw.getvalue(), stream.altered


def test_no_text_however_it_is_cut_up_comes_out_as_a_command() -> None:
    """I1, I2, I5: 20,000 texts from the characters that matter, in random chunks."""
    rng = random.Random(20261130)
    for _ in range(20_000):
        text = "".join(rng.choices(ALPHABET, k=rng.randint(0, 24)))
        cuts = sorted(rng.sample(range(len(text) + 1), k=min(len(text), rng.randint(0, 4))))
        chunks = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]
        out, altered = _through(chunks)
        assert not [line for line in _lines(out) if _is_command(line)], repr(text)
        assert _lines(out) == [job_log.inert(line) for line in _lines(text)], repr(text)
        changed = sum(1 for line in _lines(text) if job_log.inert(line) != line)
        assert altered == changed, repr(text)


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("docs/b ##[warning]x.md", "docs/b # #[warning]x.md"),
        ("###[error]x", "## #[error]x"),
        ("::notice::x", "> ::notice::x"),
        ("  \u00a0::set-output name=a::b", ">   \u00a0::set-output name=a::b"),
        ("a\x1b[31m", "a\\x1b[31m"),
        ("#\u200b#[error]x", "#\\u200b#[error]x"),
        ("\udcc2\udca0::error::x", "\\udcc2\\udca0::error::x"),
        ("plain: a::b #[x] ## [y]\tz", "plain: a::b #[x] ## [y]\tz"),
        ("#\ufe0f#[error]x", "# \ufe0f#[error]x"),  # a variation selector hides nothing
        ("#\u00e9#\u00e9[x", "# \u00e9#\u00e9[x"),
        ("\ufe0f::error::x", "> \ufe0f::error::x"),
        ("\u3164 :\u00e9:x", "> \u3164 :\u00e9:x"),
        ("\u2028::error::x", "> \u2028::error::x"),
        ("tag \U000e0067", "tag \\U000e0067"),
        ("#\U000e0100#[x", "# \U000e0100#[x"),  # a selector above U+FFFF hides nothing either
        ("\U000e0100::error::x", "> \U000e0100::error::x"),
        (": note", ": note"),
        ("caf\u00e9: x: y", "caf\u00e9: x: y"),
        ("docs/caf\u00e9 #1 [draft].md", "docs/caf\u00e9 #1 [draft].md"),
    ],
)
def test_a_line_is_made_inert_in_a_way_that_shows(line: str, shown: str) -> None:
    assert job_log.inert(line) == shown and job_log.inert(shown) == shown


def test_a_flush_never_releases_half_a_line() -> None:
    """I2: ``#`` then ``#[error]`` in two writes is still one line when it is judged."""
    raw = io.StringIO()
    stream = job_log._Guarded(raw)
    stream.write("#")
    stream.flush()
    assert raw.getvalue() == ""
    stream.write("#[error]x\nnext")
    assert raw.getvalue() == "# #[error]x\n"
    stream.finish()
    assert raw.getvalue() == "# #[error]x\nnext"


def test_text_with_nothing_to_alter_is_written_as_it_was() -> None:
    """I3: the same bytes, line ends included, and each line reaches the stream at once."""
    text = "a\r\nb\rc\n\nlast without an end"
    assert _through([text]) == (text, 0)
    assert _through(list(text), flush=False) == (text, 0)


class _Recording(io.StringIO):
    """A stream that records each write, and what it held at each flush."""

    def __init__(self) -> None:
        super().__init__()
        self.flushed: list[str] = []
        self.writes: list[str] = []

    def write(self, text: str) -> int:
        self.writes.append(text)
        return super().write(text)

    def flush(self) -> None:
        self.flushed.append(self.getvalue())


def test_each_finished_line_is_flushed_to_the_real_stream() -> None:
    raw = _Recording()
    stream = job_log._Guarded(raw)
    assert stream.write("one\ntwo\nthr") == 11
    assert raw.flushed[-1] == "one\ntwo\n"
    assert raw.writes == ["one\n", "two\n"]  # a line and its end in one write
    stream.finish()
    assert raw.flushed[-1] == "one\ntwo\nthr"


def test_devloop_s_own_command_passes_only_as_a_whole_line() -> None:
    """I7: a copy with one more character, before or after, is not the own line."""
    own = job_log.error("PR size", "too large")
    assert _through([f"{own}\n"]) == (f"{own}\n", 0)
    assert _through([f"{own} \n"]) == (f"> {own} \n", 1)
    assert _through([f" {own}\n"]) == (f">  {own}\n", 1)
    assert _through(["::error title=PR size::not devloop's\n"])[1] == 1


def test_the_guard_is_on_only_in_github_actions(capsys: pytest.CaptureFixture[str]) -> None:
    """I4: anywhere else the two streams are the very objects they were."""
    before = (sys.stdout, sys.stderr)
    values = ("false", "1", "TRUE")
    off: list[dict[str, str]] = [{}, *({"GITHUB_ACTIONS": value} for value in values)]
    for environ in off:
        with job_log.guard(environ):
            assert (sys.stdout, sys.stderr) == before
    with job_log.guard(ON):
        assert isinstance(sys.stdout, job_log._Guarded)
        assert isinstance(sys.stderr, job_log._Guarded)
        print("a ##[error]b")
        print("::notice::c", file=sys.stderr)
        print("##[held]", end="")  # no line end: written, judged, when the guard ends
        print("##[kept]", end="", file=sys.stderr)
    assert (sys.stdout, sys.stderr) == before
    out, err = capsys.readouterr()
    assert out == "a # #[error]b\n# #[held]"
    assert err.startswith("> ::notice::c\n# #[kept]\ndevloop: 4 output lines were altered")
    with pytest.raises(RuntimeError), job_log.guard(ON):
        raise RuntimeError("the body failed")
    assert (sys.stdout, sys.stderr) == before


def test_altered_lines_are_counted_and_said(capsys: pytest.CaptureFixture[str]) -> None:
    """I5: nothing is hidden; a run with no altered line says nothing."""
    with job_log.guard(ON):
        print("fine")
    assert capsys.readouterr() == ("fine\n", "")
    with job_log.guard(ON):
        print("a ##[x]\n::b::")
        print("##[c]", file=sys.stderr)
    err = capsys.readouterr().err
    assert "devloop: 3 output lines were altered for the job log" in err
    assert not [line for line in _lines(err) if _is_command(line)]


def test_a_guarded_stream_offers_no_way_round_itself(tmp_path: Path) -> None:
    """Over a real file, which has a descriptor and a buffer of its own to offer."""
    with (tmp_path / "log").open("w") as raw:
        _no_way_round(job_log._Guarded(raw))


def _no_way_round(stream: job_log._Guarded) -> None:
    for name in ("buffer", "detach", "fileno"):
        with pytest.raises((AttributeError, OSError)):
            getattr(stream, name)()
    assert stream.isatty() is False and stream.writable()


def test_two_threads_writing_parts_of_lines_still_give_no_command() -> None:
    raw = io.StringIO()
    stream = job_log._Guarded(raw)
    first, second = threading.Event(), threading.Event()

    def one() -> None:
        stream.write("#")
        first.set()
        second.wait()
        stream.write("ok\n")

    def two() -> None:
        first.wait()
        stream.write("#[error]x")
        second.set()

    threads = [threading.Thread(target=one), threading.Thread(target=two)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stream.finish()
    assert raw.getvalue() == "# #[error]xok\n"


class _Broken(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError("closed pipe")


def test_a_stream_that_cannot_be_written_raises_once_and_holds_nothing() -> None:
    stream = job_log._Guarded(_Broken())
    with pytest.raises(OSError, match="closed pipe"):
        stream.write("line\nmore")
    stream.finish()  # nothing is held, so nothing is written or raised again


def test_a_broken_standard_output_costs_standard_error_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """I5: the other stream's last line and the count are still written; the error is raised."""
    out, err = _Broken(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    with pytest.raises(OSError, match="closed pipe"), job_log.guard(ON):
        print("lost", end="")
        print("why it failed ##[x]", end="", file=sys.stderr)
    assert err.getvalue().startswith("why it failed # #[x]\ndevloop: 1 output line was altered")


def test_a_long_line_costs_its_length_once() -> None:
    """A line of 2 MB in small writes: searching the held text again each time took minutes."""
    raw = io.StringIO()
    stream = job_log._Guarded(raw)
    started = time.monotonic()
    for _ in range(20_000):
        stream.write("k" * 100)
    stream.write("\n")
    assert len(raw.getvalue()) == 2_000_001
    assert time.monotonic() - started < 5


def test_a_character_the_real_stream_would_drop_is_shown_first() -> None:
    """An ``ignore`` handler removes it after the line was judged, and joins what it parted."""
    data = io.BytesIO()
    raw = io.TextIOWrapper(data, encoding="ascii", errors="ignore", newline="")
    stream = job_log._Guarded(raw)
    stream.write("#\u00e9#[warning]w \u00e9::error::k\n\u00e9::error::k\n")
    stream.finish()
    assert data.getvalue() == b"#\\xe9#[warning]w \\xe9::error::k\n\\xe9::error::k\n"


def test_devloop_s_own_command_shows_an_invisible_character_too() -> None:
    line = job_log.error("Changelog fragment", "a\x1b[31m\u202eb")
    assert line == "::error title=Changelog fragment::a\\x1b[31m\\u202eb"
    assert _through([f"{line}\n"]) == (f"{line}\n", 0)


def _entry(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fail: BaseException
) -> tuple[int, str]:
    def main(argv: list[str] | None = None) -> int:
        raise fail

    monkeypatch.setattr(cli, "main", main)
    code = cli.entry([], ON)
    return code, capsys.readouterr().err


def test_an_uncaught_error_s_traceback_goes_through_the_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """I6: exit 1, the traceback shown, and the planted line in its message inert."""
    code, err = _entry(monkeypatch, capsys, RuntimeError("bad\n::error::planted ##[x]"))
    assert code == 1 and "Traceback" in err and "RuntimeError: bad" in err
    assert "> ::error::planted # #[x]" in err
    assert not [line for line in _lines(err) if _is_command(line)]


def test_an_interrupt_and_an_exit_message_go_through_the_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, err = _entry(monkeypatch, capsys, KeyboardInterrupt())
    assert code == 130 and "KeyboardInterrupt" in err
    code, err = _entry(monkeypatch, capsys, SystemExit("stop\n::error::x"))
    assert code == 1 and "> ::error::x" in err
    assert _entry(monkeypatch, capsys, SystemExit(3)) == (3, "")
    assert _entry(monkeypatch, capsys, SystemExit(None)) == (0, "")
    code, err = _entry(monkeypatch, capsys, GeneratorExit("odd\n::error::y"))
    assert code == 1 and "> ::error::y" in err  # nothing is left for the interpreter to print


def test_entry_returns_main_s_code_and_restores_the_streams(
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = (sys.stdout, sys.stderr)
    assert cli.entry(["no-such-command"], ON) == 2  # argparse's own exit
    assert (sys.stdout, sys.stderr) == before
    assert "invalid choice" in capsys.readouterr().err
    assert cli.entry(["no-such-command"], {}) == 2


def test_a_file_name_in_the_size_report_is_no_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end: the report's lines carry names a pull request chose."""
    (tmp_path / "devloop.toml").write_text('[framework]\nversion = "0.1"\n')
    report = ["Largest 2 files:", "  1  (+1 -0)  docs/b ##[warning]x.md", "  1  a\n::notice::y"]
    monkeypatch.setattr(cli, "run_size", lambda *_: (0, report))
    monkeypatch.setattr(cli, "_summary", lambda *_: None)
    assert cli.entry(["size", "--root", str(tmp_path)], ON) == 0
    out, err = capsys.readouterr()
    assert "docs/b # #[warning]x.md" in out and "> ::notice::y" in out
    assert not [line for line in _lines(out + err) if _is_command(line)]
    assert "devloop: 2 output lines were altered" in err


def test_the_installed_command_runs_entry() -> None:
    scripts = metadata.entry_points(group="console_scripts")
    assert [script.value for script in scripts if script.name == "devloop"] == ["devloop.cli:entry"]


def test_no_module_writes_to_the_log_round_the_two_streams() -> None:
    """The guard stands on ``sys.stdout`` and ``sys.stderr``: nothing may write beside them."""
    source = Path(job_log.__file__).parent
    ways = (".buffer", "os.write(", "__stdout__", "__stderr__")
    found = [
        f"{path.relative_to(source)}: {way}"
        for path in sorted(source.rglob("*.py"))
        if "bench" not in path.parts
        for way in ways
        if way in path.read_text()
    ]
    assert found == []


def test_what_git_says_is_printed_through_the_guarded_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Git names paths in its errors: left to the inherited descriptor they skip the guard."""
    fake = tmp_path / "git"
    fake.write_text("#!/bin/sh\necho 'fatal: path ##[error]x' >&2\necho out\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    with job_log.guard(ON):
        assert gitread.run_git(["status"], tmp_path) == "out\n"
    assert "fatal: path # #[error]x\n" in capsys.readouterr().err


def test_a_failed_git_raises_as_before_whatever_bytes_it_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A path that is not UTF-8 in git's error is shown escaped, and the error is git's."""
    fake = tmp_path / "git"
    script = '#!/bin/sh\nprintf \'fatal: caf\\351\\n\' >&2\nprintf "$2"\nexit "$1"\n'
    fake.write_text(script)
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    out = "a\\r\\nb\\rc"
    assert gitread.run_git(["0", out], tmp_path) == "a\nb\nc"  # line ends as text mode read them
    with pytest.raises(subprocess.CalledProcessError) as failed:
        gitread.run_git(["3", out], tmp_path)
    assert failed.value.returncode == 3 and failed.value.output == "a\nb\nc"
    with pytest.raises(UnicodeDecodeError):  # as before: output that is not text is refused
        gitread.run_git(["0", "a\\377"], tmp_path)
    assert capsys.readouterr().err == "fatal: caf\\xe9\n" * 3


class _Slow(io.StringIO):
    """A stream whose second write waits, so another thread can try to write meanwhile."""

    def __init__(self) -> None:
        super().__init__()
        self.inside, self.go, self.count = threading.Event(), threading.Event(), 0

    def write(self, text: str) -> int:
        self.count += 1
        if self.count == 2:
            self.inside.set()
            self.go.wait(5)
        return super().write(text)


def test_a_write_that_arrives_during_another_loses_nothing() -> None:
    """One lock: the second writer waits for the first, and its text is not dropped."""
    raw = _Slow()
    stream = job_log._Guarded(raw)
    first = threading.Thread(target=stream.write, args=("x\ny\nfrom the first ",))
    second = threading.Thread(target=stream.write, args=("from the second",))
    first.start()
    assert raw.inside.wait(5)
    second.start()
    second.join(0.2)  # without the lock it has finished by now, into a list about to be replaced
    raw.go.set()
    first.join()
    second.join()
    stream.finish()
    assert raw.getvalue() == "x\ny\nfrom the first from the second"


def test_the_real_command_is_guarded_in_github_actions(tmp_path: Path) -> None:
    """The wiring: run as a process, with nothing passed in but the environment."""
    environ = {**os.environ, "GITHUB_ACTIONS": "true"}
    done = subprocess.run(
        [sys.executable, "-m", "devloop.cli", "x ##[error]y"],
        capture_output=True,
        text=True,
        env=environ,
        cwd=tmp_path,
        check=False,
    )
    assert done.returncode == 2 and "# #[error]y" in done.stderr
    assert not [line for line in _lines(done.stderr) if _is_command(line)]
    local = {name: value for name, value in environ.items() if name != "GITHUB_ACTIONS"}
    done = subprocess.run(
        [sys.executable, "-m", "devloop.cli", "x ##[error]y"],
        capture_output=True,
        text=True,
        env=local,
        cwd=tmp_path,
        check=False,
    )
    assert done.returncode == 2 and "x ##[error]y" in done.stderr
    project = tomllib.loads((Path(cli.__file__).parents[2] / "pyproject.toml").read_text())
    assert project["project"]["scripts"]["devloop"] == "devloop.cli:entry"
