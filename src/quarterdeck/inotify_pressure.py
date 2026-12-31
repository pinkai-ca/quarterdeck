"""Estimate inotify headroom on a slow service pass.

A status reader repeats the saved unknown line and does not walk processes.
"""

import errno
import json
import os
import stat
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
CLEAR = 30
PERIOD = 180
NOTICE = 'inotify-headroom.json'
DETAIL = 'inotify-reading.json'
UNKNOWN_TEXT = 'inotify estimated headroom unknown'
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW
MAX_ENTRIES = 262144
BUDGET = 0.5
_DETAIL_BYTES = 256
_KEEP = object()


class _Incomplete(Exception):
    """The scan hit its budget or its entry cap, so the partial count is discarded."""


class Reading:
    """One finished census.

    ``observed`` is inotify descriptors whose links could be read. ``unreadable``
    is processes skipped because a descriptor directory or link was refused.
    The estimate reserves one instance for each of those processes, once.
    """

    __slots__ = ('observed', 'unreadable')

    def __init__(self, observed, unreadable):
        self.observed = observed
        self.unreadable = unreadable

    def __eq__(self, other):
        return (isinstance(other, Reading) and self.observed == other.observed
                and self.unreadable == other.unreadable)

    def __repr__(self):
        return f'Reading({self.observed}, {self.unreadable})'


def _coerce(reading):
    if isinstance(reading, Reading):
        parts = reading
    elif isinstance(reading, int) and reading >= 0:
        parts = Reading(reading, 0)
    else:
        return None
    if parts.observed < 0 or parts.unreadable < 0:
        return None
    return parts


def headroom(limit, reading):
    """Estimated free instances: the limit, minus observed descriptors, minus one per unreadable process."""
    parts = _coerce(reading)
    if type(limit) is not int or parts is None:
        return None
    return limit - parts.observed - parts.unreadable


def notice_text(observed, unreadable, limit, free):
    """The reading Systems sees: N descriptors observed, M processes unreadable."""
    descriptors = 'descriptor' if observed == 1 else 'descriptors'
    processes = 'process' if unreadable == 1 else 'processes'
    return (f'inotify {observed} {descriptors} observed, {unreadable} {processes} unreadable, '
            f'limit {limit}, {max(0, free)} estimated free')


def _gone(error):
    return error.errno in (errno.ENOENT, errno.ESRCH)


def _real_uid(data):
    for line in data.splitlines():
        if line.startswith(b'Uid:'):
            fields = line.split()
            if len(fields) == 5 and all(field.isdigit() for field in fields[1:]):
                return int(fields[1])
            return None
    return None


def _links(directory, deadline, clock):
    observed = 0
    unreadable = False
    try:
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_ENTRIES or (index % 128 == 0 and clock() >= deadline):
                    raise _Incomplete
                try:
                    target = os.readlink(entry.name, dir_fd=directory)
                except OSError as error:
                    if _gone(error) or error.errno == errno.EINVAL:
                        continue
                    unreadable = True
                    continue
                if target == 'anon_inode:inotify':
                    observed += 1
    except OSError as error:
        if _gone(error):
            return None
        return Reading(observed, 1)
    return Reading(observed, int(unreadable))


def _process(process, uid, deadline, clock):
    """Pin the process directory across the UID and descriptor reads. Never open a descriptor's target."""
    try:
        status = os.open('status', os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=process)
    except OSError as error:
        return None if _gone(error) else Reading(0, 1)
    try:
        try:
            raw = os.read(status, 4096)
        except OSError as error:
            return None if _gone(error) else Reading(0, 1)
    finally:
        os.close(status)
    owner = _real_uid(raw)
    if owner is None:
        return Reading(0, 1)
    if owner != uid:
        return Reading(0, 0)
    try:
        directory = os.open('fd', DIRECTORY, dir_fd=process)
    except OSError as error:
        return None if _gone(error) else Reading(0, 1)
    try:
        return _links(directory, deadline, clock)
    finally:
        os.close(directory)


def census(proc=Path('/proc'), *, clock=time.monotonic):
    """Observed descriptors of this real UID, plus one count of processes whose descriptors were refused.

    A vanished process or descriptor is skipped, including a status read that is gone. The result is
    unknown when the scan is cut short: the budget, the entry cap, or a process table that cannot be listed.
    """
    uid, deadline = os.getuid(), clock() + BUDGET
    observed = unreadable = 0
    try:
        with os.scandir(proc) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_ENTRIES or clock() >= deadline:
                    raise _Incomplete
                if not entry.name.isdigit():
                    continue
                try:
                    process = os.open(entry.path, DIRECTORY)
                except OSError as error:
                    if not _gone(error):
                        unreadable += 1
                    continue
                try:
                    view = _process(process, uid, deadline, clock)
                finally:
                    os.close(process)
                if view is None:
                    continue
                observed += view.observed
                unreadable += view.unreadable
        if clock() >= deadline:
            raise _Incomplete
        return Reading(observed, unreadable)
    except _Incomplete:
        return None
    except (OSError, StopIteration):
        return None


def _write_unknown(runtime):
    from . import durable

    durable.replace_file(Path(runtime) / DETAIL, json.dumps({'format': 1, 'text': UNKNOWN_TEXT}) + '\n')


