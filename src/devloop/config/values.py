"""The error, the file's name and the value checks every section shares."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

CONFIG_FILE = "devloop.toml"


class ConfigError(ValueError):
    """Raised when ``devloop.toml`` is missing, malformed or holds an invalid value."""


def _table(data: Mapping[str, Any], name: str, keys: set[str] | None) -> dict[str, Any]:
    """Return section ``name`` (empty if absent), rejecting keys outside ``keys``."""
    value = data.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    if keys is not None:
        for key in value:
            if key not in keys:
                raise ConfigError(f"unknown key {name}.{key} in {CONFIG_FILE}")
    return value


def _str(table: Mapping[str, Any], where: str, key: str, default: str) -> str:
    """Return the non-empty string at ``key``, or ``default`` when absent."""
    value = table.get(key, default)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} must be a non-empty string")
    return value


def _bool(value: object, where: str) -> bool:
    """Return ``value`` if it is true or false."""
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value


def _pos_int(value: object, where: str) -> int:
    """Return ``value`` if it is an integer greater than zero (booleans are not)."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{where} must be a positive integer")
    return value


def _non_negative_int(value: object, where: str) -> int:
    """Return ``value`` if it is an integer of zero or more (booleans are not)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"{where} must be an integer of zero or more")
    return value


def _strs_value(value: object, where: str) -> tuple[str, ...]:
    """Return ``value`` as a tuple if it is a list of non-empty strings."""
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f"{where} must be a list of non-empty strings")
    return tuple(value)


def _strs(
    table: Mapping[str, Any], where: str, key: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    """Return the list of strings at ``key``, or ``default`` when absent."""
    if key not in table:
        return default
    return _strs_value(table[key], where)


def _non_empty(
    table: Mapping[str, Any], where: str, key: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    """Return the list of strings at ``key`` (``default`` when absent); it may not be empty."""
    values = _strs(table, where, key, default)
    if not values:
        raise ConfigError(f"{where} must name at least one pattern")
    return values


def _rel_path(value: str, where: str) -> str:
    """Require ``value`` to be a relative POSIX path that stays inside the project."""
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ConfigError(f"{where}: {value!r} must be a relative path inside the project")
    return path.as_posix()


def _optional_path(table: Mapping[str, Any], where: str, key: str) -> str:
    """Return the relative path at ``key``, or ``""`` when absent."""
    return _rel_path(_str(table, where, key, "-"), where) if key in table else ""
