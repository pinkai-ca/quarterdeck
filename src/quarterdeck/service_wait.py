"""Wake the resting service for an arrival, with the ship tick as the fallback."""

import ctypes
import errno
import os
import select
import struct
import time

from . import file_watch, post_dir
from .ship import ShipError

PACE = 10.0
RETRY_SECONDS = 60
EVENT = struct.Struct('iIII')
REMOVED = 0x00008C00  # IN_IGNORED, IN_MOVE_SELF, IN_DELETE_SELF
OVERFLOW = 0x00004000
MASK = 0x00000FCC  # child writes and names, and moves/deletes of the directory itself


class Rest:
    """Evidence from the current pass's duty owners, in monotonic time."""

    def __init__(self):
        self.pending = False
        self.deadline = float('inf')

    def due(self, at):
        self.deadline = min(self.deadline, at)


def defer(service, *, at=None):
    """Keep a tick for pending work. An owner can also name its earlier due time."""
    if (rest := getattr(service, 'rest', None)) is not None:
        if at is None:
            rest.pending = True
        else:
            rest.due(at)


class Arrivals:
    def __init__(self, runtime):
        self.runtime = runtime
        self.fd = None
        self.watched = {}  # held directory identity -> watch descriptor
        self.targets = {}  # watched path -> (scope, identity)
        self.failed = {}  # path -> (scope, reason, retry deadline)
        self.rearmed = set()  # registrations awaiting a successful wait
        self.problem = None
        self.retry_at = float('-inf')
        self.pacing = False  # only the service needs filtered parents for the longer rest
        self.filters = {}
        self._open(time.monotonic())

    def pace(self):
        self.pacing = True

    def coverage(self):
        if not self.pacing or self.problem is not None or self.failed or not self.watched:
            return None
        if self.runtime not in self.targets:
            return None  # the root cannot be lazy: there is no parent covering it
        return self.fd, tuple(self.targets.items())

    def _open(self, now):
        if now < self.retry_at:
            return
        try:
            self.library = ctypes.CDLL(None, use_errno=True)
            initialize = self.library.inotify_init1
            initialize.argtypes = (ctypes.c_int,)
            initialize.restype = ctypes.c_int
            self.library.inotify_add_watch.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
            self.library.inotify_add_watch.restype = ctypes.c_int
            self.library.inotify_rm_watch.argtypes = (ctypes.c_int, ctypes.c_int)
            self.library.inotify_rm_watch.restype = ctypes.c_int
            descriptor = initialize(os.O_NONBLOCK | os.O_CLOEXEC)
            if descriptor < 0:
                self.problem = file_watch.reason('instance', ctypes.get_errno())
            else:
                self.fd = descriptor
        except AttributeError:
            self.problem = file_watch.reason('unsupported')
        except OSError as error:
            self.problem = file_watch.reason('instance', error.errno)
        if self.fd is None:
            self.retry_at = now + RETRY_SECONDS

    def _add(self, path, scope, targets, watched, now):
        previous = self.failed.get(path)
        if previous is not None and path not in self.rearmed and now < previous[2]:
            return
        stage = 'directory'
        try:
            directory = post_dir.open_directory(path, create=False)
            try:
                info = os.fstat(directory)
                identity = info.st_dev, info.st_ino
                stage = 'registration'
                watch = watched.get(identity, self.watched.get(identity))
                if watch is None:
                    watch = self.library.inotify_add_watch(
                        self.fd, os.fsencode(f'/proc/self/fd/{directory}'), MASK)
                    if watch < 0:
                        raise OSError(ctypes.get_errno(), 'inotify add watch')
                watched[identity] = watch
                targets[path] = scope, identity
            finally:
                os.close(directory)
        except FileNotFoundError:
            if stage == 'directory' and previous is None and path not in self.targets:
                return  # lazy folders have no entries yet; the next pass checks for creation
            self.failed[path] = scope, file_watch.reason(stage, errno.ENOENT), now + RETRY_SECONDS
        except (OSError, ValueError, ShipError) as error:
            self.failed[path] = scope, file_watch.reason(stage, getattr(error, 'errno', None)), now + RETRY_SECONDS
        else:
            if previous is not None:
                self.rearmed.add(path)

    def refresh(self, names, *, extra=()):
        now = time.monotonic()
        if self.fd is None:
            self._open(now)
            if self.fd is None:
                return
        paths = {self.runtime / name: scope for name, scope in (
            ('requests', 'requests'), ('post/store', 'post store'), ('post/drop', 'post drops'))}
        paths.update((self.runtime / 'post/drop' / name, 'post drops') for name in names)
        paths.update((path, 'follow controls') for path in extra)
        if self.pacing:
            parents = {self.runtime: {b'requests', b'post'}, self.runtime / 'post': {b'store', b'drop'}}
            for path in extra:
                child = path
                while child != self.runtime and child.is_relative_to(self.runtime):
                    parents.setdefault(child.parent, set()).add(os.fsencode(child.name))
                    child = child.parent
            paths.update((path, 'arrivals') for path in parents)
        targets, watched = {}, {}
        for path, scope in paths.items():
            self._add(path, scope, targets, watched, now)
        descriptors = set(watched.values())
        for identity in self.watched.keys() - watched.keys():
            if self.watched[identity] not in descriptors:
                self.library.inotify_rm_watch(self.fd, self.watched[identity])
        self.targets, self.watched = targets, watched
        if self.pacing:
            self.filters = {watched[identity]: parents[path] for path, (_, identity) in targets.items()
                            if path in parents}
        self.failed = {path: failure for path, failure in self.failed.items() if path in paths}
        self.rearmed.intersection_update(targets)

    def status(self):
        if self.problem is not None:
            if self.fd is None:
                return (('arrivals', self.problem),)
            if self.problem in (file_watch.reason('overflow'), file_watch.reason('drain')):
                return (('arrivals', self.problem),)
            if not self.failed:
                stage = 'awaiting-wait' if self.watched else 'targets-absent'
                return (('arrivals', file_watch.reason(stage)),)
        # With an open instance, registration failures explain which paths still rely on the tick.
        return tuple(sorted({(scope, reason) for scope, reason, _ in self.failed.values()}))

    def _lose(self, watch):
        identities = {identity for identity, descriptor in self.watched.items() if descriptor == watch}
        if not identities:
            return
        for identity in identities:
            del self.watched[identity]
        for path, (scope, identity) in tuple(self.targets.items()):
            if identity in identities:
                del self.targets[path]
                self.rearmed.discard(path)
                self.failed[path] = scope, file_watch.reason('removed'), float('-inf')
        self.library.inotify_rm_watch(self.fd, watch)  # MOVE_SELF need not remove it in the kernel

    def _read_events(self):
        arrival, reliable = False, True
        for _ in range(64):
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return arrival, reliable
            if not data:
                raise OSError(errno.EIO, 'empty inotify read')
            offset = 0
            while offset < len(data):
                watch, mask, _, size = EVENT.unpack_from(data, offset)
                start = offset + EVENT.size
                offset = start + size
                if mask & REMOVED:
                    known = watch in self.watched.values()
                    self._lose(watch)
                    arrival |= known
                elif mask & OVERFLOW:
                    if self.pacing:
                        self.problem = file_watch.reason('overflow')
                        reliable = False
                    arrival = True
                elif (names := self.filters.get(watch)) is None or data[start:offset].split(b'\0', 1)[0] in names:
                    arrival = True
            if offset != len(data):
                raise OSError(errno.EIO, 'incomplete inotify read')
        if self.pacing:
            self.problem = file_watch.reason('drain')
        return True, not self.pacing  # an unfinished drain must run a pass

    def _failed(self, stage, code=None):
        self.close()
        self.problem = file_watch.reason(stage, code)
        self.retry_at = time.monotonic() + RETRY_SECONDS

    def wait(self, seconds, *, paced=False):
        if self.fd is None or not self.watched:
            time.sleep(seconds)
            return False
        deadline = time.monotonic() + seconds
        stage = 'select'
        try:
            while True:
                ready, _, _ = select.select([self.fd], [], [], max(0, deadline - time.monotonic()))
                stage = 'read'
                arrival, reliable = self._read_events() if ready else (False, True)
                # A new instance must both register its targets and accept a wait. A failed drain
                # cannot clear its own fallback. The next refresh and successful wait can do so.
                if reliable:
                    self.problem = None
                    for path in self.rearmed:
                        self.failed.pop(path, None)
                    self.rearmed.clear()
                if not self.pacing or arrival or not ready or time.monotonic() >= deadline:
                    return bool(ready) if not self.pacing else arrival
                stage = 'select'
        except (OSError, ValueError, struct.error) as error:
            self._failed(stage, getattr(error, 'errno', None))
            if paced:
                return True  # interrupt the long wait; the next pass uses the ordinary fallback
            time.sleep(max(0, deadline - time.monotonic()))
            return False

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.watched.clear()
        self.targets.clear()
        self.rearmed.clear()
