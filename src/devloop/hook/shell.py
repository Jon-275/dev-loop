"""A plain subset of the shell, split into simple commands, for ``devloop hook``.

The hook must judge every command a line of shell text runs, so this splitter reads
only a small, plain subset of the shell (bash and zsh alike) and refuses the rest with
:class:`Refused`: expansions, substitutions, globs, groups, here-documents, comments,
history and any character other than printable ASCII, tab and newline. What it accepts
it splits as the shell would: at ``;``, ``&&``, ``||``, ``|``, ``|&``, ``&`` and
newlines, with quotes removed and redirections set apart from the words.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Outside quotes, these characters are refused: expansions, globs, groups, history.
_REFUSED = {
    "$": "an expansion ($)",
    "`": "a command substitution (`)",
    "(": "a subshell or substitution (()",
    ")": "a subshell or substitution ())",
    "{": "a brace group or expansion ({)",
    "}": "a brace group or expansion (})",
    "*": "a glob (*)",
    "?": "a glob (?)",
    "[": "a glob or test ([)",
    "]": "a glob or test (])",
    "~": "a home-folder expansion (~)",
    "!": "a history expansion or negation (!)",
}


class Refused(Exception):
    """A tool call the hook refuses; the message is the reason the agent is shown."""


@dataclass
class Simple:
    """One simple command: its words, and its redirections as (operator, target)."""

    words: list[str] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)

    def empty(self) -> bool:
        """Return whether there is nothing in this command at all."""
        return not self.words and not self.redirects


def _check_characters(text: str) -> None:
    """Refuse any character other than printable ASCII, tab and newline.

    A control character (CR, NUL, escape) or a non-ASCII space can be read one way by
    the hook and another by the shell, so none is judged.
    """
    for char in text:
        if not (" " <= char <= "~" or char in "\t\n"):
            raise Refused(f"the command holds the character {char!r}, which is not judged")


def _quoted(text: str, start: int, quote: str) -> tuple[str, int]:
    """Read the quoted text from ``start`` (just past ``quote``) and return it and its end."""
    out: list[str] = []
    i = start
    while i < len(text):
        char = text[i]
        if char == quote:
            return "".join(out), i + 1
        if quote == '"':
            if char in "$`":
                raise Refused(f"an expansion ({char}) inside double quotes is not judged")
            if char == "\\" and i + 1 < len(text) and text[i + 1] in '$`"\\\n':
                if text[i + 1] != "\n":
                    out.append(text[i + 1])
                i += 2
                continue
        out.append(char)
        i += 1
    raise Refused(f"an unterminated {quote} quote")


def _redirect(text: str, i: int) -> tuple[str, int]:
    """Read a redirection operator starting at ``text[i]``; return it and where it ends.

    Here-documents, here-strings, process substitution and zsh's ``>!`` are refused.
    """
    for op in ("&>>", "&>", ">>", ">|", ">&", "<>", "<&", ">", "<"):
        if text.startswith(op, i):
            rest = text[i + len(op) : i + len(op) + 1]
            if op == "<" and rest == "<":
                raise Refused(
                    "a here-document or here-string is not judged; for a commit message, "
                    "commit it yourself, or use git commit -F <file> or -m '...' where git "
                    "may write (see sandbox.excludedCommands)"
                )
            if op == "<" and rest == "(":
                raise Refused("a process substitution <( is not judged")
            if op in (">", ">>") and rest in ("!", "("):
                raise Refused(f"the redirection {op}{rest}")
            return op, i + len(op)
    raise Refused(f"an unknown redirection at {text[i : i + 3]!r}")  # pragma: no cover


def parse(text: str) -> list[tuple[Simple, str]]:
    """Split shell ``text`` into simple commands, each with the separator after it.

    Only a small, plain subset of the shell is understood; anything else raises
    :class:`Refused`. Quotes are removed from the words, as the shell removes them.
    """
    _check_characters(text)
    commands: list[tuple[Simple, str]] = []
    current = Simple()
    word: list[str] = []
    in_word = False
    quoted = False  # the word holds a quote or backslash, so it is never a descriptor
    pending: str | None = None  # a redirection operator waiting for its target
    i = 0

    def end_word() -> None:
        """Finish the word being read: a redirection's target, or the next word."""
        nonlocal in_word, quoted, pending
        if not in_word:
            return
        value = "".join(word)
        word.clear()
        in_word = quoted = False
        if pending is not None:
            if not value:
                raise Refused("a redirection to an empty file name")
            current.redirects.append((pending, value))
            pending = None
        else:
            current.words.append(value)

    def end_command(separator: str) -> None:
        """Finish the simple command before ``separator``."""
        nonlocal current
        end_word()
        if pending is not None:
            raise Refused(f"a redirection with no target before {separator!r}")
        if current.empty() and separator not in ("\n", "end"):
            raise Refused(f"an empty command before {separator!r}")
        if not current.empty():
            commands.append((current, separator))
        current = Simple()

    while i < len(text):
        char = text[i]
        if char in " \t":
            end_word()
            i += 1
        elif char == "\\":
            if i + 1 >= len(text):
                raise Refused("a backslash at the end of the command")
            if text[i + 1] != "\n":  # a backslash and newline join two lines
                word.append(text[i + 1])
                in_word = quoted = True
            i += 2
        elif char in "'\"":
            value, i = _quoted(text, i + 1, char)
            word.append(value)
            in_word = quoted = True
        elif char in "\n;":
            end_command(char)
            i += 1
        elif char == "&" and text.startswith("&>", i):
            end_word()
            if pending is not None:
                raise Refused("a redirection with no target")
            pending, i = _redirect(text, i)
        elif char in "&|":
            two = text[i : i + 2]
            if two in ("&|", "&!"):
                raise Refused(f"the zsh operator {two}")
            op = two if two in ("&&", "||", "|&") else char
            end_command(op)
            i += len(op)
        elif char in "<>":
            fd = "".join(word) if in_word and not quoted and pending is None else ""
            if fd.isdigit():  # "2>": the digits name the descriptor, not a word
                word.clear()
                in_word = False
            else:
                end_word()
            if pending is not None:
                raise Refused("a redirection with no target")
            pending, i = _redirect(text, i)
        elif char in _REFUSED:
            raise Refused(f"{_REFUSED[char]} is not judged")
        elif not in_word and char in "#=":
            raise Refused(f"a word starting with {char!r} is not judged")
        else:
            word.append(char)
            in_word = True
            i += 1
    end_command("end")
    if not commands:
        raise Refused("an empty command")
    return commands
