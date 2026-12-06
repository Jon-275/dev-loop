"""The council: role cards, who a change summons, and checks that the council is current.

A role card is one Markdown file per role in ``council.roles_dir`` (default
``devloop/council/``), read by every tool's ``council-review`` skill. Its frontmatter
says when the role is summoned and which reviewer runs it; its body holds the role's
fields, one ``Field: text`` line each (indented lines continue a field)::

    ---
    name: payments                       # the file's name, payments.md
    title: Payments Engineer
    summoned_by: ["src/billing/**"]      # globs, matched as in [tiers]
    tiers: [1, 2]
    reviewer: money                      # roles sharing a reviewer run in one pass
    ---
    Mandate: money is never lost, doubled or rounded wrong.
    Checks: ...
    Severity anchors: ...
    Proof methods: ...
    Decisions enforced: docs/decisions/0001-money.md   (optional, comma-separated)
    Out of scope: ...                                   (optional)
    Known false positives: ...                          (optional)

``devloop council check`` (and ``devloop doctor``) report a bad card, a glob that matches
no file, a decision file that does not exist, and a council with more reviewers for a
tier than ``council.max_reviewers`` allows. ``devloop council plan`` prints which roles
and reviewers a change summons.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from devloop.cli_args import add_root
from devloop.config import CONFIG_FILE, Config, ConfigError, load_config, parse_config
from devloop.git import GitTimeout, git
from devloop.review.gitread import every_changed
from devloop.review.model import ReviewError

if TYPE_CHECKING:
    from devloop.council_report import Report

KEYS = ("name", "title", "summoned_by", "tiers", "reviewer")
REQUIRED = ("Mandate", "Checks", "Severity anchors", "Proof methods")
FIELDS = (*REQUIRED, "Decisions enforced", "Out of scope", "Known false positives")
_SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_LINE = re.compile(r"^([A-Z][A-Za-z ]*):(?: (.*))?$")
#: The library roles every project's council starts with; the rest are domain packs.
ALWAYS = ("architect", "test-quality", "security", "operability", "claims-docs", "editor")
_SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__"})


class CouncilError(ValueError):
    """Raised when a role card cannot be read or breaks the card format."""


@dataclass(frozen=True)
class RoleCard:
    """One council role: when it is summoned, who runs it, and what it checks."""

    name: str
    title: str
    summoned_by: tuple[str, ...]
    tiers: tuple[int, ...]
    reviewer: str
    fields: dict[str, str]

    @property
    def decisions(self) -> tuple[str, ...]:
        """The decision files this role enforces."""
        text = self.fields.get("Decisions enforced", "")
        return tuple(part.strip() for part in text.split(",") if part.strip())


@dataclass(frozen=True)
class Plan:
    """The roles a change summons, and those roles grouped by the reviewer that runs them."""

    tier: int
    roles: tuple[RoleCard, ...]
    reviewers: dict[str, tuple[str, ...]]


def _frontmatter(lines: list[str]) -> tuple[dict[str, object], list[str]]:
    """Split ``lines`` into the parsed frontmatter and the body lines."""
    if not lines or lines[0].strip() != "---":
        raise CouncilError("a role card must start with --- frontmatter")
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        raise CouncilError("the frontmatter is never closed with ---") from None
    meta: dict[str, object] = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key not in KEYS:
            raise CouncilError(f"{key} is not a role card key ({', '.join(KEYS)})")
        try:
            meta[key] = json.loads(value) if value[:1] in '["' and value else value
        except ValueError:
            raise CouncilError(f"{key}: {value} is not valid") from None
    return meta, lines[end + 1 :]


def _body(lines: list[str]) -> dict[str, str]:
    """Parse the body's ``Field: text`` lines, joining indented continuation lines."""
    fields: dict[str, str] = {}
    current = ""
    for number, line in enumerate(lines, 1):
        if not line.strip():
            current = ""
            continue
        if line[:1] in " \t":
            if not current:
                raise CouncilError(f"body line {number}: an indented line must continue a field")
            fields[current] = f"{fields[current]} {line.strip()}".strip()
            continue
        match = _LINE.match(line)
        if not match:
            raise CouncilError(f"body line {number} is not 'Field: text'")
        name = match.group(1)
        if name not in FIELDS:
            raise CouncilError(f"{name} is not a role card field ({', '.join(FIELDS)})")
        if name in fields:
            raise CouncilError(f"{name} appears twice")
        fields[name], current = (match.group(2) or "").strip(), name
    for name in REQUIRED:
        if name not in fields:
            raise CouncilError(f"{name} is missing")
        if not fields[name]:
            raise CouncilError(f"{name} is empty")
    return fields


def parse_card(text: str, stem: str) -> RoleCard:
    """Parse and validate the role card in ``text``, read from ``<stem>.md``."""
    meta, body = _frontmatter(text.splitlines())
    name, title, reviewer = meta.get("name"), meta.get("title"), meta.get("reviewer")
    summoned, tiers = meta.get("summoned_by"), meta.get("tiers")
    if name != stem:
        raise CouncilError(f"name {name!r} must match its file {stem}.md")
    if not isinstance(title, str) or not title:
        raise CouncilError("title is required")
    if (
        not isinstance(summoned, list)
        or not summoned
        or not all(isinstance(g, str) and g for g in summoned)
    ):
        raise CouncilError('summoned_by must be a non-empty list of globs, like ["src/**"]')
    if (
        not isinstance(tiers, list)
        or not tiers
        or not all(type(t) is int and t in (1, 2, 3) for t in tiers)
    ):
        raise CouncilError("tiers must be a non-empty list of 1, 2 or 3")
    if not isinstance(reviewer, str) or not _SLUG.fullmatch(reviewer):
        raise CouncilError("reviewer must be lower-case letters, digits and single hyphens")
    return RoleCard(
        name=stem,
        title=title,
        summoned_by=tuple(summoned),
        tiers=tuple(sorted(set(tiers))),
        reviewer=reviewer,
        fields=_body(body),
    )


