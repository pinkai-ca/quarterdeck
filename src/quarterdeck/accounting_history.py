"""Local evidence for historical ledger owners. No part of this changes a record's owner or source status."""

import json
from pathlib import Path
import stat

from . import trusted_files
from .ledger import seat_names
from .procstat import EXITED
from .ship import Ship, ShipError, load, valid_name


def distinct(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('ambiguous launch')
    return fields


def gone(pid, start):
    """Require a recorded identity even for a missing PID. An unreadable start is never PID reuse."""
    if not start or not start.isascii() or not start.isdecimal() or start.startswith('0'):
        return False
    try:
        raw = Path(f'/proc/{pid}/stat').read_text()
    except (FileNotFoundError, ProcessLookupError):
        return True
    head, sep, tail = raw.rpartition(') ')
    fields = tail.split()
    if not sep or not head.startswith(f'{pid} (') or len(fields) < 20:
        return False
    ticks = fields[19]
    return (ticks.isascii() and ticks.isdecimal() and not ticks.startswith('0')
            and (fields[0] in EXITED or ticks != start))


def retired(runtime, name):
    """Return a comparable marker identity, () for proved absence, None for live or unknown."""
    from .seat import parse_launch

    path = trusted_files.folder(runtime, name) / trusted_files.LAUNCH
    try:
        for folder in (path.parent.parent, path.parent):
            if not stat.S_ISDIR(folder.lstat().st_mode):
                return None
        before = path.lstat()
    except FileNotFoundError:
        return ()
    if not stat.S_ISREG(before.st_mode):
        return None
    text = path.read_text()
    launch = parse_launch(text, name)
    json.loads(text, object_pairs_hook=distinct)
    if not gone(launch['pid'], launch.get('start')):
        return None
    after = path.lstat()
    if (before.st_dev, before.st_ino, before.st_ctime_ns) == (after.st_dev, after.st_ino, after.st_ctime_ns):
        return (after.st_dev, after.st_ino, after.st_ctime_ns, launch['pid'], launch['start'])
    return None


def retirements(service, reading, names):
    """Only a known declaration and a local launch check can exclude an outside reader."""
    if not names or reading is None:
        return {}
    from .ledger import UNKNOWN
    try:
        declared = seat_names(service.ship.seats)
        if declared is None:
            return {}
        candidates = names - declared - {row[0] for row in reading.inputs[1]}
        if not candidates:
            return {}
        # The service's declaration can predate a file replacement.
        if isinstance(service.ship, Ship) and seat_names(load(service.ship.folder).seats) != declared:
            return {}
    except (OSError, ShipError, ValueError, TypeError, AttributeError, KeyError):
        return {}
    result = {}
    for name in candidates:
        if not isinstance(name, str) or name == UNKNOWN or not valid_name(name):
            continue
        try:
            proof = retired(service.runtime, name)
        except (OSError, ValueError, ShipError, TypeError, RecursionError):
            continue
        if proof is not None:
            result[name] = proof
    return result


def split(partitions, keys, retired):
    """One count per actual outside key. A direct WAL collision counts once as a mixed record."""
    counts = {}
    for key in keys:
        owners = partitions.owners.get(key, frozenset())
        if owners <= partitions.seats:
            continue
        if not counts:
            counts = {f'{group}-{role}': 0 for group in ('retired', 'mixed', 'outside') for role in ('record', 'wal')}
        direct = key in partitions.listed
        if len(owners) != 1 or direct and key.endswith('-wal') and key[:-4] in partitions.listed:
            group = 'mixed'
        else:
            group = 'retired' if owners <= retired.keys() else 'outside'
        counts[group + ('-record' if direct else '-wal')] += 1
    return counts
