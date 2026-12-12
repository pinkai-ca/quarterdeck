"""Shared discovery limits and the durable civil-day reservation protocol."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
import time as clock

DAY = timedelta(days=1)
RETRY = timedelta(minutes=1)
ATTEMPT_SECONDS = 300
METADATA_BYTES = 64 * 1024
PROGRAM_BYTES = 1024 ** 3


def used_day(value):
    try:
        day = date.fromisoformat(value)
        return day if day != date.max and day.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def window(day):
    return datetime.combine(day, time(16), UTC)


def next_window(now, used):
    return window(max(now.date(), (used or now.date()) + DAY))


def claim_day(state, now, write):
    """Use the collector's first-day deferral and consume the next due day before work."""
    today, used = now.date(), used_day(state.used_date)
    if used is None:
        write(replace(state, used_date=today.isoformat(), result='deferred'))
    elif used < today and now >= window(today):
        claim = replace(state, used_date=today.isoformat(), result='attempting',
                        failures=min(state.failures + 1, 6))
        write(claim)
        return claim
    return None


class UnownedFile(PermissionError):
    pass


def owned_file(path, flags, mode=0o600):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != mode:
        os.close(fd)
        raise UnownedFile('release file ownership or mode is wrong')
    return fd


@dataclass(frozen=True)
class Directory:
    fd: int

    @property
    def path(self):
        return Path('/proc/self/fd') / str(self.fd)


@contextmanager
def directory(path, mode=None, *, create=False):
    if create:
        try:
            path.mkdir(mode=mode)
        except FileExistsError:
            pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or mode is not None and stat.S_IMODE(info.st_mode) != mode:
            raise UnownedFile('release directory ownership or mode is wrong')
        yield Directory(fd)
    finally:
        os.close(fd)


@contextmanager
def poll_lock(path, opener=owned_file):
    fd = opener(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def write_state(folder, state):
    """Publish a private state record while its campaign lock is held."""
    write_record(folder, 'state.json', asdict(state))


def write_record(folder, name, fields):
    """Publish an owned JSON record while its caller holds the record lock."""
    temporary = folder / f'.{name.removesuffix(".json")}.tmp'
    temporary.unlink(missing_ok=True)
    fd = owned_file(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, 'w', encoding='ascii') as stream:
        json.dump(fields, stream, allow_nan=False)
        stream.write('\n')
    temporary.replace(folder / name)


class Budget:
    def __init__(self, monotonic=clock.monotonic, *, seconds=ATTEMPT_SECONDS):
        self.monotonic = monotonic
        self.deadline = monotonic() + seconds

    def remaining(self):
        return self.deadline - self.monotonic()

    def permits(self, count, limit):
        return 0 <= count <= limit and self.remaining() > 0


def bounded_copy(source, target, limit, budget):
    """Copy one response with a cumulative byte and clock bound."""
    digest = hashlib.sha256()
    count = 0
    # A buffered HTTP read can wait for many socket reads to fill its request.
    # Read one available block at a time so the clock is checked between reads.
    read = getattr(source, 'read1', source.read)
    while budget.permits(count, limit):
        block = read(min(1024 ** 2, limit - count + 1))
        if not block and budget.permits(count, limit):
            return count, digest.hexdigest()
        count += len(block)
        if budget.permits(count, limit):
            target.write(block)
            digest.update(block)
    raise ValueError('publisher response exceeded a bound')


class Schedule:
    """One discovery worker per opted-in source, with no I/O on the service tick."""

    def __init__(self, source, poll, now, errors):
        self.source, self.poll, self.now, self.errors = source, poll, now, errors
        self.worker = None
        self.next_due = None

    def tick(self, ship):
        if self.source not in ship.release_sources or getattr(ship, 'tended_by', None) is not None:
            return
        if self.worker is not None and self.worker.is_alive() or self.next_due is not None and self.now() < self.next_due:
            return
        self.worker = threading.Thread(target=self._work, args=self.arguments(ship),
                                       name='program-release-discovery', daemon=True)
        self.worker.start()

    def arguments(self, ship):
        """What the poll reads, taken on the service pass; a source that also qualifies takes the whole ship."""
        return ship.runtime, ship.program_pins.get(self.source)

    def _work(self, *arguments):
        try:
            self.next_due = self.poll(*arguments)
        except self.errors:
            self.next_due = self.now() + RETRY
