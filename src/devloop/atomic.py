"""Replace a file whole, so an interrupted or failed write leaves its old bytes.

Standard library only, and nothing from devloop, so every layer can use it.
"""

from __future__ import annotations

import contextlib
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


class NotFlushed(OSError):
    """The new bytes are in place, but their folder could not be flushed to disk.

    The file is whole and holds the new bytes; only its survival of a power loss is not
    proved. ``filename`` is the file written.
    """

    def __str__(self) -> str:
        """Say what was written and what was not proved."""
        return (
            f"{self.filename} was written, but its folder could not be flushed to disk "
            f"({self.strerror}); it may not survive a power loss"
        )


def replace_file(
    path: Path, data: str | bytes, *, mode: int | None = None, follow_links: bool = True
) -> None:
    """Replace ``path`` with ``data`` (``str`` as UTF-8) so it is never seen part-written.

    The bytes go to a temp file in the target's own folder, are flushed to disk, and the
    temp file is renamed over the target; then the folder is flushed. So:

    - after any interrupt, kill or write error, the file holds its old bytes or its new
      ones, never a prefix;
    - the file has its final mode the moment it has its name: ``mode`` when given, else
      the existing file's permission bits, else what ``Path.write_text`` would give;
    - the temp name is never written through a link, and a failed write leaves no temp;
    - with ``follow_links`` (the default, as ``write_text``), a link at ``path`` is
      written through to the file it names, a link loop raises, and a file the user may
      not write is refused; without it, a link at ``path`` is itself replaced and the file
      it names is never touched (as a rename over ``path`` does).

    Raises:
        NotFlushed: the new bytes are in place, but the folder flush failed.
        OSError: nothing was written.

    """
    if follow_links:
        real = os.path.realpath(path)
        try:
            info = os.stat(real)  # a link loop raises here (ELOOP), before anything is written
        except FileNotFoundError:
            info = None
        if info is not None and not os.access(real, os.W_OK):
            raise PermissionError(errno.EACCES, "the file is not writable", str(path))
    else:
        real = os.path.abspath(path)
        try:
            info = os.lstat(real)
        except FileNotFoundError:
            info = None
    final = mode
    if final is None and info is not None and stat.S_ISREG(info.st_mode):
        final = info.st_mode
    folder, name = os.path.split(real)
    temp = os.path.join(folder, _temp_name(name))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    handle, out = -1, None  # -1: this call has not created the temp name
    try:
        handle = os.open(temp, flags, 0o666 if final is None else 0o600)
        out = os.fdopen(handle, "wb")
        with out:
            if final is not None:
                os.fchmod(out.fileno(), stat.S_IMODE(final))
            out.write(data.encode("utf-8") if isinstance(data, str) else data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, real)
    except BaseException:
        if handle >= 0:  # never remove a name this call did not create
            if out is None:
                with contextlib.suppress(OSError):
                    os.close(handle)
            Path(temp).unlink(missing_ok=True)
        raise
    try:
        _sync_folder(folder)
    except OSError as error:
        raise NotFlushed(error.errno, error.strerror, real) from error
