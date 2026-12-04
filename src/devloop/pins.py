"""The one pin: every place a project names dev-loop agrees with the ref its workflows call.

A project names dev-loop three times: the ref of each shared workflow it calls
(``uses: Jon-275/dev-loop/.github/workflows/X.yml@<ref>``), the ``devloop`` input that
installs devloop in each of those jobs, and ``framework.version`` in ``devloop.toml``.
The ref is the source of truth: it is the code GitHub runs, and the only one of the three
that can name a commit. The others are derived from it and checked here exactly:

- every ref of dev-loop the workflows name is one and the same commit or release tag;
- each calling job's ``devloop`` input is ``git+https://github.com/Jon-275/dev-loop@<ref>``
  at that same ref, or, in a job that calls ``review.yml`` or ``settings-check.yml`` and
  only there, a release's wheel pin (decision 0013);
- when the ref is a tag ``vA.B.C``, ``framework.version`` is ``A.B`` and a wheel pin is
  ``A.B.C``; a wheel pin's first two numbers are ``framework.version`` whatever the ref.

Offline, which release a commit is cannot be told. The drift caller closes that: it
installs devloop from the input, which is held to the ref here, and runs doctor, which
compares the installed version with ``framework.version``.

No YAML parser is used (devloop has no dependencies). What this module cannot read is a
problem that names the file, never skipped: a workflow that is a link or not UTF-8, a
calling job it cannot find, or an input written in a form it does not read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path

#: Where the shared workflows come from. GitHub reads an owner's and a name's any case.
SOURCE = "Jon-275/dev-loop"
WORKFLOWS = ".github/workflows"
COMMIT = r"[0-9a-f]{40}"
_NUMBER = r"(?:0|[1-9][0-9]*)"
TAG = rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
_OWN = rf"(?i:{re.escape(SOURCE)})"
#: Ref text runs to a space, a quote, a comma, a bracket or a brace: any ref, a branch too.
_ANY_REF = r"[^\s\"',{}\[\]]*"
_CALL = re.compile(rf"{_OWN}/\.github/workflows/([A-Za-z0-9._-]+)@({_ANY_REF})")
_GIT = re.compile(rf"git\+https://github\.com/{_OWN}(?:\.git)?@({_ANY_REF})")
#: A git install over ssh, and a source archive: their refs count as the others do.
_SSH = re.compile(rf"git\+ssh://git@github\.com/{_OWN}(?:\.git)?@({_ANY_REF})")
_ARCHIVE = re.compile(
    rf"github\.com/{_OWN}/archive/((?:refs/(?:heads|tags)/)?({_ANY_REF}?))\.(?:tar\.gz|zip)\b"
)
_INSTALL = re.compile(
    rf"(?:dev-loop(?:\[[a-z0-9,-]+\])? ?@ ?)?git\+https://github\.com/{_OWN}(?:\.git)?@({_ANY_REF})"
)
_WHEEL = re.compile(rf"dev-loop==({_NUMBER}\.{_NUMBER}\.{_NUMBER}) --hash=sha256:[0-9a-f]{{64}}")
#: The shared workflows that take the wheel pin (decision 0013); the others fail on it.
TAKES_WHEEL = frozenset({"review.yml", "settings-check.yml"})
#: The shared workflows with no ``devloop`` input: they install nothing.
NO_INPUT = frozenset({"unapprove.yml"})
_COMMENT = re.compile(r"(?:^|[ \t])#")
_JOB = re.compile(r"( +)([A-Za-z0-9_-]+):\s*$")
_INPUT = re.compile(r"(?<![\w-])devloop:[ \t]*(.*)")


@dataclass(frozen=True)
class Job:
    """One job of a workflow that calls a shared workflow of dev-loop."""

    name: str
    workflow: str
    ref: str
    #: The ``devloop`` input as written, or ``None`` when the job gives none.
    install: str | None


def _uncommented(line: str) -> str:
    """Return ``line`` without its YAML comment: a ``#`` at its start or after a space.

    A ``#`` with a quote before it may be inside a string, so that line is kept whole:
    keeping a comment can only show more refs, never hide one.
    """
    comment = _COMMENT.search(line)
    if comment is None or re.search(r"[\"']", line[: comment.start()]):
        return line.rstrip()
    return line[: comment.start()].rstrip()


def uncommented(text: str) -> str:
    """Return ``text`` with every YAML comment removed, line by line."""
    return "\n".join(_uncommented(line) for line in text.splitlines())


#: The escapes of a double-quoted YAML string that could spell a ref's text, and a line
#: ended by a backslash, which joins the next one without its indent (as ``init`` reads).
_ESCAPES = re.compile(
    r'\\(?:x([0-9A-Fa-f]{2})|u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|([/"\\])|\n[ \t]*)'
)


def _unescaped(escape: re.Match[str]) -> str:
    """Return the text an escape in :data:`_ESCAPES` stands for."""
    code = escape[1] or escape[2] or escape[3]
    if code:
        return chr(int(code, 16)) if int(code, 16) <= 0x10FFFF else ""
    return escape[4] or ""


def _decoded(text: str) -> str:
    """Return ``text`` with YAML's double-quoted escapes decoded, as GitHub reads it."""
    return _ESCAPES.sub(_unescaped, text)


