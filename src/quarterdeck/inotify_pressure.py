"""Estimate inotify headroom on a slow service pass, never in a status reader."""

import os
import time
from pathlib import Path

LIMIT = Path('/proc/sys/fs/inotify/max_user_instances')
LIMIT_BYTES = 32


def read_limit(path=LIMIT):
    """Read one bounded kernel scalar, without walking processes."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            data = os.read(descriptor, LIMIT_BYTES)
        finally:
            os.close(descriptor)
    except OSError:
        return None
    if len(data) == LIMIT_BYTES or not data.strip().isdigit():
        return None
    limit = int(data)
    return limit if limit <= 2**31 - 1 else None


MARGIN = 20
PERIOD = 180
NOTICE = 'inotify-headroom.json'
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
MAX_ENTRIES = 262144
BUDGET = 0.5


def _descriptors(process, uid, deadline, clock):
    """Pin the process directory across the UID and descriptor reads. Never open a descriptor's target."""
    with os.fdopen(os.open('status', os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=process), 'rb') as status:
        fields = next(line.split() for line in status.read(4096).splitlines() if line.startswith(b'Uid:'))
    if len(fields) != 5 or not all(field.isdigit() for field in fields[1:]):
        raise ValueError('unreadable process uid')
    if int(fields[1]) != uid:
        return None
    directory = os.open('fd', DIRECTORY, dir_fd=process)
    try:
        count = 0
        # Keep the iterator open even when reading our own fd directory.
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_ENTRIES or (index % 128 == 0 and clock() >= deadline):
                    raise TimeoutError
                if os.readlink(entry.name, dir_fd=directory) == 'anon_inode:inotify':
                    count += 1
        return count
    finally:
        os.close(directory)


def census(proc=Path('/proc'), *, clock=time.monotonic):
    """Observed descriptors, not unique instances. Discard partial samples, including a disappearing entry."""
    uid, deadline, observed = os.getuid(), clock() + BUDGET, 0
    seen = False
    try:
        with os.scandir(proc) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_ENTRIES or clock() >= deadline:
                    return None
                if not entry.name.isdigit():
                    continue
                process = os.open(entry.path, DIRECTORY)
                try:
                    count = _descriptors(process, uid, deadline, clock)
                    if count is not None:
                        observed += count
                        seen = True
                finally:
                    os.close(process)
        return observed if seen and clock() < deadline else None
    except (OSError, StopIteration, ValueError):
        return None


class Monitor:
    """Keep a low episode through unknown readings. Refresh the short-lived display from memory."""

    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.sample_at = self.refresh_at = clock() + PERIOD
        self.text = None
        self.key = None
        self.pending = False

    def due(self):
        return self.clock() >= min(self.sample_at, self.refresh_at)

    def step(self, service):
        from . import alarms, operational_notices, post

        now = self.clock()
        if now >= self.sample_at:
            self.sample_at = now + PERIOD
            limit = read_limit()
            count = census() if limit is not None else None
            if count is None:
                self.key = alarms.UNKNOWN
                self.text = 'inotify estimated headroom unknown'
            elif limit - count < MARGIN:
                self.key = 'low'
                self.text = (f'inotify {count} observed descriptors, limit {limit}, '
                             f'{max(0, limit - count)} estimated free')
            else:
                self.key = self.text = None
            self.pending = True
        elif now < self.refresh_at:
            return
        self.refresh_at = now + 60
        try:
            if self.text is None:
                operational_notices.remove(service.runtime, NOTICE)
            else:
                operational_notices.publish(service.runtime, NOTICE, self.text)
        finally:
            if self.pending:
                # The ship is the subject. An explicit audience and no human flag keep this Systems-only.
                recipients = alarms.systems(service, dormant=True) if self.key == 'low' else []
                alarms.notify(service, post.SHIP, None, self.key, self.text, channel='inotify', up=recipients)
                self.pending = False
        if self.text is None:
            self.refresh_at = self.sample_at
