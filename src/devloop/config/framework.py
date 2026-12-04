"""``[framework]``: the devloop version a project is pinned to."""

from __future__ import annotations

import re
from dataclasses import dataclass

from devloop import __version__
from devloop.config.values import CONFIG_FILE, ConfigError

#: ``framework.version`` as it is written: a minor version, two numbers such as ``0.13``.
MINOR_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
#: The most characters of a malformed ``framework.version`` that an error shows.
_SHOWN = 40


@dataclass(frozen=True)
class Framework:
    """``[framework]``: the framework version the project's templates are pinned to.

    The version is two numbers, ``X.Y``, checked whenever one is made, from the file or
    in code, so no command ever runs on another form.
    """

    version: str

    def __post_init__(self) -> None:
        """Refuse a version that is not two numbers, shown escaped and cut.

        Raises:
            ConfigError: the version is not ``X.Y`` in the digits 0-9, with no leading zero.

        """
        if MINOR_VERSION.fullmatch(self.version):
            return
        shown = repr(self.version[:_SHOWN])
        if len(self.version) > _SHOWN:
            shown += f" (the first {_SHOWN} of {len(self.version)} characters)"
        installed = ".".join(__version__.split(".")[:2])
        raise ConfigError(
            f"{CONFIG_FILE}: framework.version is {shown}; write the first two numbers of a "
            f'devloop version, such as "{installed}"'
        )