def refs(text: str) -> set[str]:
    """Return every ref of dev-loop a workflow's text names, outside comments.

    Escapes of a double-quoted value are decoded first. A shared workflow's ref, a git
    install's (over https or ssh) and a source archive's count, a branch or an empty ref
    too. A release's wheel download URL is not read: the ``devloop`` input's wheel pin is
    compared instead.
    """
    plain = _decoded(uncommented(text))
    found = {m[2] for m in _CALL.finditer(plain)}
    for pattern in (_GIT, _SSH):
        found |= {m[1] for m in pattern.finditer(plain)}
    found |= {m[2] for m in _ARCHIVE.finditer(plain)}
    return found


def is_pin(ref: str) -> bool:
    """Return whether ``ref`` is a commit or a release tag, the only refs a caller may pin."""
    return re.fullmatch(rf"{COMMIT}|{TAG}", ref) is not None


#: A quoted scalar at the start of a value: double (with backslash escapes) or single
#: (where ``''`` is a quote), and what follows its closing quote.
_QUOTED = re.compile(r"""(?:"((?:[^"\\]|\\.)*)"|'((?:[^']|'')*)')(.*)""")
#: What may follow a quoted value's closing quote: the end, or a comment after a space.
_AFTER = re.compile(r"[ \t]*|[ \t]+#.*")


def _value(raw: str) -> str | None:
    """Return a ``devloop`` input's value as YAML reads it, or ``None``.

    The closing quote is found on the text as written, so an escaped quote (a
    backslash-escaped one, ``x22``, or ``''`` in single quotes) never ends the value;
    then only the value's own escapes are decoded. A comment may follow the closing
    quote; a plain value is the whole value. ``None`` is a value this module does not
    read: a block scalar, an anchor or alias, an expression, an unclosed quote, or other
    text after the closing quote.
    """
    raw = raw.strip()
    if raw[:1] in ('"', "'"):
        quoted = _QUOTED.match(raw)
        if quoted is None or not _AFTER.fullmatch(quoted[3]):
            return None
        double, single = quoted[1], quoted[2]
        value = _decoded(double) if double is not None else single.replace("''", "'")
    else:
        value = raw  # a plain scalar: no escapes
    if not value or value[0] in "|>&*!" or "${{" in value:
        return None
    return value


#: A job's ``with:`` line, and a ``key: value`` line or flow pair inside it.
_WITH = re.compile(r"( *)with:[ \t]*(.*)")
_KEY = re.compile(r"[ \t]*([A-Za-z0-9_-]+):(?:[ \t]+(.*)|[ \t]*)")
_PAIR = re.compile(
    r"""[ \t\n]*([A-Za-z0-9_-]+):[ \t]*("(?:[^"\\\n]|\\.)*"|'(?:[^'\n]|'')*'|[^,}\n]*)"""
)
#: Why a job's ``devloop`` input is not read: never a guess, never a silent pass.
UNREAD = "its `devloop` input could not be read; write it as `devloop: <value>`"


def _flow_pairs(text: str) -> list[tuple[str, str]] | None:
    """Return the ``key: value`` pairs of a flow mapping ``{...}``, or ``None``.

    A quote is structural only where a value begins, and a trailing comma before the
    closing brace is allowed; any other form (a comment, a nested collection, text after
    the ``}``) is ``None``.
    """
    if not text.startswith("{"):
        return None
    pairs: list[tuple[str, str]] = []
    at = 1
    while True:
        if closing := re.compile(r"[ \t\n]*}").match(text, at):  # after a trailing comma
            return pairs if pairs and not text[closing.end() :].strip() else None
        pair = _PAIR.match(text, at)
        if pair is None:
            return None
        pairs.append((pair[1], pair[2].strip()))
        end = re.compile(r"[ \t\n]*([,}])").match(text, pair.end())
        if end is None:
            return None
        at = end.end()
        if end[1] == "}":
            return pairs if not text[at:].strip() else None


