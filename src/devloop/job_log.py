"""What devloop writes to a GitHub Actions job log, kept from being read as commands.

A runner reads a line of a job's output as a command when the line starts with ``::``
(after leading spaces), and also when ``##[`` appears anywhere in it: the older form,
still honoured. Text from a pull request (a file name, a value in its ``devloop.toml``),
a model or an API reaches many printed lines, so two things are done:

- devloop's own commands are built here (:func:`error`, :func:`notice`) with GitHub's
  encoding: ``%``, carriage return and line feed in the message, and also ``:`` and
  ``,`` in a property such as the title;
- in GitHub Actions the console entry runs inside :func:`guard`, which judges every
  line written to standard output and standard error and makes one that could be a
  command inert, in a way that shows (:func:`inert`). devloop's own commands pass.

A line is the text between line ends, and a line end is a carriage return or a line
feed. It is judged whole: nothing of it is written before its end, whatever the
chunking, and a flush releases nothing. Outside GitHub Actions the streams are not
touched. What does not go through the two streams is not guarded: a subprocess that
inherits the real file descriptors must have its output captured.
"""

from __future__ import annotations

import io
import re
import sys
import threading
import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TextIO

#: The exact lines :func:`error` and :func:`notice` returned in this process.
_OWN: set[str] = set()


def _data(text: str) -> str:
    """Return ``text`` as a command's message: one line.

    ``%`` goes first, or the ``%`` of ``%0A`` would be encoded again.
    """
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _property(text: str) -> str:
    """Return ``text`` as a command property's value, which ``:`` or ``,`` would end."""
    return _data(text).replace(":", "%3A").replace(",", "%2C")


def _command(name: str, title: str, message: str) -> str:
    """Return the ``name`` command with its title and message encoded, and remember it."""
    line = f"::{name} title={_property(title)}::{_data(message)}"
    _OWN.add(line)
    return line


def error(title: str, message: str) -> str:
    """Return the ``::error`` command that shows ``message`` under ``title`` on the run."""
    return _command("error", title, message)


def notice(title: str, message: str) -> str:
    """Return the ``::notice`` command that shows ``message`` under ``title`` on the run."""
    return _command("notice", title, message)


def _visible(char: str) -> str:
    """Return ``char``, or its escape when it is a control, format or surrogate character."""
    if char == "\t" or unicodedata.category(char) not in {"Cc", "Cf", "Cs"}:
        return char
    code = ord(char)
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"


def inert(line: str) -> str:
    """Return ``line`` so that a runner reads no command in it; a harmless line is unchanged.

    A control character other than a tab, a format character (zero-width ones included)
    or a lone surrogate is shown as its escape, so nothing unseen sits inside what the
    runner matches. Then ``##[`` is shown as ``# #[``, and a line whose first text is
    ``::`` gets ``> `` in front. Each is one edit from the original, so a file name can
    still be found. Making an inert line inert again changes nothing.
    """
    shown = "".join(map(_visible, line)).replace("##[", "# #[")
    return f"> {shown}" if shown.lstrip().startswith("::") else shown


_LINE = re.compile(r"[^\r\n]*[\r\n]")


class _Guarded(io.TextIOBase):
    """A text stream that writes each whole line through :func:`inert`.

    It offers no ``buffer``, ``detach`` or ``fileno``: each would be a way round it.
    """

    def __init__(self, raw: TextIO) -> None:
        """Guard ``raw``, the real stream."""
        self._raw = raw
        self._held = ""
        self._lock = threading.Lock()
        #: How many lines were written altered.
        self.altered = 0

    def isatty(self) -> bool:
        """Return whether the real stream is a terminal."""
        return self._raw.isatty()

    def writable(self) -> bool:
        """Return True: this stream is written to."""
        return True

    def _emit(self, text: str, end: str) -> None:
        """Write one line and its end to the real stream, inert unless it is devloop's own."""
        shown = text if text in _OWN else inert(text)
        self.altered += shown != text
        self._raw.write(shown + end)

    def write(self, text: str) -> int:
        """Hold ``text`` and write every line it completes; return its length."""
        with self._lock:
            held, self._held = self._held + text, ""
            end = 0
            try:
                for found in _LINE.finditer(held):
                    end = found.end()
                    self._emit(found.group()[:-1], found.group()[-1])
            except BaseException:
                end = len(held)  # what could not be written is not written twice
                raise
            finally:
                self._held = held[end:]
            if end:
                self._raw.flush()
        return len(text)

    def flush(self) -> None:
        """Flush the real stream. A held, unfinished line stays held."""
        self._raw.flush()

    def finish(self) -> None:
        """Write what is still held, judged as a line, and flush."""
        with self._lock:
            held, self._held = self._held, ""
            if held:
                self._emit(held, "")
            self._raw.flush()


@contextmanager
def guard(environ: Mapping[str, str]) -> Iterator[None]:
    """Guard standard output and standard error while ``GITHUB_ACTIONS`` is ``true``.

    Anywhere else this does nothing. On the way out the streams are put back, and when
    any line was altered one line on standard error says how many and how they are shown.
    """
    if environ.get("GITHUB_ACTIONS") != "true":
        yield
        return
    real = (sys.stdout, sys.stderr)
    guarded = (_Guarded(real[0]), _Guarded(real[1]))
    sys.stdout, sys.stderr = guarded
    try:
        yield
    finally:
        sys.stdout, sys.stderr = real
        for stream in guarded:
            stream.finish()
        count = guarded[0].altered + guarded[1].altered
        if count:
            lines = "1 output line" if count == 1 else f"{count} output lines"
            print(
                f"devloop: {lines} could be read as workflow commands and are shown altered: "
                "a space inside the doubled '#' before '[', '> ' before a leading '::', "
                "and a control or invisible character as its escape.",
                file=real[1],
            )
