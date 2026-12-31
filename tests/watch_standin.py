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

`refuse(stage, code)` makes the next instances ('instance') or registrations ('registration') fail with that errno
through post_index's own code, so the unavailable path is the real one, until `allow()`; `refused` counts them, and
`outstanding()` names the stand-in instances and registrations opened since the refusal and still open. `scarce_host` makes every other inotify
instance this process asks the real C library for fail with EMFILE, so no case can quietly depend on the host's."""
import ctypes
import errno
import itertools
import os
from types import SimpleNamespace

from quarterdeck import post_index

IN_MOVED_TO = 0x00000080
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_IGNORED = 0x00008000
FIRST = 1 << 40  # disjoint from real descriptors

_read, _close = os.read, os.close


def _children(directory):
    found = {}
    for name in os.listdir(directory):
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        found[name] = info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return found


class Watches:
    def __init__(self):
        self.refusal = None  # (stage, errno) while refusing
        self.refused = 0
        self.before_refusal = frozenset()
        self.errno = 0
        self.serial = itertools.count(FIRST)
        self.instances = set()
        self.registered = {}  # instance -> [directory handle, snapshot]

    @classmethod
    def install(cls, monkeypatch):
        watches = cls()
        library = SimpleNamespace(inotify_init1=watches.instance, inotify_add_watch=watches.register)
        monkeypatch.setattr(post_index, 'ctypes', SimpleNamespace(CDLL=lambda *args, **kwargs: library,
                                                                  get_errno=lambda: watches.errno))
        monkeypatch.setattr(post_index, 'os', SimpleNamespace(**(vars(os) | dict(read=watches.read,
                                                                                 close=watches.close))))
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
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            snapshot = _children(directory)
        except BaseException:
            _close(directory)  # a snapshot that fails keeps no handle on the directory
            raise
        self.registered[descriptor] = [directory, snapshot]
        return 1

    def read(self, descriptor, size):
        if descriptor < FIRST:
            return _read(descriptor, size)
        entry = self.registered.get(descriptor)
        if entry is None:
            raise BlockingIOError(errno.EAGAIN, 'no events')
        directory, before = entry
        if os.fstat(directory).st_nlink == 0:
            del self.registered[descriptor]
            _close(directory)
            return post_index.EVENT.pack(1, IN_DELETE_SELF | IN_IGNORED, 0, 0)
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