def _input_of(body: list[str]) -> tuple[bool, str | None]:
    """Return a job's ``devloop`` input as written in its ``with:``: (given, value).

    Read only in two forms: a block mapping of ``key: value`` lines, or a flow mapping
    whose ``{`` is the first character of ``with:``'s value, through lines of nothing
    but ``key: value`` pairs to its ``}``. A value that is ``None`` while given is one not
    read: any other form of ``with:``, a value that is itself a collection or a block
    scalar, a mix of forms, or ``devloop:`` outside the one ``with:``.
    """
    heads = [(n, m) for n, line in enumerate(body) if (m := _WITH.fullmatch(line))]
    if len(heads) != 1:
        return bool(heads) or any(_INPUT.search(line) for line in body), None
    number, head = heads[0]
    indent, rest = len(head[1]), head[2].strip()
    if rest.startswith("{"):
        text, after = rest, number + 1
        while _flow_pairs(text) is None and after < len(body):
            text, after = text + "\n" + body[after], after + 1
        pairs = _flow_pairs(text)
        tail = [line for line in body[after:] if line.strip()]
        if pairs is None or (tail and len(tail[0]) - len(tail[0].lstrip(" ")) > indent):
            return True, None
        values = [_value(raw) for key, raw in pairs if key == "devloop"]
    elif not rest:
        values = []
        for line in body[number + 1 :]:
            if not line.strip():
                continue
            if len(line) - len(line.lstrip(" ")) <= indent:
                break
            pair = _KEY.fullmatch(line)
            raw = (pair[2] or "").strip() if pair else ""
            if pair is None or not raw or raw[0] in "{[|>&*!":
                return True, None
            if pair[1] == "devloop":
                values.append(_value(raw))
    else:
        return True, None
    if len(values) > 1:
        return True, None
    return bool(values), values[0] if values else None


def jobs(text: str) -> list[Job] | str:
    """Return the jobs of a workflow that call dev-loop's shared workflows, or why not.

    A job is a key one level under the top-level ``jobs:``. Every call of a shared
    workflow must sit in such a job, once, and every ``devloop`` input of the job must be
    one value this module reads; otherwise the reason is returned.
    """
    plain = uncommented(text)
    calls = len(_CALL.findall(_decoded(plain)))
    # The jobs are read on the text as written: a value's quotes are found before its
    # escapes are decoded. A call that only an escape joining two lines spells is then
    # counted above and found in no job, which is a reason, never a skip.
    lines = plain.splitlines()
    if not calls:
        return []
    try:
        start = lines.index("jobs:") + 1
    except ValueError:
        return "it has no top-level `jobs:` line this check reads"
    found: list[Job] = []
    blocks: list[tuple[str, list[str]]] = []
    indent = None
    for line in lines[start:]:
        if not line.strip():
            continue
        if not line.startswith(" "):
            break
        head = _JOB.fullmatch(line)
        width = len(line) - len(line.lstrip(" "))
        if indent is None:
            indent = width
        if head and width == indent:
            blocks.append((head[2], []))
        elif blocks and width > indent:
            blocks[-1][1].append(line)
        else:
            return "its jobs are not written one key per line under `jobs:`"
    for name, body in blocks:
        called = _CALL.findall("\n".join(_decoded(line) for line in body))
        if not called:
            continue
        if len(called) > 1:
            return f"job {name!r} calls {len(called)} shared workflows"
        given, install = _input_of(body)
        if given and install is None:
            return f"job {name!r}: {UNREAD}"
        found.append(Job(name, called[0][0], called[0][1], install))
    if len(found) != calls:
        return "a call of a shared workflow is not inside a job this check reads"
    return found


#: The most characters of a ``devloop`` input a problem shows: well past any expected
#: value, so what follows one is seen; a longer input says how much was left out.
_SHOWN = 300


def _shown(value: str) -> str:
    """Return ``value`` quoted for a problem, cut only past :data:`_SHOWN` and said so."""
    if len(value) <= _SHOWN:
        return repr(value)
    return f"{value[:_SHOWN]!r} (the first {_SHOWN} of {len(value)} characters)"


def _job_problems(rel: str, job: Job, version: str) -> list[str]:
    """Return what is wrong with one calling job's install, against its own ref."""
    where = f"{rel!r} job {job.name!r}"
    if job.install is None:
        if job.workflow in NO_INPUT:
            return []
        return [f"{where}: calls {job.workflow} with no `devloop` input"]
    git = _INSTALL.fullmatch(job.install)
    if git is not None:
        if git[1] == job.ref:
            return []
        return [f"{where}: installs devloop at {git[1]!r} but calls {job.ref!r}; use one ref"]
    wheel = _WHEEL.fullmatch(job.install)
    if wheel is None:
        return [
            f"{where}: the `devloop` input {_shown(job.install)} is not "
            f'"git+https://github.com/{SOURCE}@{job.ref}" or a release\'s wheel pin'
        ]
    if job.workflow not in TAKES_WHEEL:
        return [f"{where}: {job.workflow} does not take the wheel pin (decision 0013)"]
    found = wheel[1]
    if re.fullmatch(TAG, job.ref) and found != job.ref[1:]:
        return [f"{where}: the wheel pin is {found} but the job calls {job.ref}"]
    if ".".join(found.split(".")[:2]) != version:
        return [f"{where}: the wheel pin is {found} but framework.version is {version}"]
    return []


