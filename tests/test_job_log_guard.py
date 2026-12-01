"""In GitHub Actions, no line devloop prints can be read by the runner as a command.

The runner reads ``::name::`` at the start of a line and ``##[name]`` anywhere in one
(``design-job-log-lines.md``). States: the text held for an unfinished line, the count of
altered lines, and the lines devloop's own functions returned. Invariants I1 to I7 are
named beside the test that holds each.
"""

from __future__ import annotations

import io
import random
import re
import sys
import threading
import unicodedata
from importlib import metadata
from pathlib import Path

import pytest

from devloop import cli, job_log
from devloop.review import gitread

ON = {"GITHUB_ACTIONS": "true"}
ALPHABET = ["#", "[", ":", " ", "\t", "\n", "\r", "%", ">", "a", "\x0b", " ", "\x1b"]
ALPHABET += ["​", " ", "\udcc2", "]", "e", "﻿"]


def _lines(text: str) -> list[str]:
    """Return ``text`` cut where a runner cuts it: at a carriage return or a line feed."""
    return re.split(r"[\r\n]", text)


def _is_command(line: str) -> bool:
    """Return whether a runner could read ``line`` as a command, or part of it unseen."""
    hidden = any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char != "\t" for char in line)
    return hidden or "##[" in line or line.lstrip().startswith("::")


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
        ("   ::set-output name=a::b", ">    ::set-output name=a::b"),
        ("a\x1b[31m", "a\\x1b[31m"),
        ("#​#[error]x", "#\\u200b#[error]x"),
        ("\udcc2\udca0::error::x", "\\udcc2\\udca0::error::x"),
        ("plain: a::b #[x] ## [y]\tz", "plain: a::b #[x] ## [y]\tz"),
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
    """A stream that records what it held at each flush."""

    def __init__(self) -> None:
        super().__init__()
        self.flushed: list[str] = []

    def flush(self) -> None:
        self.flushed.append(self.getvalue())


def test_each_finished_line_is_flushed_to_the_real_stream() -> None:
    raw = _Recording()
    stream = job_log._Guarded(raw)
    stream.write("one\ntwo\nthr")
    assert raw.flushed[-1] == "one\ntwo\n"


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
    for environ in ({}, {"GITHUB_ACTIONS": "false"}, {"GITHUB_ACTIONS": "1"}):
        with job_log.guard(environ):
            assert (sys.stdout, sys.stderr) == before
    with job_log.guard(ON):
        assert isinstance(sys.stdout, job_log._Guarded)
        assert isinstance(sys.stderr, job_log._Guarded)
        print("a ##[error]b")
        print("::notice::c", file=sys.stderr)
    assert (sys.stdout, sys.stderr) == before
    out, err = capsys.readouterr()
    assert out == "a # #[error]b\n"
    assert err.startswith("> ::notice::c\n")


def test_altered_lines_are_counted_and_said(capsys: pytest.CaptureFixture[str]) -> None:
    """I5: nothing is hidden; a run with no altered line says nothing."""
    with job_log.guard(ON):
        print("fine")
    assert capsys.readouterr() == ("fine\n", "")
    with job_log.guard(ON):
        print("a ##[x]\n::b::")
        print("##[c]", file=sys.stderr)
    err = capsys.readouterr().err
    assert "devloop: 3 output lines could be read as workflow commands" in err
    assert not [line for line in _lines(err) if _is_command(line)]


def test_a_guarded_stream_offers_no_way_round_itself() -> None:
    stream = job_log._Guarded(io.StringIO())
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
        stream.write("line\n")
    stream.finish()  # nothing is held, so nothing is written or raised again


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
    assert "devloop: 2 output lines" in err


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
