"""Local evidence for historical ledger owners. No part of this changes a record's owner or source status."""

from collections import Counter, defaultdict
from dataclasses import replace
import json
import os
import sqlite3
from pathlib import Path
import stat

from . import ship, trusted_files
from .ledger import UNKNOWN, seat_names
from .procstat import EXITED
from .ship import ShipError, valid_name


def distinct(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('ambiguous launch')
    return fields


def gone(pid, start):
    """Require a recorded identity even for a missing PID. An unreadable start is never PID reuse."""
    if not isinstance(start, str) or not start or not start.isascii() or not start.isdecimal() or start.startswith('0'):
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
    return (fields[0] in EXITED | set('RSDTtIWPK') and ticks.isascii() and ticks.isdecimal() and not ticks.startswith('0')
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


def known_owner(name):
    return isinstance(name, str) and name != UNKNOWN and valid_name(name)


def retirements(service, reading, names):
    """Only a known declaration and a local launch check can exclude an outside reader."""
    if not names or reading is None:
        return {}
    try:
        declared = seat_names(service.ship.seats)
        if declared is None:
            return {}
        candidates = names - declared - {row[0] for row in reading.inputs[1]}
        if not candidates:
            return {}
        # The service's declaration can predate a file replacement.
        if isinstance(service.ship, ship.Ship):
            if service.ship.runtime != service.runtime or not stat.S_ISREG(service.ship.file.lstat().st_mode):
                return {}
            current = ship._from_text(service.ship.file.read_text(), service.ship.folder, resolve_paths=False)
            ship._validate(current, read_homes=False)
            if seat_names(current.seats) != declared:
                return {}
    except (OSError, ShipError, ValueError, TypeError, AttributeError, KeyError, RuntimeError):
        return {}
    result = {}
    for name in candidates:
        if not known_owner(name):
            continue
        try:
            proof = retired(service.runtime, name)
        except (OSError, ValueError, ShipError, TypeError, RecursionError):
            continue
        if proof is not None:
            result[name] = proof
    return result


def split(partitions, keys, retired, bindings, mixed, unknown):
    """One count per actual outside key. A direct WAL collision counts once as a mixed record."""
    logical = {path + suffix: source + suffix for source, path in bindings for suffix in ('', '-wal')}
    counts = {}
    for physical in keys:
        key = logical.get(physical, physical)
        owners = partitions.owners.get(key, frozenset()) | partitions.owners.get(physical, frozenset())
        if owners <= partitions.seats:
            continue
        if not counts:
            counts = {f'{group}-{role}': 0 for group in ('retired', 'mixed', 'outside') for role in ('record', 'wal')}
        direct = key in partitions.listed
        if (key in mixed or sum(known_owner(owner) for owner in owners) > 1
                or direct and key.endswith('-wal') and key[:-4] in partitions.listed
                or physical != key and physical in partitions.owners):
            group = 'mixed'
        else:
            group = 'retired' if key not in unknown and owners <= retired.keys() else 'outside'
        counts[group + ('-record' if direct else '-wal')] += 1
    return counts


def turns(db):
    """Keep raw names and multiplicity, before any scoped replacement or WAL expansion."""
    return db.execute('SELECT record, seat, count(*) FROM turns GROUP BY record, seat')


def outside(rows, runtime, readers):
    prefix = str(runtime) + os.sep
    return frozenset((key, name, count) for key, name, count in rows
                     if name not in readers and os.path.abspath(key).startswith(prefix))


def corroborate(db, claims, locations):
    """Batch the other SourceSeats evidence. Keep disagreement separate from unreadable evidence."""
    related = set()
    for key, _ in claims:
        for path in (key, locations.get(key, key)):
            related.update((path, path + '-wal'))
            if path.endswith('-wal'):
                related.add(path[:-4])
    if not related:
        return {}, frozenset(), frozenset()
    keys = sorted(related)
    evidence, unread = defaultdict(set), set()
    for table in ('records', 'record_launches', 'launch_harnesses', 'launch_prices',
                  'unread_spans', 'unread_projection_spans', 'record_accounting'):
        try:
            columns = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
            if not columns:
                continue
            checkpoint = table == 'record_accounting'
            field = 'evidence' if checkpoint else 'seat'
            fields = ','.join([field, *(key for key in ('at', 'pool', 'harness') if key in columns)])
            for offset in range(0, len(keys), 400):
                batch = keys[offset:offset + 400]
                params = ','.join('?' for _ in batch)
                query = f'SELECT record,{fields} FROM {table} WHERE record IN ({params})'
                for key, value, *identity in db.execute(query, batch):
                    if checkpoint:
                        identity.append(value)
                        try:
                            item = json.loads(value)
                        except (ValueError, TypeError, RecursionError):
                            item = None
                        if (not isinstance(item, list) or len(item) != 5 or not item[1]
                                or item[2] is not None or not item[4]):
                            unread.add(key)
                            continue
                        value = item[0]
                    if not known_owner(value):
                        unread.add(key)
                        continue
                    evidence[key].add((table, value, *identity))
        except (sqlite3.Error, ValueError, TypeError):
            unread.update(keys)
    mixed, unknown = set(), set()
    for key, name in claims:
        # A record claim extends to its WAL. A direct WAL collision concerns that key alone.
        pair = (key, key + '-wal')
        for path in {key, locations.get(key, key)}:
            if path in unread or path + '-wal' in unread or path.endswith('-wal') and path[:-4] in unread:
                unknown.update(pair)
            others = {owner for _, owner, *_ in evidence.get(path, ())}
            if known_owner(name):
                others.add(name)
            if len(others) > 1 or path != key and evidence.get(path):
                mixed.update(pair)
            if evidence.get(path + '-wal'):
                mixed.add(pair[1])
            if path.endswith('-wal') and evidence.get(path[:-4]):
                mixed.add(key)
    return evidence, frozenset(mixed), frozenset(unknown)


def unaliased(key, stamp):
    try:
        info = Path(key).lstat()
    except FileNotFoundError:
        return stamp is None
    except OSError:
        return False
    return (info.st_nlink == 1 and stat.S_ISREG(info.st_mode)
            and (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns) == stamp)


def observe(service, reading, rows):
    """Only at job boundaries. Never extend idle capture to read a ledger or inspect a PID."""
    readers = {row[0] for row in reading.inputs[1]}
    raw = outside(rows, service.runtime, readers)
    if not raw:
        return reading
    proof = retirements(service, reading, {name for _, name, _ in raw})
    locations = dict(reading.retained)
    extra, mixed, unknown = corroborate(service.ledger.db, {(key, name) for key, name, _ in raw}, locations)
    reading = replace(reading, raw=raw, retired=proof, mixed=mixed, unknown=unknown)
    if not proof:
        return reading
    destinations = Counter(locations.values())
    direct = Counter(os.path.abspath(key) for key, _, _ in rows)
    stamps = dict(reading.inputs[0])
    classes = dict(reading.classes)
    identities = Counter(stamp[:2] for stamp in stamps.values() if stamp)
    parents = {parent for parent, _ in reading.absences}
    young = set(reading.young)
    metadata = {}
    for name in proof:
        folder = trusted_files.folder(service.runtime, name)
        files = [folder / leaf for leaf in (trusted_files.LAUNCH, trusted_files.RECORD, trusted_files.PRICE,
                                            trusted_files.POOL, trusted_files.READERS, trusted_files.LAUNCHES)]
        files.append(Path(service.runtime) / 'seats' / name / 'home' / 'conversations.owned')
        entries = tuple(stamps.get(str(file)) for file in files)
        launch = entries[0]
        identity = (launch[0], launch[1], launch[5]) if launch else ()
        if identity == proof[name][:3] and all(str(file) not in young for file in files):
            metadata[name] = entries
    history = {}
    for key, name, _ in raw:
        if name not in metadata or key in unknown or os.path.abspath(key) != key or direct[key] != 1:
            continue
        path = locations.get(key, key)
        aliases = {key, path}
        if key in destinations or destinations[path] > 1:
            continue  # a retained destination cannot also establish an independent claim
        if key in mixed or key + '-wal' in mixed or path != key and path in direct:
            continue
        if any(alias + '-wal' in direct or alias.endswith('-wal') and alias[:-4] in direct for alias in aliases):
            continue
        claims = frozenset(extra.get(key, ()))
        pair = (path, path + '-wal')
        if (classes.get(path) != 'record' or classes.get(pair[1]) != '-wal'
                or any(k in parents or k in young or k not in stamps for k in pair)):
            continue
        if path != key and not unaliased(key, None):
            continue
        if any(not unaliased(k, stamps[k]) or stamps[k] and identities[stamps[k][:2]] != 1 for k in pair):
            continue
        history[key] = (name, path, proof[name], metadata[name], claims, stamps[path], stamps[pair[1]])
    return replace(reading, history=history)


def known_scope(scope, name):
    return isinstance(scope, dict) and isinstance(scope.get(name), str) and bool(scope[name])


def span_failure(seats, pending, span):
    """First shared barrier for every claim with an initial observation."""
    if pending['duplicate']:
        return 'history-duplicate'
    if pending['reset']:
        return 'history-retry-discarded'
    if pending.get('partial'):
        return 'history-partial'
    readings = pending['readings']
    if len(readings) < 2:
        return 'history-short-span'
    first = span[0]
    roster = Counter(seats)
    if Counter(row[0] for row in first.inputs[1]) != roster:
        return 'history-roster'
    if Counter(name for leg in readings for name in leg[2]) != roster:
        return 'history-coverage'
    if seats - readings[0][2] != pending['retry']:
        return 'history-retry-set'
    scopes = pending['scopes']
    if len(scopes) != len(readings):
        return 'history-scope-count'
    # Current readers can replay changes. They still need a digest on every leg.
    if any(not known_scope(s, name) for s in scopes for name in seats):
        return 'history-current-scope'
    # Compare in observation order. A change and return between the endpoints also bars reuse.
    for reading in span:
        if reading.inputs[1:] != first.inputs[1:]:
            return 'history-inputs'
        if reading.sql[:2] != first.sql[:2]:
            return 'history-sql-revision'
        if reading.sql[3:] != first.sql[3:]:
            return 'history-sql-identity'
    return None


def claim_failure(key, fact, pending, span):
    """A logical record and its WAL share a single proof, including at a retained location."""
    name, path, *_ = fact
    scopes = pending['scopes']
    for scope in scopes:
        if not known_scope(scope, name):
            return 'history-owner-scope-missing'
        if scope[name] != scopes[0][name]:
            return 'history-owner-scope-changed'
    for reading in span:
        current = reading.history.get(key)
        if current is None:
            return 'history-fact-missing'
        if current != fact:
            return 'history-fact-changed'
    if any(index.get(k) != {name} for index in pending['owners'] for k in (key, key + '-wal')):
        return 'history-owner-conflict'
    if any(k in pending['inventory'] for k in (key, key + '-wal', path, path + '-wal')):
        return 'history-inventory'
    return None


def stable(partitions, pending):
    """Return physical marks (None for changed raw claims) and separate counts of withheld logical proofs."""
    span = [r for before, after, *_ in pending['readings'] for r in (before, after)]
    first = span[0]
    if not any(r.raw for r in span):
        return {}, {}
    if any(r.raw != first.raw for r in span) or any(raw != first.raw for raw in pending['raw']):
        # The merged listing can hide additions and removals. Include both sides once per raw record.
        keys = {key for r in span for key, _, _ in r.raw}
        keys.update(key for raw in pending['raw'] for key, _, _ in raw)
        return None, {'history-raw-changed': len(keys)}

    losses = Counter()
    missing = {key for key, _, _ in first.raw if key not in first.history}
    if missing:
        losses['history-initial-missing'] = len(missing)
    if not first.history:
        return {}, losses
    if reason := span_failure(partitions.seats, pending, span):
        losses[reason] = len(first.history)
        return {}, losses

    accepted = {}
    for key, fact in first.history.items():
        if reason := claim_failure(key, fact, pending, span):
            losses[reason] += 1
            continue
        name, path, *_ = fact
        accepted[path] = accepted[path + '-wal'] = frozenset({name})
    return accepted, losses