def file_problems(rel: str, text: str, version: str) -> list[str]:
    """Return what is wrong with the calls and installs of one workflow, read alone."""
    calling = jobs(text)
    if isinstance(calling, str):
        return [f"{rel!r} calls dev-loop's shared workflows but {calling}"]
    return [problem for job in calling for problem in _job_problems(rel, job, version)]


def has_wheel_pin(text: str) -> bool:
    """Return whether a workflow installs devloop by a release's wheel pin, outside comments."""
    return _WHEEL.search(uncommented(text)) is not None


def _moved(found: re.Match[str], group: int, ref: str) -> str:
    """Return a match of a dev-loop ref with the ref in ``group`` replaced by ``ref``."""
    start, end = found.start(group) - found.start(), found.end(group) - found.start()
    return found[0][:start] + ref + found[0][end:]


#: A release's label after a ref on the same line, such as ``# v0.13.0``.
_LABEL = re.compile(r"[ \t]+#[ \t]*v[0-9]+\.[0-9]+\.[0-9]+[ \t]*$")


def repinned(text: str, ref: str) -> str:
    """Return ``text`` with every ref of dev-loop it names, comments too, moved to ``ref``.

    On a line whose ref moved, a release label after it (``# v0.13.0``) names ``ref``
    when it is a tag, and is dropped when it is a commit, whose release is not known here.
    """
    # An archive's path takes the ref's own form: refs/tags/ for a tag, none for a commit.
    archive = f"refs/tags/{ref}" if re.fullmatch(TAG, ref) else ref
    moved_lines = []
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        moved = body
        for pattern, group in ((_CALL, 2), (_GIT, 1), (_SSH, 1)):
            moved = pattern.sub(partial(_moved, group=group, ref=ref), moved)
        moved = _ARCHIVE.sub(partial(_moved, group=1, ref=archive), moved)
        if moved != body:
            moved = _LABEL.sub(f"  # {ref}" if re.fullmatch(TAG, ref) else "", moved)
        moved_lines.append(moved + line[len(body) :])
    return "".join(moved_lines)


def read_workflows(root: Path) -> tuple[dict[str, str], list[str]]:
    """Return the text of each workflow, by project path, and each one that is not read.

    A link (the folder or a file) and text that is not UTF-8 are never read: each is
    named, never skipped.
    """
    folder = root / WORKFLOWS
    if folder.is_symlink():
        return {}, [f"{WORKFLOWS} is a link, not read for devloop pins"]
    texts: dict[str, str] = {}
    unread: list[str] = []
    for path in sorted(folder.glob("*.y*ml")) if folder.is_dir() else []:
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file():
            unread.append(f"{rel!r} is a link or not a file, not read for devloop pins")
            continue
        try:
            texts[rel] = path.read_bytes().decode("utf-8")  # line endings kept
        except UnicodeDecodeError:
            unread.append(f"{rel!r} is not UTF-8 text, not read for devloop pins")
    return texts, unread


def problems(root: Path, version: str) -> list[str]:
    """Return every disagreement between the project's dev-loop pins; empty when they agree.

    ``version`` is ``framework.version``. A project that calls no shared workflow of
    dev-loop has nothing to compare.
    """
    texts, unread = read_workflows(root)
    return unread + text_problems(texts, version)


def text_problems(texts: dict[str, str], version: str) -> list[str]:
    """Return :func:`problems` for workflows given as text, by project path."""
    found: list[str] = []
    named: dict[str, set[str]] = {}
    for rel, text in sorted(texts.items()):
        if here := refs(text):
            named[rel] = here
        found += file_problems(rel, text, version)
    every = set().union(*named.values()) if named else set()
    for ref in sorted(every):
        if not is_pin(ref):
            files = ", ".join(repr(rel) for rel, r in sorted(named.items()) if ref in r)
            found.append(f"{files} pin dev-loop to {ref!r}: pin a commit or a release tag")
    if len(every) > 1:
        each = "; ".join(f"{rel!r}: {', '.join(sorted(r))}" for rel, r in sorted(named.items()))
        both = any(re.fullmatch(COMMIT, r) for r in every) and any(
            re.fullmatch(TAG, r) for r in every
        )
        advice = "; pin the commit everywhere" if both else ""
        found.append(f"the workflows name {len(every)} refs of dev-loop, not one: {each}{advice}")
    for ref in sorted(every):
        if re.fullmatch(TAG, ref) and ".".join(ref[1:].split(".")[:2]) != version:
            found.append(
                f"the workflows call dev-loop {ref} but framework.version is {version}; "
                "they name one release"
            )
    return found
