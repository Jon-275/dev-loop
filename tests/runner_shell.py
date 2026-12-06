"""Run a workflow step's ``run`` text the way GitHub's Linux runner runs it.

GitHub picks a step's shell from the step's ``shell:`` key, else the job's
``defaults.run.shell``, else the workflow's (for a reusable workflow, its own file's;
a caller cannot change it). With none set, the runner runs ``bash -e {0}``: no
``pipefail`` and no ``-u``, so a pipe that hides a failure fails open there.
``shell: bash`` runs ``bash --noprofile --norc -eo pipefail {0}`` and ``shell: sh``
runs ``sh -e {0}``. Any other shell, or a custom one such as ``bash -euo pipefail {0}``,
is refused here rather than guessed.

``{0}`` is a file the runner writes; the tests pass the same text with ``-c``. Only
``$0`` and ``BASH_SOURCE`` differ, and no step reads them. Every runner here is
ubuntu-24.04 (bash 5.2); a local run on macOS may use bash 3.2, so CI's result counts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
#: What the runner runs for a step with no shell set anywhere.
UNSET = ("bash", "-e")
#: What the runner runs for each shell name a step, job or workflow may set.
SHELLS = {
    "bash": ("bash", "--noprofile", "--norc", "-eo", "pipefail"),
    "sh": ("sh", "-e"),
}


def _default(block: dict[str, Any], key: str = "shell") -> str | None:
    """Return the ``defaults.run.<key>`` of a job or workflow, or None."""
    value: str | None = ((block.get("defaults") or {}).get("run") or {}).get(key)
    return value


def working_directory_of(
    flow: dict[str, Any], job: dict[str, Any], step: dict[str, Any]
) -> str | None:
    """Return the folder the runner runs ``step`` in: the step's, the job's, the workflow's.

    None when none of the three sets ``working-directory``: the workspace itself.
    """
    key = "working-directory"
    found: str | None = step.get(key) or _default(job, key) or _default(flow, key)
    return found


def shell_of(flow: dict[str, Any], job: dict[str, Any], step: dict[str, Any]) -> tuple[str, ...]:
    """Return the shell the runner uses for ``step``: the step's, the job's, the workflow's.

    Raise ValueError for a shell this module does not know, naming it, so a new one is
    added from GitHub's table and never mapped to a guess.
    """
    name = step.get("shell") or _default(job) or _default(flow)
    if name is None:
        return UNSET
    if name not in SHELLS:
        kind = "a custom shell" if "{0}" in str(name) else "a shell"
        raise ValueError(f"{kind} the tests do not know: {name!r}; add it from GitHub's table")
    return SHELLS[name]


def find_step(
    workflow: str, job: str, step: str, root: Path = WORKFLOWS
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Return the workflow, the job and the one step of ``job`` whose name or id is ``step``.

    Raise LookupError when no step, or more than one, is called that.
    """
    flow: dict[str, Any] = yaml.safe_load((root / workflow).read_text(encoding="utf-8"))
    block: dict[str, Any] = flow["jobs"][job]
    found = [s for s in block.get("steps", []) if step in (s.get("name"), s.get("id"))]
    if len(found) != 1:
        raise LookupError(f"{workflow}: {job}: {len(found)} steps called {step!r}, not one")
    return flow, block, found[0]


def runner_argv(
    workflow: str,
    job: str,
    step: str,
    script: str | None = None,
    *,
    working_directory: str | None = None,
    root: Path = WORKFLOWS,
) -> list[str]:
    """Return the command GitHub's Linux runner uses to run this step, with its text.

    ``script`` replaces the step's own ``run`` text, so a test that changes the text
    shows it at the call. It may not hold a ``set -`` line, anywhere, that the step does
    not hold: that would give the test a flag the runner does not use. A step that runs
    in a ``working-directory`` (its own, or the job's or workflow's default) must be
    named with ``working_directory``, so the test says which folder stands for it.
    Raise ValueError, or LookupError for a missing step.
    """
    flow, block, found = find_step(workflow, job, step, root)
    run = str(found["run"])
    text = run if script is None else script
    held = {line.strip() for line in run.splitlines()}
    for line in text.splitlines():
        if line.strip().startswith("set -") and line.strip() not in held:
            raise ValueError(
                f"{workflow}: {step}: the test adds {line.strip()!r}, which the step lacks"
            )
    folder = working_directory_of(flow, block, found)
    if folder != working_directory:
        raise ValueError(
            f"{workflow}: {step}: runs in {folder!r}, the test says {working_directory!r}"
        )
    return [*shell_of(flow, block, found), "-c", text]
