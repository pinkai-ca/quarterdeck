"""A host-free stand-in for the kernel's directory watch, for tests whose subject is what a watch's events mean to
their reader (post_index.DirectoryChanges and everything built on it), not the kernel's own inotify.

A test must never depend on how busy the machine is: a real watch needs one of the user's inotify instances, and a
busy machine may have none to give. `Watches.install` stands in for the C library post_index calls. Each instance is a
descriptor from a range no real one reaches. Each registration keeps its own handle on the directory and a snapshot of
its children. A read reports, as the kernel's queue does once its events are drained and coalesced into names, every
child added, replaced, written or removed since the last read: a move or write as IN_MOVED_TO, a removal as IN_DELETE.
It raises BlockingIOError when there is nothing new, and reports the watch removed (IN_IGNORED) once the directory
itself is gone. Every file the test changes is changed for real; only the kernel's queue is stood in for. A writer's
temporary name that is gone before the read is not reported (the readers here only explain names they see).

A child counts as changed when its inode, mode, links, size, times or, for a regular file, its bytes differ, so an
in-place rewrite that keeps the size and puts the time back is reported as the kernel would report it. The directory
itself moved (its own name or parent changed) reads as IN_MOVE_SELF. The stand-in's own listings, stats, opens and
reads use the os functions as they were when this module was imported: a test that counts the process's stats or
reads counts only what production does, never the stand-in's snapshots. post_index's other os calls still reach the
os module as it stands at each call, a test's own later patch included.

`refuse(stage, code)` makes the next instances ('instance') or registrations ('registration') fail with that errno
through post_index's own code, so the unavailable path is the real one, until `allow()`; `refused` counts them, and
`outstanding()` names the stand-in instances and registrations opened since the refusal and still open. `scarce_host` makes every other inotify
instance this process asks the real C library for fail with EMFILE, so no case can quietly depend on the host's.

`standin_watches` is the one fixture that installs both, for every file that shares watch helpers: a test that reaches
it through several fixtures or files still gets one stand-in and one shim, and every stand-in handle is closed at its
end. A file names it in its pytestmark; a fixture of its own that needs the Watches requests it by that name.
`host_proof(tmp_path)` asserts, inside a test, that the shim and the stand-in are what that test runs under."""
import ctypes
import errno
import hashlib
import itertools
import os
import stat
from types import SimpleNamespace

import pytest

from quarterdeck import post_index

IN_MOVED_TO = 0x00000080
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_IGNORED = 0x00008000
FIRST = 1 << 40  # disjoint from real descriptors

# The stand-in's own system calls, as they were at import: never a test's counter, never post_index's patched os.
_read, _close, _open, _fstat, _stat, _listdir, _readlink = (
    os.read, os.close, os.open, os.fstat, os.stat, os.listdir, os.readlink)


def _digest(directory, name):
    try:
        handle = _open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
    except OSError:
        return None  # gone, or not to be opened: its stat alone tells it apart
    try:
        digest = hashlib.blake2b(digest_size=16)
        while chunk := _read(handle, 1 << 16):
            digest.update(chunk)
        return digest.digest()
    finally:
        _close(handle)


def _children(directory):
    found = {}
    for name in _listdir(directory):
        try:
            info = _stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        content = _digest(directory, name) if stat.S_ISREG(info.st_mode) else None
        found[name] = (info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                       content)
    return found


def _place(directory):
    """Where the directory is now: its parent's identity and its own name."""
    path = _readlink(f'/proc/self/fd/{directory}')
    parent = _stat(os.path.dirname(path) or '/')
    return (parent.st_dev, parent.st_ino), os.path.basename(path)


class _System:
    """post_index's os: the real module at each lookup, but for the stand-in's read and close."""

    def __init__(self, watches):
        self.read, self.close = watches.read, watches.close

    def __getattr__(self, name):
        return getattr(os, name)


