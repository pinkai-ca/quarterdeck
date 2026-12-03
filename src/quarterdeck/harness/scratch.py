"""Seat-local scratch for new Claude conversations and its detailed status reading."""

from __future__ import annotations

from dataclasses import dataclass, replace
import errno
from itertools import count
import os
from pathlib import Path
import stat
from uuid import UUID, uuid4

from .. import seat_home
from ..ship import ShipError


VARIABLE = 'CLAUDE_CODE_TMPDIR'
ROOT = 'ct'
BINDINGS = 'claude-scratch'
OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_ENTRIES = 4096
MAX_DEPTH = 12
SPACE_ERRNOS = {errno.ENOSPC, errno.EDQUOT}


def _launch_error(name, error):
    reason = 'storage exhausted' if getattr(error, 'errno', None) in SPACE_ERRNOS else 'unavailable'
    return ShipError(f'{name}: Claude scratch {reason}; nothing was started')


@dataclass(frozen=True)
class Binding:
    seat: Path
    registry: Path
    session: UUID
    fresh: bool

    @property
    def folder(self) -> Path:
        return self.seat / ROOT / self.session.hex

    @property
    def marker(self) -> Path:
        return self.registry / self.session.hex

    def apply(self, launch):
        argv = launch.argv
        if self.fresh:
            argv = (argv[0], '--session-id', str(self.session), *argv[1:])
        return replace(launch, argv=argv, env={**launch.env, VARIABLE: str(self.folder)})

    def prepare(self, name):
        try:
            seat_home.owner_only(self.folder.parent)
            seat_home.owner_only(self.folder)
            if self.fresh:
                seat_home.owner_only(self.registry)
                fd = os.open(self.marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                os.close(fd)
        except (OSError, ShipError) as error:
            raise _launch_error(name, error) from None


def choose(seat, resume_id):
    """Bind scratch to the native identity before launch. Missing evidence on a legacy resume keeps native defaults."""
    if seat.harness.name != 'claude' or seat.spec.role == 'hand':
        return None
    registry = seat.trusted / BINDINGS
    if resume_id is None:
        return Binding(seat.folder, registry, uuid4(), True)
    try:
        session = UUID(resume_id)
    except ValueError:
        return None  # the adapter may know an earlier record whose id was not a native UUID
    binding = Binding(seat.folder, registry, session, False)
    try:
        fd = os.open(registry, OPEN_DIR)
        try:
            entry = os.stat(binding.marker.name, dir_fd=fd, follow_symlinks=False)
        finally:
            os.close(fd)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _launch_error(seat.name, error) from None
    if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.getuid() or entry.st_size:
        raise ShipError(f'{seat.name}: Claude scratch binding unreadable; nothing was started')
    return binding


@dataclass(frozen=True)
class Reading:
    bytes: int | None
    issue: str | None = None

    def issue_text(self) -> str | None:
        return f'Claude scratch: {self.issue}' if self.issue else None

    def text(self):
        size = 'size unknown' if self.bytes is None else f'{self.bytes} bytes'
        return f'Claude scratch: {size}' + (f' · {self.issue}' if self.issue else '')


class Incomplete(Exception):
    """The bounded size reading could not finish."""


def _allocated(fd, root_device, seen, entries, depth):
    with os.scandir(fd) as children:
        total = 0
        for entry in children:
            if next(entries) >= MAX_ENTRIES:
                raise Incomplete
            info = entry.stat(follow_symlinks=False)
            key = (info.st_dev, info.st_ino)
            if info.st_dev != root_device:
                raise Incomplete
            if key in seen:
                continue
            seen.add(key)
            total += info.st_blocks * 512
            if stat.S_ISDIR(info.st_mode):
                if depth >= MAX_DEPTH:
                    raise Incomplete
                child = os.open(entry.name, OPEN_DIR, dir_fd=fd)
                try:
                    opened = os.fstat(child)
                    if (opened.st_dev, opened.st_ino) != key:
                        raise Incomplete
                    total += _allocated(child, root_device, seen, entries, depth + 1)
                finally:
                    os.close(child)
    return total


def reading(seat_folder):
    """Read allocated bytes and current filesystem exhaustion without opening spill contents."""
    try:
        fd = os.open(seat_folder / ROOT, OPEN_DIR)
    except FileNotFoundError:
        return None
    except OSError:
        return Reading(None, 'scratch unreadable')
    try:
        root = os.fstat(fd)
        if root.st_uid != os.getuid() or stat.S_IMODE(root.st_mode) != seat_home.MODE:
            return Reading(None, 'scratch unreadable')
        try:
            available = os.fstatvfs(fd)
            full = available.f_bavail == 0 or (available.f_files > 0 and available.f_favail == 0)
            issue = 'scratch filesystem exhausted' if full else None
        except OSError:
            issue = 'scratch filesystem availability unknown'
        try:
            size = root.st_blocks * 512 + _allocated(fd, root.st_dev, {(root.st_dev, root.st_ino)}, count(), 0)
        except (OSError, Incomplete):
            return Reading(None, issue or 'scratch size unavailable')
        return Reading(size, issue)
    finally:
        os.close(fd)