def load_cards(folder: Path, label: str = "") -> dict[str, RoleCard]:
    """Load every role card in ``folder`` (none if it does not exist), keyed by name.

    Raises:
        CouncilError: a card cannot be read or is invalid; the message names its file.

    """
    if not folder.is_dir():
        return {}
    prefix = f"{label}/" if label else ""
    cards: dict[str, RoleCard] = {}
    for path in sorted(folder.glob("*.md")):
        if path.name == "README.md":
            continue
        try:
            cards[path.stem] = parse_card(path.read_text(encoding="utf-8"), path.stem)
        except (OSError, UnicodeDecodeError) as error:
            raise CouncilError(f"{prefix}{path.name}: cannot be read ({error})") from None
        except CouncilError as error:
            raise CouncilError(f"{prefix}{path.name}: {error}") from None
    return cards


@dataclass(frozen=True)
class Rules:
    """What a change is judged by: the settings, the role cards, and where they came from."""

    config: Config
    cards: dict[str, RoleCard]
    #: The line that tells the reader which rules were used.
    source: str
    #: Where the project sits below the top of its repository ("" at the top, or "a/b/").
    below: str = ""

    def edited_by(self, own: Iterable[str]) -> bool:
        """Return whether a changed path of the project's ``own`` is a rule, or the roles folder."""
        at = _roles_folder(self.config)
        return any(
            _is_rule(p, at) or p == at or at.startswith(f"{p}/") or p.startswith(f"{at}/")
            for p in own
        )


class Hints(NamedTuple):
    """What to do next when the rules cannot be read: it differs by who asked."""

    no_repo: str
    no_commit: str
    unreadable: str


#: For ``plan`` and ``report``, where the base is the reader's to name.
BASE_HINTS = Hints(
    "--rules worktree previews the working tree's rules",
    "fetch it (git fetch), or pass --base if the default branch has another name",
    "Fix them on the base; --rules worktree previews this change's own rules, "
    "which is not a verdict",
)
#: For ``report --post``, where the commit is the one GitHub named.
POST_HINTS = Hints(
    "run it in a clone of the repository",
    "fetch the default branch (git fetch), then post again",
    "Fix them on the default branch; re-running will not help until then",
)


def project_paths(listing: Sequence[str], below: str) -> tuple[list[str], list[str]]:
    """Return a change's files as the project names them: its own, then all of them.

    Git and GitHub list a change from the top of the repository; the globs, the cards
    and ``--paths`` are from the project. A nested project's own files are named from
    its folder ``below``; a file outside it keeps its path, so a glob can still raise
    the tier.
    """
    own = [path[len(below) :] for path in listing if path.startswith(below)]
    return own, own + [path for path in listing if not path.startswith(below)]


#: The modes git gives a regular file. A symlink (120000) or a submodule is not one.
_REGULAR = ("100644", "100755")


def _entries(root: Path, commit: str, path: str) -> list[tuple[str, str, str, str]]:
    """Return git's (mode, type, object, name) for ``path`` at ``commit``.

    A path ending in ``/`` lists the folder's children, and ``""`` lists the top. The
    path is taken as written, never as a pattern. Nothing there is an empty list; a git
    failure raises, so a read that failed is never taken for "nothing there".
    """
    where = ["--", path] if path else []
    listing = ("--no-replace-objects", "--literal-pathspecs", "ls-tree", "-z", commit)
    found = []
    for record in filter(None, git(root, *listing, *where).split("\0")):
        meta, name = record.split("\t", 1)
        mode, kind, obj = meta.split(" ")
        found.append((mode, kind, obj, name))
    return found


def _file_at(root: Path, base: str, entry: tuple[str, str, str, str]) -> str:
    """Return the text of one regular file listed at the base.

    Raises:
        CouncilError: the entry is a link, a folder or a submodule, or is not UTF-8
            text: the change is not judged by it.

    """
    mode, kind, obj, name = entry
    if kind != "blob" or mode not in _REGULAR:
        raise CouncilError(f"{name} at {base} is not a regular file")
    try:
        return git(root, "--no-replace-objects", "cat-file", "blob", obj)
    except UnicodeDecodeError:
        raise CouncilError(f"{name} at {base} is not UTF-8 text") from None


def _cards_at(root: Path, base: str, commit: str, folder: str) -> dict[str, RoleCard]:
    """Return the role cards in ``folder`` at the base, as ``load_cards`` would load them.

    Raises:
        CouncilError: the folder, or a folder above it, is there but is not a folder (a
            link, say), or a card is not a regular, valid file. A folder that is not
            there at all has no cards.

    """
    parts = PurePosixPath(folder).parts
    for depth in range(1, len(parts) + 1):
        step = "/".join(parts[:depth])
        found = _entries(root, commit, step)
        if not found:
            return {}
        if found[0][1] != "tree":
            raise CouncilError(f"{step} at {base} is not a folder")
    cards: dict[str, RoleCard] = {}
    for entry in _entries(root, commit, f"{folder}/" if parts else ""):
        name = PurePosixPath(entry[3]).name
        if not name.endswith(".md") or name == "README.md":
            continue
        try:
            if name == ".md":
                raise CouncilError("a card needs a name before .md")
            cards[name[:-3]] = parse_card(_file_at(root, base, entry), name[:-3])
        except CouncilError as error:
            said = str(error)
            raise CouncilError(
                said if said.startswith(entry[3]) else f"{entry[3]}: {said}"
            ) from None
    return cards