class Watches:
    def __init__(self):
        self.refusal = None  # (stage, errno) while refusing
        self.refused = 0
        self.before_refusal = frozenset()
        self.errno = 0
        self.serial = itertools.count(FIRST)
        self.instances = set()
        self.registered = {}  # instance -> [directory handle, snapshot, place]

    @classmethod
    def install(cls, monkeypatch):
        watches = cls()
        library = SimpleNamespace(inotify_init1=watches.instance, inotify_add_watch=watches.register)
        monkeypatch.setattr(post_index, 'ctypes', SimpleNamespace(CDLL=lambda *args, **kwargs: library,
                                                                  get_errno=lambda: watches.errno))
        monkeypatch.setattr(post_index, 'os', _System(watches))
        return watches

    def refuse(self, stage, code):
        self.refusal = stage, code
        self.before_refusal = frozenset(self.instances | self.registered.keys())

    def outstanding(self):
        """(instances, registrations) opened since the last refusal and not closed."""
        return self.instances - self.before_refusal, self.registered.keys() - self.before_refusal

    def allow(self):
        self.refusal = None

    def instance(self, flags):
        if self.refusal is not None and self.refusal[0] == 'instance':
            self.errno = self.refusal[1]
            self.refused += 1
            return -1
        descriptor = next(self.serial)
        self.instances.add(descriptor)
        return descriptor

    def register(self, descriptor, path, mask):
        if self.refusal is not None and self.refusal[0] == 'registration':
            self.errno = self.refusal[1]
            self.refused += 1
            return -1
        directory = _open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            snapshot, place = _children(directory), _place(directory)
        except BaseException:
            _close(directory)  # a snapshot that fails keeps no handle on the directory
            raise
        self.registered[descriptor] = [directory, snapshot, place]
        return 1

    def read(self, descriptor, size):
        if descriptor < FIRST:
            return _read(descriptor, size)
        entry = self.registered.get(descriptor)
        if entry is None:
            raise BlockingIOError(errno.EAGAIN, 'no events')
        directory, before, place = entry
        if _fstat(directory).st_nlink == 0:
            del self.registered[descriptor]
            _close(directory)
            return post_index.EVENT.pack(1, IN_DELETE_SELF | IN_IGNORED, 0, 0)
        moved = _place(directory)
        if moved != place:  # the kernel keeps the watch on the moved directory, and says it moved
            entry[2] = moved
            return post_index.EVENT.pack(1, IN_MOVE_SELF, 0, 0)
        now = _children(directory)
        entry[1] = now
        changed = sorted(name for name in before.keys() | now.keys() if before.get(name) != now.get(name))
        if not changed:
            raise BlockingIOError(errno.EAGAIN, 'no events')
        data = b''
        for name in changed:
            raw = os.fsencode(name) + b'\0'
            data += post_index.EVENT.pack(1, IN_MOVED_TO if name in now else IN_DELETE, 0, len(raw)) + raw
        assert len(data) <= size, 'a stand-in read larger than its reader asked for'
        return data

    def close(self, descriptor):
        if descriptor < FIRST:
            return _close(descriptor)
        entry = self.registered.pop(descriptor, None)
        if entry is not None:
            _close(entry[0])
        self.instances.discard(descriptor)

    def close_all(self):
        for descriptor in list(self.instances | self.registered.keys()):
            self.close(descriptor)


class _ScarceLibrary:
    """The real C library, except that it has no inotify instance to give."""

    def __init__(self, real):
        self._real = real

        def inotify_init1(flags):  # a plain function: a caller may set argtypes and restype on it, as on the real one
            ctypes.set_errno(errno.EMFILE)
            return -1
        self.inotify_init1 = inotify_init1

    def __getattr__(self, name):
        return getattr(self._real, name)


def scarce_host(monkeypatch):
    """Every inotify instance this process asks the real C library for fails with EMFILE, for the test's length."""
    real = ctypes.CDLL
    monkeypatch.setattr(ctypes, 'CDLL', lambda *args, **kwargs: _ScarceLibrary(real(*args, **kwargs)))


@pytest.fixture
def standin_watches(monkeypatch):
    """The host-free stand-in watch on a host with no inotify instance to give, once for the test however many
    fixtures or files reach it; every stand-in handle is closed at its end."""
    scarce_host(monkeypatch)
    watches = Watches.install(monkeypatch)
    yield watches
    watches.close_all()


def host_proof(tmp_path):
    """Inside a test under standin_watches: the real C library's own inotify_init1, as a module other than
    post_index would call it, answers -1 with EMFILE, every other function stays the real library's, and a watch
    post_index makes is a stand-in."""
    library = ctypes.CDLL(None, use_errno=True)
    initialize = library.inotify_init1
    initialize.argtypes, initialize.restype = (ctypes.c_int,), ctypes.c_int  # as service_wait sets them
    ctypes.set_errno(0)
    assert initialize(os.O_NONBLOCK | os.O_CLOEXEC) == -1 and ctypes.get_errno() == errno.EMFILE
    assert library.getpid() == os.getpid(), 'every other function is the real library\'s'
    directory = _open(tmp_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        info = _fstat(directory)
        watch = post_index.DirectoryChanges(directory, (info.st_dev, info.st_ino))
    finally:
        _close(directory)
    try:
        assert watch.fd is not None and watch.fd >= FIRST and watch.cause is None, 'a stand-in watch'
        assert watch.names() == set()
    finally:
        watch.close()
