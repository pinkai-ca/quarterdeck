"""A ship's one outstanding accounting notice. No ledger, native record or record identifier."""

from __future__ import annotations

from datetime import date
import os
import re
import secrets
import stat

from .ship import Ship, ShipError

NAME = 'ledger-notice'
LIMIT = 16 * 1024
UNREADABLE = 'ledger notice unreadable'
MONTHS = 'January February March April May June July August September October November December'.split()


def _read(folder: int) -> bytes:
    fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > LIMIT:
            raise ValueError
        data = stream.read(LIMIT + 1)
        if len(data) != before.st_size:
            raise ValueError
        return data


def _publish(folder: int, data: bytes) -> None:
    """Link a closed, complete file without replacing even an unreadable prior notice."""
    temporary = f'.{NAME}.{secrets.token_hex(8)}.tmp'
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        try:
            os.link(temporary, NAME, src_dir_fd=folder, dst_dir_fd=folder)
        except FileExistsError:
            if _read(folder) != data:
                raise ShipError('a different ledger notice is already filed')
    finally:
        os.unlink(temporary, dir_fd=folder)


def _count(text: str) -> int:
    if not re.fullmatch('[1-9][0-9]{0,17}', text):
        raise ValueError
    return int(text)


def _notice(ship: Ship, through: str, turns: str, records: list[str], *, filing: bool) -> dict:
    day = date.fromisoformat(through)
    total = _count(turns)
    if day.isoformat() != through or (filing and day > date.today()):
        raise ValueError
    rows = []
    for number, item in enumerate(records, 1):
        count, separator, seat = item.partition(':')
        row = dict(label=f'record {number}', turns=_count(count))
        if separator:
            if not re.fullmatch('[a-zA-Z0-9_][a-zA-Z0-9_-]{0,63}', seat):
                raise ValueError
            spec = ship.seats.get(seat)
            if spec is not None and not ship.sessions[spec.session].human:
                row['seat'] = seat
            elif filing:
                raise ValueError
        rows.append(row)
    if total != sum(row['turns'] for row in rows):
        raise ValueError
    return dict(through=through, turns=total, records=rows)


def read(ship: Ship) -> dict:
    """Absent is the existing output. Never quote bad evidence or its location."""
    try:
        folder = os.open(ship.runtime, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            data = _read(folder)
        finally:
            os.close(folder)
        through, turns, *records, end = data.decode('ascii').split('\n')
        if end:
            raise ValueError
        return {'ledger_notice': _notice(ship, through, turns, records, filing=False)}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError):
        return {'ledger_notice': {'error': UNREADABLE}}


def lines(data: dict) -> list[str]:
    if 'ledger_notice' not in data:
        return []
    notice = data['ledger_notice']
    if 'error' in notice:
        return [UNREADABLE]
    day = date.fromisoformat(notice['through'])
    summary = (f"{notice['turns']} turns through {day.day} {MONTHS[day.month - 1]} "
               "known missing from the ledger; held for a later correction")
    labels = [row['label'] + (f" ({row['seat']})" if 'seat' in row else '') + f" · {row['turns']}"
              for row in notice['records']]
    return [summary, ', '.join(labels)]


def file(ship: Ship, through: str, turns: str, records: list[str]) -> str:
    """Validate each argument before joining the fields, one per line."""
    try:
        notice = _notice(ship, through, turns, records, filing=True)
        data = ('\n'.join([through, turns, *records]) + '\n').encode('ascii')
        if len(data) > LIMIT:
            raise ValueError
    except (ValueError, KeyError):
        raise ShipError('use a calendar date through today and positive record counts adding up to the approved total'
                        ' (only a declared crew seat may be named)') from None
    try:
        ship.runtime.mkdir(exist_ok=True)
        folder = os.open(ship.runtime, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _publish(folder, data)
        finally:
            os.close(folder)
    except (OSError, ValueError):
        raise ShipError('cannot file or confirm the ledger notice') from None
    return 'ledger notice filed · ' + lines({'ledger_notice': notice})[0]