def _git_said(error: subprocess.CalledProcessError) -> str:
    """Return the first line git printed about a failure, without its ``fatal:``."""
    lines = str(error.stderr or "").strip().splitlines()
    return lines[0].removeprefix("fatal: ").strip() if lines else "git failed"


def _roles_folder(config: Config) -> str:
    """Return the settings' roles folder as git names it: no ``./``, ``//`` or end slash."""
    return PurePosixPath(config.council.roles_dir).as_posix()


def _is_rule(path: str, folder: str) -> bool:
    """Return whether ``path`` is the settings file or a role card in ``folder``."""
    file = PurePosixPath(path)
    card = file.name.endswith(".md") and file.name != "README.md"
    return path == CONFIG_FILE or (card and file.parent.as_posix() == folder)


def rules_at(
    root: Path, base: str, *, name: str = "", hints: Hints = BASE_HINTS, exact: bool = False
) -> Rules:
    """Return the rules as they are at ``base``, read as git objects, never working files.

    A branch can commit, or leave uncommitted, any ``devloop.toml`` and any role cards;
    none of it is read here: the rules are those of the commit ``base`` names. The cards
    come from the folder the base's own settings name.

    A project kept in a folder of its repository is read from that folder at the base,
    and the rules line names the files with that folder. ``name`` is what the reader is
    told the commit is, where ``base`` is an id they did not choose; ``hints`` is what
    they are told to do next. With ``exact``, ``base`` is a commit's full name and must
    resolve to itself: a branch named like one, or a tag's own id, is refused.

    Raises:
        CouncilError: the root is not in a repository; the base or the project's folder
            has an unprintable character; the base is not a commit here; its settings
            or a card cannot be read, is not a
            regular file or is not valid; or the roles folder, or one above it, is a
            link or a file. Never answered with the working tree's.

    """
    if not base.isprintable():  # a line break in it would print as a line of its own
        raise CouncilError("--base has an unprintable character in it")
    cannot = f"the rules cannot be read at {name or base}"
    try:
        below = git(root, "rev-parse", "--show-prefix").removesuffix("\n")
    except subprocess.CalledProcessError:
        raise CouncilError(f"{cannot} ({root} is not a git repository): {hints.no_repo}") from None
    if not below.isprintable():  # it is printed in the rules line
        raise CouncilError(f"{cannot}: the project's folder has an unprintable character in it")
    try:
        commit = git(root, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")
    except subprocess.CalledProcessError as error:
        raise CouncilError(
            f"{cannot} (it is not a commit here: {_git_said(error)}): {hints.no_commit}"
        ) from None
    commit = commit.strip()
    if exact and commit != base:
        raise CouncilError(f"{cannot}: {base[:12]} does not name that commit here")
    try:
        settings = _entries(root, commit, CONFIG_FILE)
        if not settings:
            raise CouncilError(f"{below}{CONFIG_FILE} is not there")
        config = parse_config(_file_at(root, base, settings[0]))
        cards = _cards_at(root, base, commit, _roles_folder(config))
    except UnicodeDecodeError:  # git's listing: a file name there is not UTF-8
        raise CouncilError(
            f"{cannot} ({commit[:12]}): a file name is not UTF-8. {hints.unreadable}"
        ) from None
    except (subprocess.CalledProcessError, ConfigError, CouncilError) as error:
        why = _git_said(error) if isinstance(error, subprocess.CalledProcessError) else str(error)
        raise CouncilError(f"{cannot} ({commit[:12]}): {why}. {hints.unreadable}") from None
    where = f"{name or base} ({commit[:12]})"
    source = f"Rules: {below}{CONFIG_FILE} and {len(cards)} role card(s) at {where}."
    return Rules(config, cards, source, below)


#: The rules line when the working tree's own rules were used.
PREVIEW = "Rules: the working tree's devloop.toml and role cards: a preview, not what CI judges by."
#: Said when the change itself edits the rules it is not judged by.
EDITS_RULES = (
    "This change edits the rules; it is judged by the base's. "
    "--rules worktree previews the new ones."
)


def _library_texts() -> dict[str, str]:
    """Return the text of every role card devloop ships, keyed by name."""
    folder = resources.files("devloop").joinpath("council_library")
    return {
        entry.name.removesuffix(".md"): entry.read_text(encoding="utf-8")
        for entry in sorted(folder.iterdir(), key=lambda e: e.name)
        if entry.name.endswith(".md")
    }


def library() -> dict[str, RoleCard]:
    """Return the role library devloop ships: the always-present roles and the packs."""
    return {name: parse_card(text, name) for name, text in _library_texts().items()}


def add(root: Path, names: Sequence[str]) -> list[str]:
    """Copy library cards into the project's council; return the files written.

    Nothing is written unless every name is a library role with no card yet.

    Raises:
        CouncilError: a name is not in the library, or the project already has its card.

    """
    folder = load_config(root / CONFIG_FILE).council.roles_dir
    texts = _library_texts()
    for name in names:
        if name not in texts:
            raise CouncilError(f"no library role {name!r}; `devloop council library` lists them")
        if (root / folder / f"{name}.md").exists():
            raise CouncilError(f"{folder}/{name}.md exists; not replacing it")
    (root / folder).mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / folder / f"{name}.md").write_text(texts[name], encoding="utf-8")
    return [f"{folder}/{name}.md" for name in names]


def _grouped(tier: int, roles: tuple[RoleCard, ...]) -> Plan:
    """Return the plan of a tier-``tier`` change that summons ``roles``, grouped by reviewer."""
    reviewers: dict[str, tuple[str, ...]] = {}
    for card in roles:
        reviewers[card.reviewer] = (*reviewers.get(card.reviewer, ()), card.name)
    return Plan(tier=tier, roles=roles, reviewers=dict(sorted(reviewers.items())))


