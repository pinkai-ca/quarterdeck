"""Digest and stage an owned tree of program files in its installed layout."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile

from .post_dir import _rename_noreplace


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
FOLDER_MODES = (0o500, 0o700)  # a bundle's own folders: read-only as published, or writable as staged; nothing else


@contextmanager
def _directory(path, parent=None, *, private=True, modes=(0o700,)):
    fd = os.open(path, DIRECTORY, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or private and stat.S_IMODE(info.st_mode) not in modes:
            raise ValueError('bundle directories must belong to this user and have mode '
                             + ' or '.join(f'{mode:04o}' for mode in modes))
        yield fd, info
    finally:
        os.close(fd)


def _unchanged(before, after):
    if not os.path.samestat(before, after) or before.st_ctime_ns != after.st_ctime_ns:
        raise ValueError('bundle changed while it was read')


def _file(fd, name, before, mode, destination):
    with os.fdopen(os.open(name, FILE, dir_fd=fd), 'rb') as stream:
        _unchanged(before, os.fstat(stream.fileno()))
        value = hashlib.file_digest(stream, 'sha256').digest()
        if destination is not None:
            stream.seek(0)
            with destination.open('xb') as output:
                shutil.copyfileobj(stream, output)
                os.fchmod(output.fileno(), mode)
        _unchanged(before, os.fstat(stream.fileno()))
    return value


def _walk(fd, relative, entry, digest, destination):
    found = False
    for name in sorted(os.listdir(fd), key=os.fsencode):
        path = relative / name
        target = destination / name if destination is not None else None
        before = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(before.st_mode):
            digest.update(b'd\0' + os.fsencode(path) + b'\0')
            with _directory(name, fd, modes=FOLDER_MODES) as (child, opened):
                _unchanged(before, opened)
                if target is not None:
                    target.mkdir(mode=0o700)
                found |= _walk(child, path, entry, digest, target)
        else:
            mode = stat.S_IMODE(before.st_mode)
            if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or mode not in (0o400, 0o500):
                raise ValueError('bundle files must be owned regular files with mode 0400 or 0500')
            if path == entry:
                if mode != 0o500:
                    raise ValueError('bundle entry point must be executable')
                found = True
            digest.update(b'f\0' + os.fsencode(path) + b'\0' + bytes([mode >> 6]))
            digest.update(_file(fd, name, before, mode, target))
        _unchanged(before, os.stat(name, dir_fd=fd, follow_symlinks=False))
    return found


def bundle_digest(root: Path, entry: Path, *, destination: Path | None = None) -> str:
    """Hash the entry point and the ordered relative paths, entry kinds, modes and file contents."""
    entry = Path(entry)
    digest = hashlib.sha256(b'quarterdeck-program-bundle-v1\0' + os.fsencode(entry) + b'\0')
    with _directory(root.parent.parent, private=False) as (runtime, _):
        with _directory(root.parent.name, runtime) as (programs, parent):  # runtime/programs: exactly 0700
            with _directory(root.name, programs, modes=FOLDER_MODES) as (fd, opened):
                if not _walk(fd, Path(), entry, digest, destination):
                    raise ValueError('bundle entry point is missing')
                _unchanged(opened, root.lstat())
            _unchanged(parent, root.parent.lstat())
    return digest.hexdigest()


def stage(source: Path, destination: Path, entry: Path, wanted: str) -> None:
    """Publish one complete verified tree, or reuse the same verified destination on retry."""
    parent = destination.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _directory(parent) as (fd, _):
        if os.path.lexists(destination):
            if bundle_digest(source, entry) != wanted:
                raise ValueError('bundle SHA-256 does not match ship.toml')
        else:
            with tempfile.TemporaryDirectory(prefix='.bundle-', dir=parent) as temporary:
                staged = Path(temporary)
                if bundle_digest(source, entry, destination=staged) != wanted:
                    raise ValueError('bundle SHA-256 does not match ship.toml')
                try:
                    _rename_noreplace(staged.name, destination.name, fd, fd)
                except FileExistsError:
                    pass  # another stager may have published precisely the same declared copy
        if bundle_digest(destination, entry) != wanted:
            raise ValueError('staged bundle SHA-256 does not match ship.toml')
