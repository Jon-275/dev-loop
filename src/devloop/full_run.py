"""The name that ties a full run to what it tested: a pull request, its head, its merge tree.

A full run is started with ``workflow_dispatch`` on the default branch, so GitHub's own
fields do not say which pull request it tested. The caller workflow's ``run-name`` does,
in exactly this form, and the merge gate reads it back (:func:`parse`) to know whether a
run belongs to the head and test-merge tree it is judging. ``tests/test_full_checks.py``
checks the workflow's ``run-name`` against :data:`RUN_NAME`.
"""

from __future__ import annotations

import re

#: The caller workflow's ``run-name``, with GitHub's expressions for the three inputs.
RUN_NAME = "Full checks: PR ${{ inputs.pr }} at ${{ inputs.head }} tree ${{ inputs.tree }}"
#: What a run's ``display_title`` must be, whole, to count.
TITLE = re.compile(r"Full checks: PR ([1-9][0-9]{0,9}) at ([0-9a-f]{40}) tree ([0-9a-f]{40})")
#: The commit status the full run posts on the head, for people; the gate never trusts it.
CONTEXT = "Full checks"


def title(pr: int, head: str, tree: str) -> str:
    """Return the run name a full run of ``pr`` at ``head`` with test-merge ``tree`` has."""
    return f"Full checks: PR {pr} at {head} tree {tree}"


def parse(display_title: str) -> tuple[int, str, str] | None:
    """Return (pull request, head, tree) named by a run's title, or ``None`` if not one."""
    found = TITLE.fullmatch(display_title)
    if found is None:
        return None
    return int(found.group(1)), found.group(2), found.group(3)
