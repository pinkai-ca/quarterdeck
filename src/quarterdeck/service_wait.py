"""Wake the resting service for an arrival, with the ship tick as the fallback."""

import ctypes
import errno
import os
import select
import struct
import time

from . import file_watch, post_dir
from .ship import ShipError

RETRY_SECONDS = 60
EVENT = struct.Struct('iIII')
REMOVED = 0x00008C00  # IN_IGNORED, IN_MOVE_SELF, IN_DELETE_SELF
OVERFLOW = 0x00004000
MASK = 0x00000FCC  # child writes and names, and moves/deletes of the directory itself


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
        self._open(time.monotonic())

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
        targets, watched = {}, {}
        for path, scope in paths.items():
            self._add(path, scope, targets, watched, now)
        descriptors = set(watched.values())
        for identity in self.watched.keys() - watched.keys():
            if self.watched[identity] not in descriptors:
                self.library.inotify_rm_watch(self.fd, self.watched[identity])
        self.targets, self.watched = targets, watched
        self.failed = {path: failure for path, failure in self.failed.items() if path in paths}
        self.rearmed.intersection_update(targets)

    def status(self):
        if self.problem is not None:
            if self.fd is None:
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
        for _ in range(64):
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return
            if not data:
                raise OSError(errno.EIO, 'empty inotify read')
            offset = 0
            while offset < len(data):
                watch, mask, _, size = EVENT.unpack_from(data, offset)
                offset += EVENT.size + size
                if mask & REMOVED:
                    self._lose(watch)
            if offset != len(data):
                raise OSError(errno.EIO, 'incomplete inotify read')
        # Any readable batch already wakes a pass over the canonical paths. Overflow and
        # an unfinished drain leave the instance and its registrations available for the next wait.

    def _failed(self, stage, code=None):
        self.close()
        self.problem = file_watch.reason(stage, code)
        self.retry_at = time.monotonic() + RETRY_SECONDS

    def wait(self, seconds):
        if self.fd is None or not self.watched:
            time.sleep(seconds)
            return False
        deadline = time.monotonic() + seconds
        stage = 'select'
        try:
            ready, _, _ = select.select([self.fd], [], [], seconds)
            if ready:
                stage = 'read'
                self._read_events()
            # A new instance must accept a wait as well as register its current targets.
            # A timeout says nothing about a particular arrival, but is a successful wait.
            if self.fd is not None:
                self.problem = None
                for path in self.rearmed:
                    self.failed.pop(path, None)
                self.rearmed.clear()
            return bool(ready)
        except (OSError, ValueError, struct.error) as error:
            self._failed(stage, getattr(error, 'errno', None))
            time.sleep(max(0, deadline - time.monotonic()))
            return False

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.watched.clear()
        self.targets.clear()
        self.rearmed.clear()
