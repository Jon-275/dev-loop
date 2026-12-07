"""``[gate]``: the one merge status, its two lanes and what the strict lane needs."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.review import BUILT_IN_REVIEWERS, Reviewer
from devloop.config.values import ConfigError, _bool, _pos_int, _str, _strs
from devloop.full_run import CONTEXT as FULL_CHECKS

#: What a file under ``docs/`` may end with to be a document for the merge gate.
GATE_DOCUMENTS = ("md", "svg", "png", "jpg", "jpeg", "gif", "webp")
#: Front pages at the root that are documents for the merge gate.
GATE_FRONT_PAGES = ("README.md", "CONTRIBUTING.md", "SUPPORT.md", "CODE_OF_CONDUCT.md")


def gate_light(changelog_dir: str = "changes") -> tuple[str, ...]:
    """Return the gate's default documents: docs, changelog fragments and the front pages."""
    docs = tuple(f"docs/**/*.{kind}" for kind in GATE_DOCUMENTS)
    return (*docs, f"{changelog_dir}/*.md", *GATE_FRONT_PAGES)


#: The name of base.yml's job: its check run is named ``<caller job> / <this>``.
BASE_JOB = "Base check run"


@dataclass(frozen=True)
class GateCheck:
    """One check run the merge gate needs: its name, and the id of the app that makes it.

    With ``workflow`` and ``title`` set, the check is bound: only a run of that workflow
    file on the default branch, started by ``pull_request_target`` and whose ``run-name``
    is ``"<title> #<pull request number>"``, counts, and any other check run of the name
    fails the gate (decision 0032).
    """

    name: str
    app: int
    workflow: str = ""
    title: str = ""

    @property
    def base_job(self) -> bool:
        """Return whether this is base.yml's job: the last `` / `` part of its name is it."""
        return self.name.rsplit(" / ", 1)[-1] == BASE_JOB


@dataclass(frozen=True)
class Gate:
    """``[gate]``: the one merge status, its two lanes and the reviews the strict lane needs.

    In ``light`` and ``control`` globs ``*`` stays inside one folder and ``**`` crosses
    folders. ``control`` adds to the built-in control files; it cannot remove one.
    """

    context: str = "Merge gate"
    light: tuple[str, ...] = gate_light()
    control: tuple[str, ...] = ()
    statuses: tuple[str, ...] = ("Review labels",)
    checks: tuple[GateCheck, ...] = ()
    light_blocks: tuple[str, ...] = ("Review labels",)
    trusted_bots: tuple[str, ...] = ("dependabot[bot]",)
    max_light_files: int = 100
    #: The workflow file (on the default branch) that runs full checks; empty: none.
    full_workflow: str = ""
    #: Both lanes also need this pull request's ``Base check`` to stand for the base the
    #: gate reads, and the base job in ``checks`` to have passed (decision 0033).
    base_check: bool = False


_GATE_KEYS = {
    "context",
    "light",
    "control",
    "statuses",
    "checks",
    "light_blocks",
    "trusted_bots",
    "max_light_files",
    "full_workflow",
    "base_check",
}
_WORKFLOW_FILE = re.compile(r"[A-Za-z0-9._-]{1,100}\.ya?ml")
#: The keys of a ``gate.checks`` entry: a check, or a check bound to its workflow.
_CHECK_KEYS = ({"name", "app"}, {"name", "app", "workflow", "title"})