def plan(cards: Mapping[str, RoleCard], paths: Sequence[str], tier: int) -> Plan:
    """Return the roles a tier-``tier`` change to ``paths`` summons, grouped by reviewer."""
    return _grouped(
        tier,
        tuple(
            card
            for _, card in sorted(cards.items())
            if tier in card.tiers
            and any(fnmatchcase(p, g) for p in paths for g in card.summoned_by)
        ),
    )


def plan_unlisted(cards: Mapping[str, RoleCard], required: Sequence[int]) -> Plan:
    """Return the plan for a change whose files are not known.

    Its tier is the strictest of ``required`` (the tiers that need a council; tier 1
    where none does), and it summons every role of any tier in ``required``: whatever
    the files are, listed whole they would summon no role this leaves out.
    """
    return _grouped(
        min(required, default=1),
        tuple(card for _, card in sorted(cards.items()) if set(card.tiers) & set(required)),
    )


def project_files(root: Path) -> list[str]:
    """Return the project's files: git's tracked and unignored ones, or a walk without git.

    Raises:
        GitTimeout: git did not answer in time.

    """
    try:
        out = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return [p for p in out.split("\0") if p]
    except GitTimeout:  # git is there but did not answer: never a walk that lists ignored files
        raise
    except (OSError, subprocess.CalledProcessError):
        return [
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and not _SKIP_DIRS & set(p.relative_to(root).parts)
        ]


def problems(root: Path, config: Config | None = None) -> list[str]:
    """Return every problem with the project's council; empty when it is current."""
    config = config or load_config(root / CONFIG_FILE)
    label = config.council.roles_dir
    try:
        cards = load_cards(root / label, label)
    except CouncilError as error:
        return [str(error)]
    if not cards:
        return []
    files = project_files(root)
    found: list[str] = []
    for name, card in cards.items():
        where = f"{label}/{name}.md"
        for decision in card.decisions:
            if not (root / decision).is_file():
                found.append(f"{where}: Decisions enforced names {decision}, which does not exist")
        dead = [g for g in card.summoned_by if not any(fnmatchcase(f, g) for f in files)]
        if dead:
            found.append(f"{where}: summoned_by matches no file: {', '.join(dead)}")
    for tier, budget in sorted(config.council.max_reviewers.items()):
        names = sorted({c.reviewer for c in cards.values() if tier in c.tiers})
        if len(names) > budget:
            found.append(
                f"council: {len(names)} reviewers ({', '.join(names)}) can review a "
                f"tier-{tier} pull request but council.max_reviewers allows {budget}; "
                "group roles under fewer reviewers"
            )
    return found


#: What calls for a library pack: dependency names, and file globs (``*`` matches ``/``).
SIGNALS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "payments": (("stripe", "braintree", "adyen", "paypalrestsdk", "squareup"), ()),
    "ml-statistics": (
        ("scikit-learn", "torch", "tensorflow", "xgboost", "lightgbm", "statsmodels"),
        (),
    ),
    "llm-apps": (("anthropic", "@anthropic-ai/sdk", "openai", "langchain", "litellm"), ()),
    "frontend-ux": (("react", "vue", "svelte", "@angular/core"), ()),
    "mobile": (("react-native", "expo"), ("*AndroidManifest.xml", "*pubspec.yaml")),
    "infrastructure": ((), ("*.tf", "*Chart.yaml", "*kustomization.yaml")),
    "data-engineering": (
        ("sqlalchemy", "alembic", "dbt-core"),
        ("*migrations/*.py", "*migrations/*.sql", "*alembic.ini"),
    ),
    "crm-revops": (("simple-salesforce", "hubspot-api-client"), ()),
    "financial-modeling": (("openpyxl", "xlsxwriter", "xlwings"), ("*.xlsx", "*.xlsm")),
}
_NAME = re.compile(r"^\s*(@?[A-Za-z0-9][A-Za-z0-9._/-]*)")
#: Where dependencies are declared: at the root or one folder down.
_MANIFESTS = ("pyproject.toml", "requirements*.txt", "package.json")


def _names(specs: object) -> Iterator[str]:
    """Yield the lower-case package names in a list of requirement strings."""
    for spec in specs if isinstance(specs, list) else []:
        found = _NAME.match(spec) if isinstance(spec, str) else None
        if found:
            yield found.group(1).lower()


def _declared(path: Path) -> Iterator[str]:
    """Yield the dependency names one manifest declares; an unreadable one declares none."""
    try:
        text = path.read_text(encoding="utf-8")
        if path.name == "package.json":
            data = json.loads(text)
            for key in ("dependencies", "devDependencies", "peerDependencies"):
                yield from (n.lower() for n in (data.get(key) or {}))
        elif path.name == "pyproject.toml":
            data = tomllib.loads(text)
            project = data.get("project", {})
            yield from _names(project.get("dependencies"))
            for group in (project.get("optional-dependencies") or {}).values():
                yield from _names(group)
            for group in (data.get("dependency-groups") or {}).values():
                yield from _names(group)
        else:
            yield from _names(text.splitlines())
    except (OSError, UnicodeDecodeError, ValueError, AttributeError):
        return


def _dependencies(root: Path, files: Sequence[str]) -> dict[str, str]:
    """Return each declared dependency name and the manifest that declares it."""
    found: dict[str, str] = {}
    for rel in files:
        name = rel.rsplit("/", 1)[-1]
        folder = rel.rsplit("/", 2)[-2] if "/" in rel else ""
        requirements = folder == "requirements" and name.endswith(".txt")
        if requirements or (rel.count("/") <= 1 and any(fnmatchcase(name, m) for m in _MANIFESTS)):
            for dep in _declared(root / rel):
                found.setdefault(dep, rel)
    return found


