"""``devloop init``: give a project a ``devloop.toml`` and render everything from it.

With ``--callers`` it also writes the workflow files that call devloop's shared
workflows, from the templates in ``templates/callers``, all pinned to one ref.

A caller file is devloop's while its first line is a seal that verifies: the caller's
name, the values it was rendered with and a hash of the rest of the file. That line is
the record of what init wrote, kept in the file itself, so no record can fall behind a
file. Init replaces only a file that is absent or whose seal verifies. Any other file at
a caller's path (changed since, not devloop's, a link) refuses the whole run before
anything is written, and so does another workflow that already calls the same shared
workflow of devloop's. Every file in the way is named.

Each file takes its place in one step (sync's temporary file and rename, under sync's
lock), so a run that is stopped is finished by running the same command again.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from importlib import metadata, resources
from pathlib import Path

from devloop import __version__
from devloop.config import CONFIG_FILE, DEFAULT_SKILLS, Agents, load_config
from devloop.sync import (
    TEMPORARY_DIR,
    Change,
    SyncError,
    _locked,
    _own_folder,
    _same,
    _write,
    apply,
)

#: Where the shared workflows and devloop itself come from. Never an input.
SOURCE = "Jon-275/dev-loop"
WORKFLOWS = ".github/workflows"
#: The only install whose recorded commit is taken as the ref: one from devloop's own home.
_HOMES = (f"https://github.com/{SOURCE}", f"https://github.com/{SOURCE}.git")
#: A ref a caller may be pinned to: a commit, or a release tag. ASCII only, matched whole.
_COMMIT = r"[0-9a-f]{40}"
_NUMBER = r"(?:0|[1-9][0-9]*)"
_TAG = rf"v{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
_REF = rf"(?:{_COMMIT}|{_TAG})"
_BRANCH = r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}"
#: At most 90 and 100 characters: a provider's default secret, ``<PROVIDER>_API_KEY``, fits.
_PROVIDER = r"[a-z][a-z0-9-]{0,89}"
_SECRET = r"[A-Z][A-Z0-9_]{0,99}"
_REVIEWER = rf"{_PROVIDER}:{_SECRET}"
#: Names a reviewer's job cannot have: the caller's other jobs, and YAML's other values.
_NOT_A_JOB = frozenset("unapprove labels merge-gate true false null yes no on off y n".split())
#: The part of the reviews template that is written once for each reviewer.
_EACH = re.compile(r"  # __EACH_REVIEWER__\n(.*?)  # __END_REVIEWER__\n", re.S)
_SEAL = re.compile(
    rf"# devloop:caller (?P<name>[a-z-]+) ref=(?P<ref>{_REF})(?: branch=(?P<branch>{_BRANCH}))?"
    rf"(?: reviewers=(?P<reviewers>{_REVIEWER}(?:,{_REVIEWER})*))?"
    r"(?P<hash> sha256:[0-9a-f]{64})"
)
_PINS = re.compile(rf"{re.escape(SOURCE)}(?:/{WORKFLOWS}/[a-z-]+\.yml)?@({_REF})(?![0-9A-Za-z.])")

#: Each caller init can write, and the shared workflows it calls. A caller whose
#: template names the default branch needs ``--default-branch``.
CALLERS: dict[str, tuple[str, ...]] = {
    "validation": ("pr-validation.yml",),
    "size": ("pr-size.yml",),
    "drift": ("drift-check.yml",),
    "council": ("council.yml",),
    "base": ("base.yml",),
    "metrics": ("metrics.yml",),
    "settings": ("settings-check.yml",),
    "reviews": ("unapprove.yml", "review.yml", "labels.yml", "gate.yml"),
    "review-replies": ("labels.yml", "gate.yml"),
}
#: Other shared workflows that run a caller's checks under the same names: a caller of
#: one is a duplicate too. ``pr-hygiene.yml`` is validation's and size's checks in one.
_SAME_CHECKS: dict[str, tuple[str, ...]] = {
    "validation": ("pr-hygiene.yml",),
    "size": ("pr-hygiene.yml",),
}
#: Shared workflows that several workflows of one project call by design: each workflow
#: that posts something they read runs them last. Another caller of one is no duplicate.
_CALLED_BY_MANY = frozenset({"labels.yml", "gate.yml"})


class InitError(SyncError):
    """Raised when init is asked for callers it cannot write; nothing was written."""


@dataclass(frozen=True)
class Request:
    """The callers to write and the values to render them with."""

    callers: tuple[str, ...]
    ref: str | None = None
    branch: str | None = None
    reviewers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Outcome:
    """What an init changed, and what its user should know that is not a change."""

    changes: list[Change]
    notes: list[str] = field(default_factory=list)


def _quoted(values: tuple[str, ...]) -> str:
    """Render ``values`` as a TOML array of strings."""
    return "[" + ", ".join(f'"{v}"' for v in values) + "]"


def starter_config() -> str:
    """Return the ``devloop.toml`` a new project starts with."""
    version = ".".join(__version__.split(".")[:2])
    agents = Agents()
    return f"""# devloop configuration: the only place this project differs from the framework.

