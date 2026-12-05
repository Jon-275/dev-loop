"""Replace a file whole, so an interrupted or failed write leaves its old bytes.

Standard library only, and nothing from devloop, so every layer can use it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from collections.abc import Sequence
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
    proved. ``filename`` is the file written, or a tuple of the files when there are several.
    """

    def __str__(self) -> str:
        """Say what was written and what was not proved."""
        if isinstance(self.filename, tuple) and len(self.filename) > 1:
            names = " and ".join(str(name) for name in self.filename)
            return (
                f"{names} were written, but their folder could not be flushed to disk "
                f"({self.strerror}); they may not survive a power loss"
            )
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
    replace_files([(path, data)], mode=mode, follow_links=follow_links)


def replace_files(
    items: Sequence[tuple[Path, str | bytes]],
    *,
    mode: int | None = None,
    follow_links: bool = True,
) -> None:
    """Replace each path with its data, as :func:`replace_file`, writing all before any rename.

    Every new file is written whole and flushed under its own temp name first; only then
    is each renamed over its target, in order, and then each distinct folder is flushed
    once. So a failure before the first rename leaves every target old and no temp of this
    call. A rename that fails between two renames leaves the files already renamed new
    and the rest old; their temps are removed and the error raised. A kill there leaves
    the same split, and the temps not yet renamed stay behind.

    The cleanup removes a temp name only while it still holds the file this call wrote,
    so a file someone else puts at a name a rename freed is kept. Limits: a kill leaves
    its temps (dot-named ``.tmp`` files, never swept); so does an interrupt raised in the
    one step between :func:`_stage` returning and its temp being recorded; and a file
    swapped in at a temp name between that check and the unlink is removed.

    Raises:
        NotFlushed: every new file is in place, but a folder flush failed; ``filename``
            names the files in the folders that could not be flushed.
        OSError: as above, nothing was written unless a rename after the first failed.

    """
    staged: list[tuple[str, str, tuple[int, int]]] = []
    renamed = 0
    try:
        for path, data in items:
            staged.append(_stage(path, data, mode, follow_links))
        for temp, real, _ in staged:
            os.replace(temp, real)
            renamed += 1
    except BaseException:
        for temp, _, written in staged[renamed:]:
            _remove_own(temp, written)
        raise
    folders: dict[str, list[str]] = {}
    for _, real, _ in staged:
        folders.setdefault(os.path.dirname(real), []).append(real)
    failed: OSError | None = None
    unflushed: list[str] = []
    for folder, reals in folders.items():
        try:
            _sync_folder(folder)
        except OSError as error:
            failed = failed or error
            unflushed.extend(reals)
    if failed is not None:
        names: str | tuple[str, ...] = unflushed[0] if len(unflushed) == 1 else tuple(unflushed)
        raise NotFlushed(failed.errno, failed.strerror, names) from failed


def _remove_own(temp: str, written: tuple[int, int]) -> None:
    """Remove ``temp`` only if it is still the file this call wrote (device and inode).

    A rename that returned before it was counted has freed the name, and someone else may
    have taken it since: that file is not this call's to remove.
    """
    try:
        info = os.lstat(temp)
    except FileNotFoundError:
        return
    if (info.st_dev, info.st_ino) == written:
        Path(temp).unlink(missing_ok=True)


def _stage(
    path: Path, data: str | bytes, mode: int | None, follow_links: bool
) -> tuple[str, str, tuple[int, int]]:
    """Write ``data`` to a new flushed temp beside ``path``.

    Return the temp, the real target, and the temp's (device, inode), which name the file
    written for as long as it exists.

    The temp has its final mode before any byte is written. On any error the temp this
    call created is removed, and a name it did not create is never removed.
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
            info = os.fstat(out.fileno())
    except BaseException:
        if handle >= 0:  # never remove a name this call did not create
            if out is None:
                with contextlib.suppress(OSError):
                    os.close(handle)
            Path(temp).unlink(missing_ok=True)
        raise
    return temp, real, (info.st_dev, info.st_ino)