#: The council's status name, folded for comparison (``council_status.CONTEXT``, which
#: imports this module, so the name is written here and a test keeps the two the same).
COUNCIL_STATUS = "council review"


def checks_warnings(config: Config) -> list[str]:
    """Return a warning when ``[checks]`` selects tests and no full run guards the merge.

    Test selection never decides a merge only while the merge gate needs one full run on
    the exact head (``gate.full_workflow``, with ``gate-full.yml`` called). Without it, a
    required quick job that ran a selection is the merge evidence.
    """
    if config.checks is None or config.gate.full_workflow:
        return []
    return [
        "[checks] selects the tests a push runs, but gate.full_workflow is not set: nothing "
        "runs every test before a merge, so a selection could decide one. Set "
        "gate.full_workflow and call gate-full.yml (docs/checks.md)"
    ]


def reviewer_warnings(config: Config) -> list[str]:
    """Return a warning when a ``reflection`` reviewer sends a key of its own to Reflection.

    ``reflection`` is a reserved built-in name (decision 0021): a
    ``[review.reviewers.reflection]`` table that sets its own ``key`` can still resolve to
    the built-in endpoint. That is right for a project that renamed its Reflection key,
    and a trap for one that meant a reviewer of its own. The endpoint is the one
    resolving the reviewer gives, so a table that switches to another API (and so to
    another host) is not warned about; one that cannot resolve is reported when used. A
    table that sets its own ``base_url``, even Reflection's, chose its endpoint on purpose.
    """
    from urllib.parse import urlparse

    from devloop.review.providers import BUILT_IN, resolve

    own = config.review.reviewers.get("reflection")
    built_in = BUILT_IN["reflection"]
    if own is None or not own.key or own.key == built_in.key or own.base_url:
        return []
    try:
        resolved = resolve("reflection", config.review.reviewers)
    except ReviewError:
        return []
    if resolved.base_url != built_in.base_url:
        return []
    host = urlparse(built_in.base_url).hostname or built_in.base_url
    return [
        f"[review.reviewers.reflection] sets key {own.key!r} and no base_url, so that key "
        f"is sent to Reflection's built-in endpoint ({host}). If this is a reviewer of "
        "your own, set its base_url, or give it another name (decision 0021)"
    ]


def gate_warnings(config: Config) -> list[str]:
    """Return a warning when the merge gate is told to wait for the council's status.

    The gate counts only statuses the workflow account posted. ``council.yml`` posts
    ``Council review`` as that account where no council is required, so the gate passes
    there; a real verdict is posted by a maintainer, which the gate does not count. On a
    pull request whose tier needs the council the gate therefore waits for ever. The
    configuration still loads: it worked for every other pull request, and refusing it
    would stop every devloop command of a project that upgrades.
    No tier in ``council.require_status`` means no pull request needs the council, so
    there is nothing to warn about.
    """
    named = [name for name in config.gate.statuses if name.strip().casefold() == COUNCIL_STATUS]
    if not named or not config.council.require_status:
        return []  # with no tier that needs the council, the workflow's success always passes
    tiers = ", ".join(str(tier) for tier in config.council.require_status)
    return [
        f"gate.statuses names {named[0]!r} (set there, or taken from labels.wait_for): a "
        "maintainer posts the council's verdict and the gate counts only the workflow "
        f"account's statuses, so the gate never passes a pull request that needs the "
        f"council (council.require_status: tier {tiers}). Set gate.statuses without it "
        "and require it as its own check (docs/council.md)"
    ]


#: A job that calls a shared workflow, by any reference to a file of that name (``{}``).
_CALLS = r"""\buses:\s*["']?[^\s"'#]*/{}(?:@|["']|[\s,}}]|$)"""


#: A line that names the event as a key, or as the first value of ``on:``.
_TARGET_KEY = re.compile(r"""\s*(?:on:\s*)?[\[{]?\s*["']?pull_request_target["']?\s*(?::|\]|,|$)""")


def _target_entry(lines: Sequence[str]) -> str:
    """Return the lines of a workflow's ``pull_request_target`` entry, or an empty string.

    The line that names the event as a key (or first after ``on:``) and the lines
    indented below it: where its types are, whether written on that line or as a list
    under it. A line that only mentions the event, such as a workflow's name, is not it.
    """
    for at, line in enumerate(lines):
        if _TARGET_KEY.match(line):
            depth = len(line) - len(line.lstrip())
            entry = [line]
            for later in lines[at + 1 :]:
                if later.strip() and len(later) - len(later.lstrip()) <= depth:
                    break
                entry.append(later)
            return "\n".join(entry)
    return ""


def _types(entry: str) -> str:
    """Return the text of the ``types`` list in an event's entry, or an empty string.

    A list in brackets up to its closing bracket, or the ``-`` items on the lines below
    the key: a path or branch filter of the same entry is not part of it.
    """
    found = re.search(r"""["']?\btypes["']?\s*:(.*)""", entry, re.S)
    if found is None:
        return ""
    if found[1].lstrip().startswith("["):
        return found[1].split("]", 1)[0]
    first, *below = found[1].splitlines() or [""]
    items = [first]
    for line in below:
        if line.strip() and not line.strip().startswith("-"):
            break
        items.append(line)
    return "\n".join(items)


def _job(lines: Sequence[str], at: int) -> str:
    """Return the text of the job that line ``at`` belongs to: its key and what is under it."""
    depth = len(lines[at]) - len(lines[at].lstrip())
    start = at
    for before in range(at - 1, -1, -1):
        if lines[before].strip() and len(lines[before]) - len(lines[before].lstrip()) < depth:
            start = before
            break
    edge = len(lines[start]) - len(lines[start].lstrip())
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if line.strip() and len(line) - len(line.lstrip()) <= edge:
            break
        block.append(line)
    return "\n".join(block)