def _clear_unknown(runtime):
    try:
        os.unlink(Path(runtime) / DETAIL)
    except FileNotFoundError:
        pass


def unknown_text(runtime):
    """The saved unknown line, or nothing. This does not walk processes."""
    try:
        descriptor = os.open(Path(runtime) / DETAIL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _DETAIL_BYTES:
            return None
        raw = os.read(descriptor, _DETAIL_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if len(raw) > _DETAIL_BYTES:
        return None
    try:
        data = json.loads(raw.decode())
    except (UnicodeError, ValueError):
        return None
    if (isinstance(data, dict) and set(data) == {'format', 'text'}
            and type(data['format']) is int and data['format'] == 1 and data['text'] == UNKNOWN_TEXT):
        return UNKNOWN_TEXT
    return None


def attach(reading, runtime):
    """Put the saved unknown line on a private status reading, and drop it once the reading is known."""
    if not isinstance(reading, dict):
        return
    text = unknown_text(runtime)
    if text:
        reading['inotify_headroom'] = text
    else:
        reading.pop('inotify_headroom', None)


class Monitor:
    """Keep a low episode from under 20 free until 30 are free, and through an unknown reading.

    A reading from 20 through 29 publishes nothing unless an episode is already open.
    An unknown reading with no episode stays off the status line.
    """

    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self.sample_at = self.refresh_at = clock() + PERIOD
        self.text = None
        self.key = None
        self.pending = False
        self._unknown = False
        self._hold_notice = False

    def due(self):
        return self.clock() >= min(self.sample_at, self.refresh_at)

    def _standing_low(self, service):
        """The low sentence already open, if any. An unreadable journal is left untouched."""
        from . import alarms, post

        if self.key == 'low' and isinstance(self.text, str):
            return self.text
        try:
            prior = alarms.load(service.runtime, post.SHIP, 'inotify')
        except (OSError, alarms.JournalError):
            return _KEEP
        body = prior.get('body')
        if prior.get('key') == 'low' and isinstance(body, str):
            return body
        return None

    def _remember(self, service):
        """Store the latest low sentence. The Systems report keeps the first one.

        ``alarms.notify`` leaves the journal body alone when the key is unchanged,
        and its own save would overwrite a body written before it returns.
        """
        from . import alarms, post

        prior = alarms.load(service.runtime, post.SHIP, 'inotify')
        if prior.get('key') != 'low' or prior.get('body') == self.text:
            return
        prior['body'] = self.text
        alarms.save(service.runtime, post.SHIP, 'inotify', prior)

    def step(self, service):
        from . import alarms, operational_notices, post

        now = self.clock()
        if now >= self.sample_at:
            self.sample_at = now + PERIOD
            limit = read_limit()
            reading = census() if limit is not None else None
            free = headroom(limit, reading)
            if free is None:
                self._unknown = True
                standing = self._standing_low(service)
                if standing is _KEEP:
                    self._hold_notice = True
                elif standing is not None:
                    self._hold_notice = False
                    self.key = 'low'
                    self.text = standing
                else:
                    self._hold_notice = False
                    self.key = alarms.UNKNOWN
                    self.text = None
            else:
                self._unknown = False
                parts = _coerce(reading)
                sentence = notice_text(parts.observed, parts.unreadable, limit, free)
                if free >= CLEAR:
                    self._hold_notice = False
                    self.key = self.text = None
                elif free < MARGIN:
                    self._hold_notice = False
                    self.key = 'low'
                    self.text = sentence
                else:
                    standing = self._standing_low(service)
                    if standing is _KEEP:
                        self._hold_notice = True
                    elif standing is not None:
                        self._hold_notice = False
                        self.key = 'low'
                        self.text = sentence
                    else:
                        self._hold_notice = False
                        self.key = self.text = None
            self.pending = True
        elif now < self.refresh_at:
            return
        self.refresh_at = now + 60
        try:
            if self._unknown:
                _write_unknown(service.runtime)
            else:
                _clear_unknown(service.runtime)
            if self._hold_notice:
                pass
            elif self.text is None:
                operational_notices.remove(service.runtime, NOTICE)
            else:
                operational_notices.publish(service.runtime, NOTICE, self.text)
        finally:
            if self.pending:
                # The ship is the subject. An explicit audience and no human flag keep a low episode Systems-only.
                # Unknown notifies with no audience, so a new episode does not open and an open one stays.
                # An unreadable journal is not a closed episode: leave it, and leave the unknown record, alone.
                if self._hold_notice:
                    self.pending = False
                elif self._unknown:
                    try:
                        alarms.notify(service, post.SHIP, None, alarms.UNKNOWN, None, channel='inotify', up=[])
                    except alarms.JournalError:
                        pass
                    else:
                        self.pending = False
                else:
                    recipients = alarms.systems(service, dormant=True) if self.key == 'low' else []
                    alarms.notify(service, post.SHIP, None, self.key, self.text, channel='inotify', up=recipients)
                    if self.key == 'low' and isinstance(self.text, str):
                        self._remember(service)
                    self.pending = False
        if self.text is None and not self._hold_notice:
            self.refresh_at = self.sample_at
