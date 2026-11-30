"""Make model text and pull-request file names safe to post on GitHub."""

from __future__ import annotations

import re
from typing import NamedTuple

from devloop.review.model import MAX_COMMENT_CHARS
from devloop.review.prompt import prompt_path, truncate

_MENTION = re.compile(r"@(?=[A-Za-z0-9])")
_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)


def strip_html_comments(text: str) -> str:
    """``text`` without HTML comments, closed or not, or any stray ``<!--`` / ``-->``.

    Model text can then neither plant a finding marker (which would hide a later
    finding) nor hide text from the rendered comment. Removal repeats until
    nothing changes, so pieces left around a removed comment cannot join into
    a new ``<!--``.
    """
    while True:
        stripped = _HTML_COMMENT.sub("", text).replace("<!--", "").replace("-->", "")
        if stripped == text:
            return stripped
        text = stripped


#: The most characters of a finding's title. A longer heading was cut by the poster and
#: lost its closing ``**``, which let a line of the body be read as the heading.
TITLE_MAX = 200
#: The title of a finding whose title and body both have no words.
UNTITLED = "Untitled finding"


def one_line(text: str) -> str:
    """Return model text as one clean line: no zero-width space, HTML comment or line break.

    Zero-width spaces go first: ``<`` + a zero-width space + ``!--`` is not a comment until
    the space is out. Every run of whitespace becomes one space. Repeated until nothing
    changes, so cleaning a cleaned line changes nothing.
    """
    while True:
        cleaned = " ".join(strip_html_comments(text.replace("\u200b", "")).split())
        if cleaned == text:
            return cleaned
        text = cleaned


def has_words(text: str) -> bool:
    """Return whether ``text`` holds a letter or a digit: ``***`` and a lone dash do not."""
    return any(char.isalnum() for char in text)


def clean_title(text: str) -> str:
    """Return a finding's title as it is posted: one clean line, never empty, within the cap."""
    title = one_line(text)
    if not has_words(title):
        return UNTITLED
    return title if len(title) <= TITLE_MAX else f"{title[: TITLE_MAX - 1].rstrip()}…"


class Heading(NamedTuple):
    """What a finding comment's first line says: its severity, dimension and title."""

    severity: str
    dimension: str | None
    title: str


_OPENING = r"\*\*(P[123])(?: \((D[0-9])\))? — "
#: A heading as written: the title runs to the line's last ``**``, so one holding ``**`` is
#: read whole; then the dimension, when the reviewer has them. Older ones wrote ``(D1)``.
_HEADING = re.compile(_OPENING + r"(.*)\*\*(?: · _(.*)_)?[ \t]*")
#: A heading with no closing ``**``: cut at the comment limit, or a title with a line break.
_CUT_HEADING = re.compile(_OPENING + r"(.*)")
_DIMENSION = re.compile(r"(D[0-9]) ")


def read_heading(comment: str) -> Heading | None:
    """Return the heading on the first line of a finding comment, or None when it is not one.

    Only the first line is read, so no line of the body, which is model text, can pass for
    the heading. A first line that starts as a heading is one even when it is cut short:
    the title is then what is left of the line. The title is returned without the
    zero-width space a mention is posted with.
    """
    line = comment.partition("\n")[0].removesuffix("\r")
    found = _HEADING.fullmatch(line)
    if found is None:
        cut = _CUT_HEADING.fullmatch(line)
        if cut is None:
            return None
        return Heading(cut.group(1), cut.group(2), _title(cut.group(3).removesuffix("**")))
    tagged = _DIMENSION.match(found.group(4) or "")
    dimension = tagged.group(1) if tagged else found.group(2)
    return Heading(found.group(1), dimension, _title(found.group(3)))


def _title(text: str) -> str:
    """Return a heading's title as compared: no zero-width space, no space at either end."""
    return text.replace("\u200b", "").strip()


_BACKTICKS = re.compile(r"`+")


def code_place(path: str, line: int | None = None) -> str:
    """Return a file name (and line) from the pull request as a code span safe to post.

    The name is encoded as for a prompt (:func:`prompt_path`: cut, and
    JSON-encoded unless plain), then made safe (:func:`safe_markdown`: no HTML
    comment, no ``@mention``). The span is fenced with one more backtick than
    the longest run in it, so a backtick in the name cannot end the span and
    let the rest of the name act as markdown. Every path in a posted comment
    goes through here.
    """
    # prompt_path cuts the name first, so its encoding is bounded. It must never be cut
    # again here: a cut adds a line break, and a break ends the span. Making it safe can
    # only add one character per ``@``, so twice its length is never reached.
    encoded = prompt_path(path)
    text = safe_markdown(encoded, 2 * len(encoded) + 1)
    if line is not None:
        text += f":{line}"
    fence = "`" * (max((len(run) for run in _BACKTICKS.findall(text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def safe_markdown(text: str, limit: int = MAX_COMMENT_CHARS) -> str:
    """Return model text safe to post: no HTML comments, no ``@mention``, within ``limit``."""
    return truncate(_MENTION.sub("@​", strip_html_comments(text)), limit)