def _callers(root: Path, workflow: str) -> list[tuple[str, str, str]]:
    """Return each call of shared ``workflow`` under ``root``: file name, types, job.

    The job is the text of the job that makes the call; a file with two calls is
    listed twice.

    The types are the text of the ``types`` list of its ``pull_request_target`` entry
    (:func:`_target_entry`, :func:`_types`). The workflow's text is read, comments left
    out, with no YAML reader: a call is ``uses:`` with a path that ends in the
    workflow's name. That is enough for a warning, and it has limits: an ``on:``
    written on one line counts every event on that line, and only the workflows under
    ``root`` are read, so a project in a folder of its repository is not judged. A
    workflow that cannot be read is not judged.
    """
    calls = re.compile(_CALLS.format(re.escape(workflow)), re.M)
    found = []
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        bare = [line.split("#", 1)[0] for line in lines]
        text, name = "\n".join(bare), path.relative_to(root).as_posix()
        for call in calls.finditer(text):  # over the whole text: a path may sit on the next line
            at = text.count("\n", 0, call.start())
            found.append((name, _types(_target_entry(bare)), _job(bare, at)))
    return found


#: A test of a pull request's draft flag, in any spelling an expression allows:
#: ``pull_request.draft``, ``['pull_request']['draft']``, ``['pull_request' ][ 'draft' ]``.
_DRAFT = re.compile(r"""pull_request\s*['"]?\s*\]?\s*(?:\.|\[\s*['"])\s*draft\b""")
#: A job's key, at the indent of the jobs under ``jobs:``.
_JOB_KEY = re.compile(r"""\s*["']?([A-Za-z_][\w-]*)["']?\s*:""")


def _jobs(lines: Sequence[str]) -> dict[str, str]:
    """Return the text of each job under ``jobs:``, by name; empty when there is none."""
    top = next((i for i, line in enumerate(lines) if re.match(r"jobs\s*:\s*$", line)), None)
    if top is None:
        return {}
    found: dict[str, list[str]] = {}
    indent, name = -1, ""
    for line in lines[top + 1 :]:
        if not line.strip():
            continue
        depth = len(line) - len(line.lstrip())
        if depth == 0:
            break
        if indent < 0:
            indent = depth
        key = _JOB_KEY.match(line)
        if depth == indent and key:
            name = key.group(1)
            found[name] = []
        if name:
            found[name].append(line)
    return {key: "\n".join(text) for key, text in found.items()}


def _needs(job: str) -> list[str] | None:
    """Return the names a job's text lists under ``needs:``; ``None`` when unreadable.

    One name, a list on one line, or a block of ``-`` items (indented, or at the key's
    own indent). Any other shape, such as a list over several lines, is ``None``.
    """
    lines = job.splitlines()
    for at, line in enumerate(lines):
        said = re.match(r"(\s*)needs\s*:\s*(.*?)\s*$", line)
        if not said:
            continue
        value = said.group(2)
        if value.startswith("[") and not value.endswith("]"):
            return None  # a list over several lines
        if value:
            names = value.removeprefix("[").removesuffix("]").split(",")
        else:
            depth, names = len(said.group(1)), []
            for item in lines[at + 1 :]:
                indent = len(item) - len(item.lstrip())
                if item.strip() and (
                    indent < depth or (indent == depth and item.strip()[0] != "-")
                ):
                    break
                names.append(item.strip().removeprefix("-"))
        found = [name.strip().strip("'\"") for name in names if name.strip()]
        return found or None
    return []


def _skips_drafts(path: Path, job: str) -> bool:
    """Return whether the calling ``job``, or a job it needs, tests the draft flag.

    The jobs it needs, at any depth, count: one of them can skip or fail on a draft, and
    the call is then skipped too. Another job of the file does not. When the jobs cannot
    be told apart (no ``jobs:`` block, a need of a name not found, or a ``needs:`` this
    reader cannot read), the whole file is read: a warning too many, never one too few.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    bare = [line.split("#", 1)[0] for line in lines]
    jobs = _jobs(bare)
    whole = bool(_DRAFT.search("\n".join(bare)))
    todo = _needs(job)
    if todo is None:
        return whole
    texts, seen = [job], set[str]()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        more = _needs(jobs[name]) if name in jobs else None
        if more is None:
            return whole
        texts.append(jobs[name])
        todo.extend(more)
    return bool(_DRAFT.search("\n".join(texts)))


def caller_warnings(root: Path) -> list[str]:
    """Return a warning for each caller of ``council.yml`` that misses an event it needs.

    Without ``edited``, a change of base starts no run. A caller that skips drafts and
    has no ``ready_for_review`` never judges a pull request made ready.

    A pull request's files are those between its head and its merge base, so a change of
    base changes what is judged. Only the ``edited`` event says the base changed.
    """
    callers = _callers(root, "council.yml")
    late = [n for n, types, _ in callers if not re.search(r"\bedited\b", types)]
    found = [
        f"{name} calls council.yml without the `edited` event: no run starts when a pull "
        "request's base changes, so a verdict judged against the old base stands until "
        "the next push. Add `edited` to its pull_request_target types (docs/council.md)"
        for name in dict.fromkeys(late)
    ]
    # A caller that skips drafts must run when a draft is made ready, or that pull
    # request never gets a Council review status.
    never = [
        n
        for n, types, job in callers
        if _skips_drafts(root / n, job) and not re.search(r"\bready_for_review\b", types)
    ]
    found += [
        f"{name} skips drafts but has no `ready_for_review` event: a pull request made ready "
        "never gets a Council review. Add `ready_for_review` to its pull_request_target "
        "types (docs/council.md)"
        for name in dict.fromkeys(never)
    ]
    return found


def base_caller_warnings(root: Path) -> list[str]:
    """Return a warning for each workflow that calls ``base.yml`` without all its events.

    The Base check is told, by each event, what a check ran against. A caller that
    leaves one out starts no run for it, so a check that ran then is never judged. Only
    a job that passes the ``devloop`` input counts: a project's own ``base.yml`` is not
    devloop's, whatever else the same file calls.
    """
    from devloop.base_check import EVENTS

    found: list[str] = []
    for name, types, job in _callers(root, "base.yml"):
        if not re.search(r"""\bdevloop["']?\s*:""", job):
            continue
        missing = [event for event in EVENTS if not re.search(rf"\b{event}\b", types)]
        if missing and not any(said.startswith(f"{name} ") for said in found):
            found.append(
                f"{name} calls base.yml without the event(s) {', '.join(sorted(missing))}: "
                "a check that runs on an event the Base check does not see is a base it "
                "never judges. List all seven pull_request_target types (docs/base-check.md)"
            )
    return found


