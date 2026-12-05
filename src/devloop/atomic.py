"""Replace a file whole, so an interrupted or failed write leaves its old bytes.

Standard library only, and nothing from devloop, so every layer can use it.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from pathlib import Path

_NAME_BYTES = 64  # of the target's name kept in the temp name, so it stays under 255 bytes


def _temp_name(name: str) -> str:
    """Return a fresh, random dot-named temp name in the form ``.<name>.<hex>.tmp``."""
    stem = name
    while len(os.fsencode(stem)) > _NAME_BYTES:
        stem = stem[:-1]
    return f".{stem}.{secrets.token_hex(8)}.tmp"


def _sync_folder(folder: str) -> None:
    """Flush ``folder`` to disk, so a name just made or replaced there stays."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def replace_file(path: Path, data: str | bytes, *, mode: int | None = None) -> None:
    """Replace ``path`` with ``data`` (``str`` as UTF-8) so it is never seen part-written.

    The bytes go to a temp file in the target's own folder, are flushed to disk, and the
    temp file is renamed over the target; then the folder is flushed. So:

    - after any interrupt, kill or write error, the file holds its old bytes or its new
      ones, never a prefix;
    - the file has its final mode the moment it has its name: ``mode`` when given, else
      the existing file's permission bits, else what ``Path.write_text`` would give;
    - a link at ``path`` is written through to the file it names, as ``write_text`` does;
      a link loop raises; the temp name is never written through a link;
    - an error before the rename removes the temp file and is raised.

    Raises:
        OSError: nothing was written, except when the final flush of the folder fails:
            then the new bytes are in place but may not survive a power loss.

    """
    real = os.path.realpath(path)
    if os.path.islink(real):
        raise OSError(errno.ELOOP, "too many levels of symbolic links", str(path))
    try:
        info = os.stat(real)
        final = mode if mode is not None or not stat.S_ISREG(info.st_mode) else info.st_mode
    except FileNotFoundError:
        final = mode
    folder, name = os.path.split(real)
    temp = os.path.join(folder, _temp_name(name))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    handle = os.open(temp, flags, 0o666 if final is None else 0o600)
    try:
        with os.fdopen(handle, "wb") as out:
            if final is not None:
                os.fchmod(out.fileno(), stat.S_IMODE(final))
            out.write(data.encode("utf-8") if isinstance(data, str) else data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, real)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    _sync_folder(folder)