def _globs(table: Mapping[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Return the gate's path globs at ``key``: each a relative path inside the project."""
    values = _strs(table, f"gate.{key}", key, default)
    for value in values:
        if value.startswith("/") or "\\" in value or ".." in value.split("/"):
            raise ConfigError(f"gate.{key}: {value!r} must be a relative path inside the project")
    return values


def _gate_checks(value: object) -> tuple[GateCheck, ...]:
    """Validate ``gate.checks``: ``{ name, app }`` or ``{ name, app, workflow, title }`` tables.

    ``app`` is an app's id, ``workflow`` a file in ``.github/workflows`` and ``title`` the
    one-line start of that workflow's ``run-name``.
    """
    where = "gate.checks"
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list of {{ name, app }} tables")
    checks = []
    for i, item in enumerate(value):
        if not isinstance(item, dict) or set(item) not in _CHECK_KEYS:
            raise ConfigError(
                f"{where}[{i}] must have exactly name and app, or name, app, workflow and title"
            )
        name = _str(item, f"{where}[{i}].name", "name", "")
        app = _pos_int(item["app"], f"{where}[{i}].app")
        workflow = title = ""
        if "workflow" in item:
            workflow = item["workflow"]
            if not isinstance(workflow, str) or not _WORKFLOW_FILE.fullmatch(workflow):
                raise ConfigError(
                    f"{where}[{i}].workflow must be a workflow file name in .github/workflows"
                )
            title = _str(item, f"{where}[{i}].title", "title", "")
            if not title.isprintable() or len(title) > 100:
                raise ConfigError(f"{where}[{i}].title must be one line of at most 100 characters")
        checks.append(GateCheck(name, app, workflow, title))
    return tuple(checks)


def _base_check(table: Mapping[str, Any], checks: tuple[GateCheck, ...], read: list[str]) -> bool:
    """Validate ``gate.base_check``: off, or on with the base job bound in ``gate.checks``.

    The bare status is never gated on alone: a run that never started leaves what stood
    (devloop.base_check). So, on, the base job is needed once, bound to its caller
    (``workflow`` and ``title``): only then are a newer run still waiting and another pull
    request's run on the same head told apart from this one's. ``Base check`` is not
    also read as a plain status (``read``: the statuses and light blocks), which would
    take another pull request's status on the same head for this one's, nor named as a
    check, whose result its own would overwrite.
    """
    on = _bool(table.get("base_check", False), "gate.base_check")
    if not on:
        return False
    jobs = [check for check in checks if check.base_job]
    if len(jobs) != 1:
        raise ConfigError(
            f"gate.base_check needs the base job in gate.checks exactly once, such as "
            f'{{ name = "base / {BASE_JOB}", app = 15368, workflow = "base-trusted.yml", '
            f'title = "Base status" }}; found {len(jobs)}'
        )
    if not jobs[0].workflow:
        raise ConfigError(
            "gate.base_check needs the base job bound to its caller: add workflow and title, "
            'such as workflow = "base-trusted.yml", title = "Base status" (docs/gate.md)'
        )
    if "base check" in {name.casefold() for name in [*read, *(c.name for c in checks)]}:
        raise ConfigError(
            "gate.base_check reads Base check for this pull request itself: remove it from "
            "gate.statuses, gate.light_blocks and gate.checks"
        )
    return True


#: Statuses other devloop jobs post, whatever the configuration.
OTHER_STATUSES = ("Review labels", "Council review", "Base check", FULL_CHECKS)


def _gate(
    table: Mapping[str, Any],
    changelog_dir: str,
    wait_for: tuple[str, ...],
    reviewers: Mapping[str, Reviewer],
) -> Gate:
    """Validate ``[gate]``.

    ``light`` defaults to the documents with the configured changelog folder, and
    ``statuses`` to the reviews ``labels.wait_for`` names plus ``Review labels``. The
    strict lane must need something, every signal has its own name, and the gate never
    waits for its own status. Its status has a name no other devloop job posts (the
    labels check, the council, a reviewer or a ``labels.wait_for`` status): that job
    would write its own result under the gate's name. With ``full_workflow`` set, the
    gate starts the full run itself, so neither it nor ``labels.wait_for`` may wait for a
    Full checks status.
    """
    d = Gate()
    context = _str(table, "gate.context", "context", d.context)
    if not context.isprintable() or len(context) > 100:
        raise ConfigError("gate.context must be one line of at most 100 characters")
    derived = tuple(dict.fromkeys((*wait_for, *d.statuses)))
    statuses = _strs(table, "gate.statuses", "statuses", derived)
    checks = _gate_checks(table.get("checks", []))
    light_blocks = _strs(table, "gate.light_blocks", "light_blocks", d.light_blocks)
    needed = [*statuses, *(check.name for check in checks)]
    if not needed:
        raise ConfigError("gate.statuses and gate.checks are both empty: the strict lane needs one")
    if len(set(needed)) != len(needed):
        raise ConfigError("gate.statuses and gate.checks name a status or a check twice")
    if context in (*needed, *light_blocks):
        raise ConfigError(f"gate.context {context!r}: the gate cannot wait for its own status")
    reviews = [f"{name.capitalize()} review" for name in (*BUILT_IN_REVIEWERS, *reviewers)]
    if context.casefold() in {name.casefold() for name in (*OTHER_STATUSES, *wait_for, *reviews)}:
        raise ConfigError(f"gate.context {context!r} is a status another devloop job posts")
    full_workflow = table.get("full_workflow", d.full_workflow)
    if not isinstance(full_workflow, str) or (
        full_workflow and not _WORKFLOW_FILE.fullmatch(full_workflow)
    ):
        raise ConfigError(
            "gate.full_workflow must be a workflow file name in .github/workflows, such as "
            "pr-full-checks.yml"
        )
    # The gate starts the full run only once everything else it needs has passed, so a
    # Full checks status or check among those would be waited for and never started; so
    # would one in labels.wait_for, which keeps Review labels pending until it ends.
    if full_workflow and FULL_CHECKS.casefold() in {
        name.casefold() for name in (*needed, *wait_for)
    }:
        raise ConfigError(
            f"gate.statuses, gate.checks and labels.wait_for may not name {FULL_CHECKS!r} "
            "with gate.full_workflow set: the gate starts that run itself and would wait for it"
        )
    return Gate(
        context=context,
        light=_globs(table, "light", gate_light(changelog_dir)),
        control=_globs(table, "control", d.control),
        statuses=statuses,
        checks=checks,
        light_blocks=light_blocks,
        trusted_bots=_strs(table, "gate.trusted_bots", "trusted_bots", d.trusted_bots),
        max_light_files=_pos_int(
            table.get("max_light_files", d.max_light_files), "gate.max_light_files"
        ),
        full_workflow=full_workflow,
        base_check=_base_check(table, checks, [*statuses, *light_blocks]),
    )