def warnings(root: Path, config: Config | None = None) -> list[str]:
    """Return what the council may not cover (plan 7.5); warnings never fail a check.

    A signal (a dependency or file) that calls for a library pack no card covers and the
    owner did not decline, a decision file no role enforces, an unknown declined pack,
    a merge gate told to wait for the council's status (:func:`gate_warnings`), and,
    where a tier needs the council, a caller of ``council.yml`` that does not run when a
    pull request's base changes (:func:`caller_warnings`), and a caller of ``base.yml``
    that leaves out one of its events (:func:`base_caller_warnings`).
    """
    try:
        config = config or load_config(root / CONFIG_FILE)
    except (ConfigError, OSError, UnicodeDecodeError):
        return []  # a broken config is a problem, reported by diagnose()
    found = gate_warnings(config)  # needs no card, so a broken card does not hide it
    found += checks_warnings(config)
    found += reviewer_warnings(config)
    found += base_caller_warnings(root)
    if config.council.require_status:
        found += caller_warnings(root)
    try:
        label = config.council.roles_dir
        cards = load_cards(root / label, label)
    except (CouncilError, OSError, UnicodeDecodeError):
        return found  # a broken card is a problem, reported by diagnose()
    if not cards:
        return found
    packs = set(library()) - set(ALWAYS)
    found += [
        f"council.declined names {name}, which is not a library pack"
        for name in config.council.declined
        if name not in packs
    ]
    files = project_files(root)
    deps = _dependencies(root, files)
    for pack, (names, globs) in SIGNALS.items():
        if pack in cards or pack in config.council.declined:
            continue
        dep = next((n for n in names if n in deps), None)
        hit = next((f for f in files for g in globs if fnmatchcase(f, g)), None)
        evidence = f"{dep} in {deps[dep]}" if dep else hit
        if evidence:
            found.append(
                f"signal: {evidence} calls for the {pack} pack, which no role card covers; "
                f"add it (devloop council add {pack}) or list it in council.declined"
            )
    enforced = {PurePosixPath(d).as_posix() for card in cards.values() for d in card.decisions}
    for rel in files:
        if fnmatchcase(rel, "docs/decisions/*.md") and not rel.endswith("/README.md"):
            if rel not in enforced:
                found.append(
                    f"{rel} is enforced by no role; name it in a card's Decisions enforced "
                    "if a review should check it"
                )
    return found


def _changed(root: Path, base: str, head: str = "HEAD") -> list[str]:
    """Return the files ``head`` changes since its branch left ``base``.

    A moved file is listed where it came from and where it went
    (:func:`devloop.review.gitread.every_changed`), so moving code out of a tier-1
    folder does not lower the change's tier.
    """
    return every_changed(base, head, root)


def _given(root: Path, paths: Sequence[str]) -> list[str]:
    """Return ``--paths`` as files relative to the project root, as the tier globs read them.

    ``./`` and doubled slashes are dropped. A path that is absolute, climbs out with
    ``..``, ends in a slash or is a folder there is refused: none of them matches a glob
    such as ``src/*``, so the change would read as a lower tier with nothing said.

    Raises:
        CouncilError: a path is not a file's path relative to the project root.

    """
    given = []
    for raw in paths:
        pure = PurePosixPath(raw)  # "././a//b" reads as "a/b"; "" and "./" as "."
        path = str(pure)
        folder = raw.endswith("/") or path == "." or (root / path).is_dir()
        if pure.is_absolute() or ".." in pure.parts or folder:
            raise CouncilError(
                f"--paths takes files relative to the project root, not {raw!r}: "
                "name each file, and for a moved file its old path too"
            )
        given.append(path)
    return given


def _read(args: argparse.Namespace) -> Report | None:
    """Return ``args.report`` parsed, or None with the reason printed: not judged.

    ``--require-proof`` holds the report's proof blocks to its counts; without it the
    report module's own default decides.
    """
    from devloop.council_report import ReportError, read_report

    try:
        return read_report(args.report, "required" if args.require_proof else None)
    except (ReportError, OSError, UnicodeDecodeError) as error:
        print(f"devloop council report: {error}", file=sys.stderr)
        return None


def _report(
    args: argparse.Namespace, head: str, chosen: Plan, required: Sequence[int], base: str | None
) -> int:
    """Judge ``args.report`` for ``head``: 0 success, 1 failure or pending, 2 not judged.

    Not judged: the report cannot be read, or its proof was required and is refused.

    ``base`` is the merge base the files were read against, or None with ``--paths``.

    By the working tree's rules the line says it is a preview, so it cannot pass for the
    verdict where only the last line is read.
    """
    from devloop.council_report import judge, proof_line

    report = _read(args)
    if report is None:
        return 2
    print(proof_line(report))  # before the verdict, which stays the last line
    verdict = judge(report, head, chosen, required, args.pr, base)
    label = " (a preview, not the verdict)" if args.rules == "worktree" else ""
    print(f"Council review{label}: {verdict.state}: {verdict.description}")
    return 0 if verdict.state == "success" else 1


