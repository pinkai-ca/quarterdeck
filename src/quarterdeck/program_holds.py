"""Timed runtime policy for automatic changes of a seat's program."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
import re
import stat

from . import lifecycle, post_dir, seat_files
from .ship import ShipError

DIRECTORY = 'program-holds'
VERSION = 1
MAX_REASON = 512
MAX_RECORD = 4096
AUTHORITY = 'only an ordinary terminal, the desk or a systems seat may set or lift a program hold'
SEAT_REQUIRED = 'a program hold needs the name of a declared seat'
EXPIRY = 'a program hold needs a future time with its offset, as in 2026-12-03T16:00-07:00'
REASON = f"a program hold's reason must be one line, not empty, of at most {MAX_REASON} bytes"
_LIVE = object()
_EXPLICIT = ContextVar('program_hold_explicit_act', default=None)
_STATUS = ContextVar('local_program_hold_readings', default=None)
UNREADABLE = 'program hold unreadable; it is moved to no other program until the hold is set again or lifted'


class Blocked(ShipError):
    """An automatic move waits under a program hold, with nothing started or ended."""


@dataclass(frozen=True)
class Hold:
    state: str
    until: datetime | None = None

    @property
    def restricts(self):
        return self.state in ('active', 'damaged')

    def time(self):
        return self.until.astimezone().strftime('%m-%d %H:%M')


@dataclass(frozen=True)
class Policy:
    hold: Hold
    source: str | None = None

    def permits(self, seat, pool):
        return not self.hold.restricts or allowed(seat, pool, self.source)

    def blocked(self, seat, program):
        if not self.hold.restricts:
            return None
        if self.source is None:
            reason = 'its current program is unproved'
        elif program is not None and program != self.source:
            reason = 'the destination is on another program'
        else:
            return None
        return f'{seat}: automatic move held by its program hold; {reason}'


@contextmanager
def explicit_act(seat, *, explicit=True):
    if not explicit:
        yield
        return
    token = _EXPLICIT.set(seat)
    try:
        yield
    finally:
        _EXPLICIT.reset(token)


def explicit_for(seat):
    # The CLI scopes its own up, restart, fresh and pool selection as explicit lifecycle acts.
    return _EXPLICIT.get() is seat or lifecycle.explicit_wait() > 0


def policy(seat, *, now=None, source=_LIVE, automatic=False):
    runtime = getattr(getattr(seat, 'ship', None), 'runtime', None)
    if runtime is None or (not automatic and explicit_for(seat)):
        return Policy(Hold('absent'))
    hold = read(runtime, seat.name, now=now)
    if hold.restricts and source is _LIVE:
        source = proved_source(seat)
    return Policy(hold, source if hold.restricts else None)


@contextmanager
def status_pass():
    """Use one observation for the wall, preview and private text in local status."""
    token = _STATUS.set(({}, {}))
    try:
        yield
    finally:
        _STATUS.reset(token)


@contextmanager
def _directory(runtime, *, create=False):
    root = os.open(runtime, seat_files.DIRECTORY)
    try:
        if create:
            try:
                os.mkdir(DIRECTORY, mode=0o700, dir_fd=root)
            except FileExistsError:
                pass
        folder = os.open(DIRECTORY, seat_files.DIRECTORY, dir_fd=root)
        try:
            yield folder
        finally:
            os.close(folder)
    finally:
        os.close(root)


def _record_name(seat):
    return f'{seat}.json'


def _time(raw):
    if not isinstance(raw, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}[^\s]*', raw):
        raise ValueError(EXPIRY)
    when = datetime.fromisoformat(raw)
    if when.utcoffset() is None:
        raise ValueError(EXPIRY)
    return when


def _reason(raw):
    if not isinstance(raw, str) or not raw.strip() or not raw.isprintable() or len(raw.encode()) > MAX_REASON:
        raise ValueError(REASON)
    return raw


def set_values(until, reason, *, now=None):
    try:
        expiry = _time(until).astimezone(timezone.utc)
        if expiry <= (now if now is not None else datetime.now(timezone.utc)):
            raise ValueError(EXPIRY)
    except (ValueError, OverflowError):
        raise ShipError(EXPIRY) from None
    try:
        return expiry, _reason(reason)
    except (ValueError, UnicodeError):
        raise ShipError(REASON) from None


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('duplicate program hold field')
    return data


def _stat_record(folder, filename):
    try:
        info = os.stat(filename, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('unsafe program hold record')
    return info


def _load(runtime, seat, *, now):
    filename = _record_name(seat)
    try:
        with _directory(runtime) as folder:
            if _stat_record(folder, filename) is None:
                return Hold('absent'), None
            raw = post_dir._read_nofollow(folder, filename, filename, MAX_RECORD)
        data = json.loads(raw, object_pairs_hook=_unique)
        if (not isinstance(data, dict) or set(data) != {'version', 'seat', 'until', 'reason', 'setter'}
                or type(data['version']) is not int or data['version'] != VERSION or data['seat'] != seat
                or not isinstance(data['setter'], str)
                or not data['setter'].strip() or not data['setter'].isprintable()):
            return Hold('damaged'), None
        until = _time(data['until'])
        if until.utcoffset() != timedelta(0):
            return Hold('damaged'), None
        reason = _reason(data['reason'])
        if until <= (now if now is not None else datetime.now(timezone.utc)):
            return Hold('expired', until), None
        return Hold('active', until), reason
    except FileNotFoundError:
        return Hold('absent'), None
    except (OSError, ShipError, ValueError, OverflowError, RecursionError):
        return Hold('damaged'), None


def _read(runtime, seat, *, now=None):
    if now is not None or (status := _STATUS.get()) is None:
        return _load(runtime, seat, now=now)
    key = runtime, seat
    readings, _ = status
    if key not in readings:
        readings[key] = _load(runtime, seat, now=now)
    return readings[key]


def read(runtime, seat, *, now=None):
    """The policy reading excludes the reason, including for status collection."""
    return _read(runtime, seat, now=now)[0]


def _proved_source(seat):
    from .record_owner import launch_reader

    try:
        return launch_reader(seat.launched())
    except (OSError, ShipError, ValueError):
        return None


def proved_source(seat):
    if (status := _STATUS.get()) is None:
        return _proved_source(seat)
    key = seat.ship.runtime, seat.name
    _, sources = status
    if key not in sources:
        sources[key] = _proved_source(seat)
    return sources[key]


def label(program):
    from . import harness

    adapter = harness.get(program)
    return adapter.display_name or adapter.name


def allowed(seat, pool, source):
    """A declared destination agrees with the proved program of the source launch."""
    declaration = getattr(seat, 'declaration', seat.spec)
    return source is not None and pool in declaration.pools and declaration.for_pool(pool).harness == source


def unreadable(seat):
    return f'{seat}: {UNREADABLE}'


def wall_label(seat, hold, source):
    if hold.state == 'active' and source is not None:
        return f'{seat} (staying on {label(source)} until {hold.time()})'
    return seat


def preview(seat, hold, source, pool):
    if hold.state != 'active' or source is None:
        return None
    program = label(source)
    if pool is not None:
        return f'{seat}: next eligible pool is {pool} on {program}'
    return (f'{seat}: no eligible {program} pool is known to have room; '
            f'its program hold keeps it on {program} until {hold.time()}')


def details(ship, seat_of):
    """Only the local text rendering calls this function."""
    for name in ship.seats:
        hold, reason = _read(ship.runtime, name)
        if hold.state != 'active':
            continue
        try:
            source = proved_source(seat_of(name))
        except ShipError:
            source = None
        if source is None:
            yield f'{name}: program hold until {hold.time()}; its current program is unproved. Reason: {reason}'
        else:
            yield f'{name}: program hold: it stays on {label(source)} until {hold.time()}. Reason: {reason}'


def authority(ship, kind, caller):
    if kind == 'terminal' and caller is None:
        return 'operator'
    if kind == 'seat' and isinstance(caller, str):
        spec = ship.seats.get(caller)
        if spec is not None and spec.role in ('desk', 'systems'):
            return caller
    raise ShipError(AUTHORITY)


def act(service, data):
    """Set or lift a runtime record under the same claim as a seat move."""
    service.refresh_ship()
    setter = authority(service.ship, data.get('caller_kind'), data.get('caller'))
    name, action = data.get('seat'), data.get('action')
    if not isinstance(name, str) or name not in service.ship.seats:
        raise ShipError(SEAT_REQUIRED)
    if action not in ('set', 'lift'):
        raise ShipError('a program hold request must say set or lift')
    runtime = service.ship.runtime
    with lifecycle.claim(runtime, name):
        service.refresh_ship()
        setter = authority(service.ship, data.get('caller_kind'), data.get('caller'))
        if name not in service.ship.seats:
            raise ShipError(SEAT_REQUIRED)
        if action == 'set':
            until, reason = set_values(data.get('until'), data.get('reason'))
        filename = _record_name(name)
        write_attempted = False
        try:
            with _directory(runtime, create=action == 'set') as folder:
                info = _stat_record(folder, filename)
                if action == 'set':
                    payload = dict(version=VERSION, seat=name, until=until.isoformat(), reason=reason, setter=setter)
                    raw = (json.dumps(payload, ensure_ascii=False) + '\n').encode()

                    def recheck():
                        nonlocal write_attempted
                        if _stat_record(folder, filename) != info:
                            raise ValueError('program hold record changed')
                        write_attempted = True

                    seat_files.write_bytes_at(folder, filename, raw, mode=0o600, times=None, before_replace=recheck)
                elif info is not None:
                    write_attempted = True
                    os.unlink(filename, dir_fd=folder)
        except (OSError, ValueError) as error:
            if write_attempted:
                raise ShipError(f'{name}: program hold change unconfirmed; read its state in status before relying on it') from None
            if action == 'set' or not isinstance(error, FileNotFoundError):
                raise ShipError(f'{name}: program hold file unsafe or unavailable; nothing changed') from None
        if action == 'lift':
            return f'{name}: program hold lifted'
        try:
            source = proved_source(service.seat(name))
        except ShipError:
            source = None
        when = Hold('active', until).time()
        if source is None:
            return (f'{name}: program hold set until {when}; its current program is unproved, '
                    'so every automatic move of it waits meanwhile')
        return f'{name}: program hold set: it stays on {label(source)} until {when}'
