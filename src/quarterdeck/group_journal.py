"""A group journal read for its terminal marker: one bounded regular file, reached without following a link.

Every folder from the root down is opened without following a link, and the file itself too. The file must be a
regular file with one name, and its descriptor, its name and its folder must stay the same identity before and after
the read. The read stops at its bound, and a file that is or grows larger than the bound is refused. Every refusal
is a ShipError or an OSError, which the caller reads as unknown evidence. Group journals are published whole by
rename, so the reader takes no lock and writes nothing.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .ship import ShipError


def _parent(path: Path) -> int:
    """Open the existing directory chain without following links."""
    path = path.absolute()
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for name in path.parent.parts[1:]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _bounded(descriptor: int, max_bytes: int) -> bytes:
    if os.fstat(descriptor).st_size > max_bytes:
        raise ShipError('group journal exceeds its read limit')
    pieces = []
    size = 0
    while size < max_bytes:
        piece = os.read(descriptor, min(65536, max_bytes - size))
        if not piece:
            break
        pieces.append(piece)
        size += len(piece)
    if os.fstat(descriptor).st_size > max_bytes:
        raise ShipError('group journal exceeds its read limit')
    return b''.join(pieces)


def read(path: Path, *, max_bytes: int) -> bytes:
    """The journal's bytes, read through one checked descriptor and capped at ``max_bytes``."""
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('read limit must be a nonnegative integer')
    parent = _parent(path)
    descriptor = None
    try:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise ShipError('group journal is not a single regular file')

        def verify():
            current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            named_parent = path.parent.stat(follow_symlinks=False)
            held_parent = os.fstat(parent)
            if ((current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino)
                    or not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                    or (named_parent.st_dev, named_parent.st_ino) != (held_parent.st_dev, held_parent.st_ino)):
                raise ShipError('group journal identity changed')

        verify()
        raw = _bounded(descriptor, max_bytes)
        verify()
        return raw
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(parent)