def main(argv: Sequence[str]) -> int:
    """Run ``devloop council``: check, plan, list the library or add library roles."""
    from devloop.review.run import pr_tier

    parser = argparse.ArgumentParser(prog="devloop council", description=__doc__.split("\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    for action, text in (
        ("check", "report every council problem"),
        ("plan", "print the roles and reviewers a change summons"),
        ("library", "list the roles devloop ships"),
        ("add", "copy library roles into this project's council"),
        ("report", "judge a council report for this change: the Council review verdict"),
    ):
        sub = actions.add_parser(action, help=text)
        if action != "library":  # the shipped library reads no project (decision 0029)
            add_root(sub)
        if action in ("plan", "report"):
            sub.add_argument("--base", default="origin/main", help="the branch's base")
            sub.add_argument("--paths", nargs="*", help="the changed files (default: git)")
            sub.add_argument(
                "--rules",
                choices=("base", "worktree"),
                default="base",
                help="whose devloop.toml and role cards judge the change: the base's "
                "(default), or the working tree's as a preview that cannot be posted; "
                "report --post always judges by the default branch's tip",
            )
        if action == "add":
            sub.add_argument("roles", nargs="+", help="library role names")
        if action == "report":
            sub.add_argument("--report", type=Path, help="review-pr<N>.md (none: CI's status)")
            sub.add_argument("--head", help="the commit to judge (default: HEAD)")
            sub.add_argument("--pr", type=int, help="the pull request the report must be for")
            sub.add_argument("--post", action="store_true", help="post it as the PR's status")
            sub.add_argument("--repo", help="owner/name (default: GITHUB_REPOSITORY or gh)")
            sub.add_argument("--run-url", default="", help="the status's link")
            sub.add_argument(
                "--require-proof",
                action="store_true",
                help="refuse a report whose P0 and P1 counts and proof blocks disagree",
            )
    args = parser.parse_args(list(argv))
    if args.action == "library":
        for name, card in library().items():
            print(f"{'always' if name in ALWAYS else 'pack  '}  {name}  {card.title}")
        return 0
    try:
        root: Path = args.root
        if args.action == "add":
            for path in add(root, args.roles):
                print(f"created {path}")
            return 0
        if args.action == "check":
            config = load_config(root / CONFIG_FILE)
            found = problems(root, config)
            for warning in warnings(root, config):
                print(f"warning: {warning}")
            for problem in found:
                print(f"problem: {problem}")
            print(f"{len(found)} problem(s) found" if found else "council is current")
            return 1 if found else 0
        posting = args.action == "report" and args.post
        if posting and args.rules == "worktree":
            raise CouncilError("--rules worktree is a preview and cannot be posted")
        if posting:  # by the default branch's rules as GitHub names its tip: no file here
            from devloop.council_status import cli

            if args.report is not None and args.require_proof and _read(args) is None:
                return 2  # refused before anything is read from GitHub or posted
            return cli(args, root)
        if args.rules == "worktree":
            config = load_config(root / CONFIG_FILE)
            label = config.council.roles_dir
            cards = load_cards(root / label, label)
            ruled, below = [PREVIEW], ""
        if args.action == "report" and args.report is None:
            print("devloop council report: --report is needed unless --post", file=sys.stderr)
            return 2
        if args.rules == "base":
            rules = rules_at(root, args.base)
            config, cards, ruled, below = rules.config, rules.cards, [rules.source], rules.below
        head = "HEAD"
        if args.action == "report":  # the commit judged, resolved to the report's full form
            head = git(
                root,
                "rev-parse",
                "--verify",
                "--end-of-options",  # a head is a revision, never an option of git's
                f"{args.head or 'HEAD'}^{{commit}}",
            ).strip()
        merge: str | None = None
        if args.paths is not None:
            own = paths = _given(root, args.paths)
            listed = f"Files: {len(paths)} path(s) given with --paths."
        else:
            own, paths = project_paths(_changed(root, args.base, head), below)
            shown = "HEAD" if args.action == "plan" else head[:12]
            listed = (
                f"Files: {len(paths)} path(s) from git diff {args.base}...{shown}, "
                "a moved file counted at both paths."
            )
            merge = git(root, "merge-base", "--end-of-options", args.base, head).strip()
            whose = "this change's" if args.action == "report" else "the report's `base`"
            listed += f"\nMerge base: {merge} ({whose})"
    except (
        ConfigError,
        CouncilError,
        OSError,
        ReviewError,
        UnicodeDecodeError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"devloop council: {error}", file=sys.stderr)
        return 2
    if args.rules == "base" and any(_is_rule(p, _roles_folder(config)) for p in own):
        ruled.append(EDITS_RULES)
    chosen = plan(cards, paths, pr_tier(paths, config.tiers))
    if args.action == "report":
        print("\n".join([listed, *ruled]))
        return _report(args, head, chosen, config.council.require_status, merge)
    budget = config.council.max_reviewers.get(chosen.tier)
    print(
        f"Tier {chosen.tier}: {len(chosen.reviewers)} reviewer(s), "
        + (f"budget {budget}" if budget is not None else "no budget set")
    )
    titles = {card.name: card.title for card in chosen.roles}
    for reviewer, names in chosen.reviewers.items():
        print(f"- {reviewer}: " + ", ".join(f"{n} ({titles[n]})" for n in names))
    print("\n".join([listed, *ruled]))
    return 0