[framework]
version = "{version}"

[pr]
max_lines = 800
exclude = ["uv.lock"]
large_label = "large-pr-approved"

[tiers]                # riskiest matching file sets a PR's tier; everything else is tier 2
3 = ["docs/**", "*.md"]

[agents]
tools = {_quoted(agents.tools)}
skills_targets = {_quoted(agents.skills_targets)}

[skills]
include = {_quoted(DEFAULT_SKILLS)}
project = "devloop/skills"
"""


def init(root: Path) -> list[Change]:
    """Write ``devloop.toml`` if absent, then render AGENTS.md, skills and adapters.

    The file takes its place in one step, so a stopped init never leaves half of one,
    which every later run would refuse to load.
    """
    path = root / CONFIG_FILE
    created: list[Change] = []
    if not path.exists():
        _own_folder(root, TEMPORARY_DIR)
        with _locked(root):  # two inits that found it absent would share a temporary file
            if not path.exists():
                _write(root, CONFIG_FILE, starter_config().encode())
                created.append(Change(CONFIG_FILE, "create"))
    return created + apply(root, load_config(path))


def caller_path(name: str) -> str:
    """Return the project path of the workflow file for caller ``name``."""
    return f"{WORKFLOWS}/devloop-{name}.yml"


def installed_commit() -> str | None:
    """Return the commit the installed devloop was built from, when its install says.

    An install from git records it (``direct_url.json``); a local or editable install
    and one from a wheel do not, and then there is no ref to take for granted. Nor is
    there for an install from anywhere but devloop's own repository (a fork, a local
    clone): GitHub finds a fork's commit through its parent, so a caller pinned to it
    would run code nobody here reviewed. An install of a branch or a pull request's
    head from devloop's own repository does count: the callers pin that commit as is.
    """
    try:
        record = json.loads(metadata.distribution("dev-loop").read_text("direct_url.json") or "{}")
        url, commit = record.get("url"), record.get("vcs_info", {}).get("commit_id")
    except (metadata.PackageNotFoundError, json.JSONDecodeError, AttributeError):
        return None
    if url not in _HOMES or not isinstance(commit, str):
        return None
    return commit if re.fullmatch(_COMMIT, commit) else None


def reviewers(spec: str) -> tuple[tuple[str, str], ...]:
    """Return the reviewers ``--reviewers`` names, each with the name of its key's secret.

    ``gemini,reflection=REFLECTION_KEY``: a provider, and optionally the secret that
    holds its key (``<PROVIDER>_API_KEY`` when left out). The workflow's own token is
    never a reviewer's key: it would be sent to the model's vendor.

    Raises:
        InitError: a name that cannot be a job, a repeated provider, or a secret name
            that is not one or is GitHub's own.

    """
    found: dict[str, str] = {}
    for item in spec.split(","):
        provider, _, secret = item.partition("=")
        secret = secret or provider.upper().replace("-", "_") + "_API_KEY"
        if provider in found or not _reviewer(provider, secret):
            raise InitError(
                f"--reviewers: {item!r} is not a reviewer (a name in lower case of up to 90 "
                "characters, once, that is no job of the caller) with a secret's name of up to "
                "100 that is not GitHub's own"
            )
        found[provider] = secret
    return tuple(found.items())


def _reviewer(provider: str, secret: str) -> bool:
    """Return whether these can be a reviewer's job name and the name of its key's secret."""
    return (
        re.fullmatch(_REVIEWER, f"{provider}:{secret}") is not None
        and provider not in _NOT_A_JOB
        and not secret.startswith("GITHUB_")
    )


def _fill(text: str, values: dict[str, str]) -> str:
    """Return ``text`` with each ``__NAME__`` marker that ``values`` names filled, in one pass."""
    return re.sub(r"__([A-Z]+)__", lambda found: values.get(found[1], found[0]), text)


def render(
    name: str, ref: str, branch: str | None = None, keys: tuple[tuple[str, str], ...] = ()
) -> bytes:
    """Return caller ``name``'s workflow file, sealed, for ``ref`` and the values it needs.

    ``keys`` are the reviewers of the ``reviews`` caller, as :func:`reviewers` returns
    them. That caller holds their API keys, so it is pinned to a commit, never a tag.

    Raises:
        InitError: an unknown caller, a value that is not a ref or a branch name, or a
            caller that needs the default branch or reviewers and was given none.

    """
    if name not in CALLERS:
        raise InitError(f"unknown caller {name!r}; the callers are {', '.join(CALLERS)}")
    if not re.fullmatch(_REF, ref):
        raise InitError("--ref must be a 40-character commit or a release tag like v1.2.3")
    raw = resources.files("devloop").joinpath("templates", "callers", f"{name}.yml")
    body = raw.read_text("utf-8")
    seal = f"# devloop:caller {name} ref={ref}"
    values = {"REF": ref}
    if "__BRANCH__" in body:
        if branch is None or not re.fullmatch(_BRANCH, branch):
            raise InitError(
                f"caller {name!r} runs on pushes to the default branch: pass its name with "
                "--default-branch (up to 100 letters, digits, '.', '_', '/' and '-')"
            )
        seal += f" branch={branch}"
        values["BRANCH"] = branch
    each = _EACH.search(body)
    if each is not None:
        if not keys or not re.fullmatch(_COMMIT, ref):
            raise InitError(
                f"caller {name!r} holds the reviewers' API keys: name them with --reviewers "
                "(gemini, or gemini=SECRET_NAME) and pin it to a commit with --ref, not a tag"
            )
        if len(dict(keys)) != len(keys) or not all(_reviewer(p, s) for p, s in keys):
            raise InitError("the reviewers are not ones --reviewers would accept")
        seal += " reviewers=" + ",".join(f"{p}:{s}" for p, s in keys)
        values["REVIEWERS"] = ", ".join(p for p, _ in keys)
    known = set(values) | (
        {"PROVIDER", "SECRET", "EACH_REVIEWER", "END_REVIEWER"} if each else set()
    )
    if set(re.findall(r"__([A-Z_]+?)__", body)) - known:
        raise InitError(f"the template of caller {name!r} has a value nothing filled in")
    if each is not None:  # each value is put in once, never read again: a name may hold __X__
        jobs = "".join(_fill(each[1], {**values, "PROVIDER": p, "SECRET": s}) for p, s in keys)
        body = _fill(body[: each.start()], values) + jobs + _fill(body[each.end() :], values)
    else:
        body = _fill(body, values)
    return f"{seal}{_digest(seal, body)}\n{body}".encode()


def _digest(seal: str, body: str) -> str:
    """Return the hash field of a seal: of the seal's other fields and the file's body."""
    return " sha256:" + hashlib.sha256(f"{seal}\n{body}".encode()).hexdigest()


def _folders(root: Path) -> str | None:
    """Return why the workflows' folders are not the project's own, or ``None`` when they are."""
    for folder in (".github", WORKFLOWS):
        place = root / folder
        if place.is_symlink() or (place.exists() and not place.is_dir()):
            return f"{folder} is a link or not a folder"
    return None


def _refusal(root: Path, rel: str, wanted: bytes) -> str | None:
    """Return why init may not write ``rel``, or ``None`` when the file is init's to write.

    Read straight from disk each time: it is asked again under the lock, before a write.
    """
    if folders := _folders(root):
        return folders
    path = root / rel
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return "a link or not a regular file"
    if not path.exists() or _same(path.read_bytes(), wanted):
        return None
    try:
        first, _, body = path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8").partition("\n")
    except UnicodeDecodeError:
        return "not written by devloop"
    seal = _SEAL.fullmatch(first)
    if seal is None:
        return "not written by devloop"
    if _digest(first[: seal.start("hash")], body) != seal["hash"]:
        return "changed since devloop wrote it"
    return None


def _same_call(root: Path, rel: str, wanted: dict[str, bytes]) -> str | None:
    """Return the call of devloop's shared workflows ``rel`` makes that a chosen caller would.

    Only devloop's own workflow counts, not one of the same name elsewhere (a project's
    own ``./.github/workflows/base.yml``); GitHub reads an owner's and a repository's name
    whatever their case. Without a YAML reader, any mention outside a comment counts, so a
    call through a quoted key, an anchor or alias, a block scalar or an escape is found,
    and a mention that is no call (a ``run:`` line) refuses too: fail closed. Not found: a
    call after a quoted string that runs over several lines, one of which starts with
    ``#`` (comments are judged one line at a time, so that line is cut there).
    """
    try:
        lines = (root / rel).read_text("utf-8").splitlines()
    except UnicodeDecodeError:
        return "not UTF-8 text, so init cannot tell which workflows it calls"
    text = _ESCAPES.sub(_unescaped, "\n".join(_uncommented(line) for line in lines))
    for name, shared in CALLERS.items():
        if caller_path(name) in wanted and rel != caller_path(name):
            for workflow in sorted(set(shared + _SAME_CHECKS.get(name, ())) - _CALLED_BY_MANY):
                own = rf"(?i:{re.escape(SOURCE)})/{re.escape(WORKFLOWS)}/{re.escape(workflow)}@"
                if re.search(rf"(?<![A-Za-z0-9_.-]){own}", text):
                    return (
                        f"already calls {workflow}, or names it where init cannot tell it from "
                        f"a call; that call runs checks {caller_path(name)} would"
                    )
    return None


#: The escapes of a double-quoted YAML string that could spell a call's text, and a
#: line ended by a backslash, which joins the next one without its indent.
_ESCAPES = re.compile(r"\\(?:x([0-9A-Fa-f]{2})|u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|(/)|\n[ \t]*)")


def _unescaped(escape: re.Match[str]) -> str:
    """Return the text an escape in :data:`_ESCAPES` stands for."""
    code = escape[1] or escape[2] or escape[3]
    if code:
        return chr(int(code, 16)) if int(code, 16) <= 0x10FFFF else ""
    return escape[4] or ""


def _uncommented(line: str) -> str:
    """Return ``line`` without its YAML comment: a ``#`` at its start or after a space.

    A ``#`` with a quote before it may be inside a string, so that line is kept whole:
    keeping a comment can only refuse more, never miss a call.
    """
    comment = re.search(r"(?:^|[ \t])#", line)
    if comment is None or re.search(r"[\"']", line[: comment.start()]):
        return line
    return line[: comment.start()]


def _plan(root: Path, wanted: dict[str, bytes]) -> list[Change]:
    """Return the caller files to create or update, or refuse them all.

    Raises:
        InitError: one or more files are not init's to write, or another workflow
            already calls a shared workflow a chosen caller calls. Every one is named.

    """
    refused = {rel: why for rel, data in wanted.items() if (why := _refusal(root, rel, data))}
    # Every workflow is judged whatever was found before it, so each file in the way is
    # named. A link may lead out of the project, so none is read: a folder that is a link
    # is not even listed, and a workflow that is a link is named and left unread.
    for path in [] if _folders(root) else sorted((root / WORKFLOWS).glob("*.y*ml")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            refused.setdefault(rel, "a link, which init does not read")
        elif path.is_file() and (why := _same_call(root, rel, wanted)):
            refused.setdefault(rel, why)
    if refused:
        named = ", ".join(f"{rel} ({why})" for rel, why in sorted(refused.items()))
        raise InitError(
            f"{len(refused)} workflow file(s) stand in the way: {named}. Nothing was written. "
            "Move or delete each (or the job that makes the call) and run the same command again"
        )
    return [
        Change(rel, "update" if (root / rel).exists() else "create")
        for rel, data in sorted(wanted.items())
        if not (root / rel).exists() or not _same((root / rel).read_bytes(), data)
    ]


def _resolve(request: Request) -> tuple[str, list[str]]:
    """Return the one ref every caller of this run is pinned to, and notes about it.

    Raises:
        InitError: no ref was given and the install records none, or the ref is a tag
            of another minor version than the installed devloop's templates.

    """
    installed = installed_commit()
    ref = request.ref or installed
    if ref is None:
        raise InitError(
            "this devloop was not installed from a git commit, so there is no ref to pin "
            "the callers to: pass --ref <commit>, the commit of the devloop release to call"
        )
    notes = []
    if re.fullmatch(_TAG, ref):
        if ref[1:].split(".")[:2] != __version__.split(".")[:2]:
            raise InitError(
                f"--ref {ref} is not a release of the installed devloop {__version__}, whose "
                "templates these are; install that release, or pass a ref of this one"
            )
        notes.append(f"{ref} is a tag, which can be moved: pin a commit with --ref <commit>")
    if ref != installed:
        notes.append(
            f"not checked: {ref} must be a commit or tag of devloop {__version__} in {SOURCE}, "
            "whose templates these are"
        )
    return ref, notes


def _other_pins(root: Path, written: set[str], ref: str) -> list[str]:
    """Return a note for each caller file not written by this run that names another ref."""
    notes = []
    for name in CALLERS:
        path = root / caller_path(name)
        if caller_path(name) in written or path.is_symlink() or not path.is_file():
            continue
        pins = set(_PINS.findall(path.read_bytes().decode("utf-8", "replace"))) - {ref}
        if pins:
            notes.append(
                f"{caller_path(name)} is pinned to {', '.join(sorted(pins))}, not {ref}, and "
                "was not written (not in --callers)"
            )
    return notes


def init_callers(root: Path, request: Request) -> Outcome:
    """Do :func:`init`, then write the requested caller workflows, all at one ref.

    Everything that can refuse the run is checked before anything is written, and the
    caller files are checked again under sync's lock, just before they are written.

    Raises:
        InitError: see :func:`render`, :func:`_resolve` and :func:`_plan`; also a
            repeated caller, or a ``root`` that is not the top of a git repository.

    """
    names = request.callers
    if not names or len(set(names)) != len(names):
        raise InitError(f"--callers needs each caller once; the callers are {', '.join(CALLERS)}")
    ref, notes = _resolve(request)
    wanted = {
        caller_path(name): render(name, ref, request.branch, request.reviewers) for name in names
    }
    if request.reviewers and "reviews" not in names:
        raise InitError("--reviewers is used only by the reviews caller; leave it out")
    if request.branch is not None and not any(
        b" branch=" in w.split(b"\n")[0] for w in wanted.values()
    ):
        raise InitError("--default-branch is used by none of these callers; leave it out")
    if not (root / ".git").exists():
        raise InitError(f"{root} is not the top of a git repository: GitHub reads workflows there")
    _own_folder(root, TEMPORARY_DIR)
    _plan(root, wanted)
    changes = init(root)
    with _locked(root):
        for change in (mine := _plan(root, wanted)):
            _write(root, change.path, wanted[change.path])
        temporary = root / TEMPORARY_DIR
        if temporary.is_dir() and not any(temporary.iterdir()):
            temporary.rmdir()
    return Outcome(changes + mine, notes + _other_pins(root, set(wanted), ref))


def from_flags(
    root: Path, callers: str | None, ref: str | None, branch: str | None, keys: str | None = None
) -> Outcome:
    """Run ``devloop init`` as the command line asks: with callers, or as it always was.

    Raises:
        InitError: ``--ref``, ``--default-branch`` or ``--reviewers`` without
            ``--callers``; a flag is never silently ignored.

    """
    if callers is None:
        if ref is not None or branch is not None or keys is not None:
            raise InitError("--ref, --default-branch and --reviewers need --callers")
        return Outcome(init(root))
    return init_callers(
        root,
        Request(
            tuple(callers.split(",")), ref, branch, reviewers(keys) if keys is not None else ()
        ),
    )
