"""``[verify]``: the project's own gates, which ``devloop verify`` runs before devloop's."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from devloop.config.values import ConfigError, _bool, _pos_int, _str

#: Seconds a gate may run before it is stopped and reported not judged.
GATE_TIMEOUT = 1800
_KEYS = {"name", "run", "slow", "timeout"}


@dataclass(frozen=True)
class VerifyCommand:
    """One gate: its name, the program and arguments it runs, and whether it is slow.

    ``run`` is an argument list, never shell text. ``devloop verify --quick`` skips a
    slow gate and says so.
    """

    name: str
    run: tuple[str, ...]
    slow: bool = False
    timeout: int = GATE_TIMEOUT


@dataclass(frozen=True)
class Verify:
    """``[verify]``: the project's gates, in the order they run."""

    commands: tuple[VerifyCommand, ...] = ()


def _command(item: object, where: str) -> VerifyCommand:
    """Validate one ``{ name, run, slow, timeout }`` table of ``verify.commands``."""
    if not isinstance(item, dict) or not {"name", "run"} <= set(item) or set(item) - _KEYS:
        raise ConfigError(f"{where} must have name and run, and may have slow and timeout")
    run = item["run"]
    if not isinstance(run, list) or not run or not all(isinstance(a, str) and a for a in run):
        raise ConfigError(f"{where}.run must be a non-empty list of non-empty strings")
    return VerifyCommand(
        name=_str(item, f"{where}.name", "name", ""),
        run=tuple(run),
        slow=_bool(item.get("slow", False), f"{where}.slow"),
        timeout=_pos_int(item.get("timeout", GATE_TIMEOUT), f"{where}.timeout"),
    )


def _verify(table: Mapping[str, Any]) -> Verify:
    """Validate ``[verify]``: a list of gates, each named once."""
    value = table.get("commands", [])
    if not isinstance(value, list):
        raise ConfigError("verify.commands must be a list of { name, run } tables")
    commands = tuple(_command(item, f"verify.commands[{i}]") for i, item in enumerate(value))
    names = [c.name for c in commands]
    for name in names:
        if names.count(name) > 1:
            raise ConfigError(f"verify.commands: the name {name!r} is used more than once")
    return Verify(commands)
