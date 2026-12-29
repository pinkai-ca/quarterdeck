"""Cheap hints to schedule presentation; never evidence for delivery or lifecycle.

Directory/file changes request a new reading. The bounded periodic reading also
covers native screens, expiring grants, disk space and changes outside these hints.
No Facts, record state or screen is reused by this scheduler.
"""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat

from . import pool_plan, alarms, compaction, human_wake, inbox_watch, pending, post, stalled_turn, trusted_files, turn_failure
from .seat import LOCAL_ENDPOINT_HELD
from .harness.scratch import BINDINGS as SCRATCH_BINDINGS
from .move_hold import WALL_MOVE
from .service_timing import StatusMetadataFamily, StatusMetadataSource, StatusTrustedInputKind
from .ship import ShipError
from .tmux import TmuxError


def fingerprint(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return _stamp(info)


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


REQUEST_SCAN_LIMIT = 4096


def request_snapshot(folder):
    """Visible requests and claims at this check. The directory stamp only fences the listing."""
    before = fingerprint(folder)
    if before is None:
        return ()
    if not stat.S_ISDIR(before[2]):
        raise OSError('request directory unreadable')
    visible = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if not entry.name.endswith(('.json', '.claimed')):
                continue
            if len(visible) >= REQUEST_SCAN_LIMIT:
                raise OSError('request directory exceeds status scan bound')
            info = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise OSError('request entry unreadable')
            visible.append((entry.name, _stamp(info)))
    if fingerprint(folder) != before:
        raise OSError('request directory changed during status scan')
    return tuple(sorted(visible))


# What the service writes itself, on every pass or with each collection: a change there is the service's own
# doing, never a reason to collect again. The periodic refresh reads these idle, move and compaction observations.
SERVICE_WRITTEN = frozenset({'move-hold.json', WALL_MOVE, 'compaction.json', 'signed-out.json'})

# Classification of the fixed non-post inputs. Ownership describes the file's defined publisher.
RUNTIME_SOURCES = {
    'requests': StatusMetadataSource.HINT,
    'request-state': StatusMetadataSource.HINT,
    'render-lend.json': StatusMetadataSource.HINT,
    'hwa': StatusMetadataSource.UNKNOWN,
    'pool-usage': StatusMetadataSource.HINT,
    'proven/check-outcomes': StatusMetadataSource.HINT,
    'server-recovery.json': StatusMetadataSource.UNKNOWN,
    'retirement-status.json': StatusMetadataSource.SERVICE_OWNED,
    'pool-forecast-alerts.json': StatusMetadataSource.SERVICE_OWNED,
    'seat-holds.json': StatusMetadataSource.SERVICE_OWNED,
    'pr-screen/screening': StatusMetadataSource.HINT,
    'post/relaunch': StatusMetadataSource.HINT,
    'locks/service-stop.json': StatusMetadataSource.HINT,
}
LAUNCH_INPUTS = frozenset({
    trusted_files.LAUNCH, trusted_files.LAUNCH_OPENINGS, trusted_files.PRICE, trusted_files.POOL, trusted_files.EXPLICIT, pool_plan.FILE,
    trusted_files.RECORD, trusted_files.READERS, trusted_files.LAUNCHES, trusted_files.LAUNCH_SCRIPT,
})
SERVICE_OBSERVATIONS = frozenset({trusted_files.PERSON_QUIET, trusted_files.TURN_FAILURE})
TRUSTED_WAKE_INPUTS = frozenset({
    trusted_files.PERSON_QUIET_WAKE, trusted_files.HUMAN_WAKE, trusted_files.HUMAN_WAKE_STATUS,
    trusted_files.HUMAN_WAKE_HISTORY,
})
TRUSTED_ALARM_OR_HOLD_INPUTS = frozenset({
    LOCAL_ENDPOINT_HELD,
    *trusted_files.ALARMS, trusted_files.REFUSAL, trusted_files.REFUSED_RELAUNCH, trusted_files.RETIRING,
    trusted_files.JAIL_HELD, trusted_files.JAIL_STOPPING, trusted_files.JAIL_SWEPT, trusted_files.MODEL_MISMATCH,
    trusted_files.SIGNED_OUT_POOLS, alarms.PROVIDER_WAIT_FILE, alarms.OVERDUE_FILE, 'seat-exit.json',
    alarms.BREAK_FILE, alarms.REQUESTED_FILE, 'requested-start.json',  # service-owned (break_alert, requested_start)
    alarms.DOOR_WAIT_FILE,  # service-owned (door_wait)
})
SEAT_WATCH_INPUTS = frozenset({'watch', 'watch-generation', 'watch-proof.json', 'watch-retirement.json', 'watch-lease'})
# Exact basenames of code-defined shallow entries. A directory's stamp says nothing about individual children.
TRUSTED_OTHER_KINDS = {
    trusted_files.ACTS: StatusTrustedInputKind.ACTS,
    trusted_files.ACTS_NOTICES: StatusTrustedInputKind.ACT_NOTICES,
    'attempts': StatusTrustedInputKind.LAUNCH_ATTEMPTS,
    'launch-routes': StatusTrustedInputKind.LAUNCH_ROUTES,
    'launch-unconfirmed.json': StatusTrustedInputKind.LAUNCH_UNCONFIRMED,
    '.moved': StatusTrustedInputKind.MIGRATION_MARK,
    'pane-death.json': StatusTrustedInputKind.PANE_DEATH,
    'record-growth': StatusTrustedInputKind.RECORD_GROWTH,
    'request-notices.json': StatusTrustedInputKind.REQUEST_NOTICES,
    'route-resume-held': StatusTrustedInputKind.ROUTE_RESUME_HOLD,
    SCRATCH_BINDINGS: StatusTrustedInputKind.SCRATCH_BINDINGS,
    stalled_turn.FACT: StatusTrustedInputKind.STALLED_TURN,
    'temporary.json': StatusTrustedInputKind.TEMPORARY_SEAT,
    'thread-reads.json': StatusTrustedInputKind.THREAD_READS,
    'thread-reads-refused.txt': StatusTrustedInputKind.THREAD_READ_REFUSAL,
    'watch-bindings': StatusTrustedInputKind.WATCH_BINDINGS,
}


def runtime_hints():
    from . import operational_notices, program_holds, resting_failover

    return resting_failover.FILE, program_holds.DIRECTORY, operational_notices.DIRECTORY


def inputs(ship):
    """Bounded metadata: fixed directories, visible requests and one shallow listing per declared seat.

    Immutable post/atomic attempt writes change their parent. Journals live one level below pending,
    and seat metadata is checked by file, so an in-place update requests a reading too. A seat's folder
    is listed, not stamped: a file added or removed changes the listing, while a rename of a file the
    service rewrites leaves it as it was. Never an input: what the service writes itself (SERVICE_WRITTEN,
    its heartbeat and its accounting snapshot) and a working seat's native record, which grows on every
    turn. Nor the trusted record-growth journal, rewritten on every sample: the status line's forecast reads
    it with the native record's size, on the periodic refresh, and its published posts are watched separately.
    Native records, screens, expiring grants, disk space and changes outside these hints are
    read by the periodic refresh (the ship's status_refresh, 30 s by default). Every alert the line
    carries is either in a file kept here or as slow as a screen.
    """
    runtime = ship.runtime
    paths = [ship.file]
    paths += [runtime / name for name in (
        'post', 'post/store', 'post/attempts', 'post/pending', 'post/imports',
        'post/forwarded', 'post/outbound', 'post/drop', 'post/group-holds',
        'post/structure-waits', 'post/delivery-hold', *runtime_hints(),
    )]
    paths.extend(runtime / name for name in RUNTIME_SOURCES if name != 'requests')
    if getattr(ship, "release_sources", ()):
        paths.extend(runtime / "program-releases" / source / "state.json" for source in ship.release_sources)
    for name in sorted(ship.seats):
        paths += [runtime / 'post/pending' / name, runtime / 'post/drop' / name]
        # Its own folder (what its program and its watch write) and its trusted one (what the service writes).
        trusted = trusted_files.folder(runtime, name)
        growth = trusted / 'record-growth'
        for folder in (runtime / 'seats' / name, trusted):
            try:
                paths += sorted(path for path in folder.iterdir()
                                if path.name != 'home' and path.name not in SERVICE_WRITTEN and path != growth)
            except FileNotFoundError:
                pass
            except OSError:
                return None
    try:
        requests = runtime / 'requests'
        return ((str(requests), request_snapshot(requests)),
                *((str(path), fingerprint(path)) for path in paths))
    except OSError:
        return None  # an unreadable hint cannot certify that nothing changed


def split(ship, files):
    """The inputs the post's traffic changes (everything under runtime/post), and the rest. A change to the post's
    alone needs only a post refresh. Other changes must be classified separately."""
    post = str(ship.runtime / 'post')
    ours = tuple(item for item in files if item[0] == post or item[0].startswith(post + '/'))
    return ours, tuple(item for item in files if not (item[0] == post or item[0].startswith(post + '/')))


# Exact files with operational consumers in Watch's human wake and stalled-turn steps.
ALERT_FILES = frozenset({trusted_files.HUMAN_WAKE, trusted_files.HUMAN_WAKE_STATUS, stalled_turn.FACT,
                         inbox_watch.CONFLICT})


def alert_change(ship, before, after):
    """Whether all changed non-post inputs are regular-file observations of human wake or stalled turns."""
    if not isinstance(before, tuple) or not isinstance(after, tuple):
        return False
    old, new = dict(before), dict(after)
    if len(old) != len(before) or len(new) != len(after):
        return False
    prefix = str(ship.runtime / trusted_files.TRUSTED) + '/'
    changed = False
    for path in old.keys() | new.keys():
        prior, current = old.get(path), new.get(path)
        if prior == current and (path in old) == (path in new):
            continue
        if not path.startswith(prefix):
            return False
        seat, _, file = path[len(prefix):].partition('/')
        spec = ship.seats.get(seat)
        if file not in ALERT_FILES or spec is None or not ship.session_of(spec).human:
            return False
        # Admission for add, replacement and removal comes from the regular-file stamps.
        if ((prior is None and current is None)
                or any(not isinstance(stamp, tuple) or len(stamp) != 6 or not stat.S_ISREG(stamp[2])
                       for stamp in (prior, current) if stamp is not None)):
            return False
        changed = True
    return changed


QUIET_FILES = {trusted_files.HUMAN_WAKE_STATUS, trusted_files.TURN_FAILURE, stalled_turn.FACT}
FACT_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, ShipError, TmuxError)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('duplicate observation field')
    return fields


def _timed(value):
    return isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None


def _identity_matches(observed, current, time_key):
    return (current is not None and isinstance(observed, dict) and observed == current
            and type(observed['pid']) is int and observed['pid'] > 0
            and isinstance(observed['pane'], str) and bool(observed['pane'])
            and isinstance(observed['harness'], str) and bool(observed['harness'])
            and _timed(observed[time_key]))


def _same_record_source(seat, source):
    if not isinstance(source, dict) or source.keys() != {'record', 'fingerprint'}:
        return False
    stamp = source['fingerprint']
    return (isinstance(source['record'], str) and bool(source['record'])
            and isinstance(stamp, list) and len(stamp) == 2
            and all(isinstance(part, list) and len(part) == 6 and type(part[0]) is bool
                    and all(type(number) is int for number in part[1:]) for part in stamp)
            and stamp[0][0] is True and human_wake.record_stamp(seat) == source)


def _quiet_watch(service, seat):
    watch = post.watch_reading(seat.ship.runtime, seat.name)
    if watch.reason or watch.armed is None:
        return None
    if watch.armed:
        # A live watch owns delivery. With its generation proved, no waking line is due.
        if watch.generation is None:
            return None
        proof = human_wake.load(seat)
    else:
        if inbox_watch.conflict(seat):
            return None  # a watch that cannot be told apart is no quiet absence
        checked, waiting, proof, reason = human_wake.metadata_context(seat)
        if (watch != checked or waiting or reason or not service.store.inventory_complete()
                or not service.attempts.inventory_complete()):
            return None
    if proof is not None and proof.data['phase'] != 'cancelled':
        return None
    return watch


def _quiet_fact(service, seat, name, row):
    if name == stalled_turn.FACT:
        if (row.keys() == {'version', 'launch', 'open', 'evidence', 'since'}
                and type(row['version']) is int and row['version'] == stalled_turn.VERSION
                and row['open'] is False and isinstance(row['evidence'], str)
                and re.fullmatch('[0-9a-f]{64}', row['evidence']) and _timed(row['since'])
                and _identity_matches(row['launch'], compaction.key_for(seat.launched()), 'at')):
            return row['launch']
        return None

    if type(row.get('format')) is not int or row['format'] != 1:
        return None
    if name == trusted_files.TURN_FAILURE:
        if (row.keys() == {'format', 'identity', 'record', 'fingerprint', 'failure'}
                and row['failure'] is None and _identity_matches(row['identity'], turn_failure.identity(seat), 'at')
                and _same_record_source(seat, {'record': row['record'], 'fingerprint': row['fingerprint']})):
            return row['identity'], row['record']
        return None

    if (row.keys() != {'format', 'identity', 'source', 'reason'} or row['reason'] is not None
            or not _identity_matches(row['identity'], pending.current_identity(seat), 'launch')
            or not _same_record_source(seat, row['source'])):
        return None
    watch = _quiet_watch(service, seat)
    if watch is not None:
        return row['identity'], row['source']['record'], watch
    return None


def _read_quiet(service, seat, path, stamp):
    try:
        if not isinstance(stamp, tuple) or len(stamp) != 6 or not stat.S_ISREG(stamp[2]):
            return None
        row = json.loads(turn_failure.metadata(path, expected=stamp), object_pairs_hook=_unique_fields)
        key = _quiet_fact(service, seat, path.name, row)
        return key if fingerprint(path) == stamp else None
    except FACT_ERRORS:
        return None


class QuietFacts:
    """At most one sampled and one accepted row per known fact path."""

    def __init__(self):
        self.sampled = {}
        self.accepted = {}

    def before(self, service, prior, current):
        """Return prior raw inputs with only proved quiet replacements advanced."""
        prefix = str(service.ship.runtime / trusted_files.TRUSTED) + '/'
        samples = {}
        seats = {}
        with post.reading_pass(store=service.store, attempts=service.attempts, delivery_candidates=True, fresh=True):
            for path, stamp in current:
                if not path.startswith(prefix):
                    continue
                name, _, file = path[len(prefix):].partition('/')
                spec = service.ship.seats.get(name)
                if file not in QUIET_FILES or spec is None or not service.ship.session_of(spec).human:
                    continue
                cached = self.sampled.get(path)
                if cached is not None and cached[0] == stamp:
                    samples[path] = cached
                    continue
                if name not in seats:
                    try:
                        seats[name] = service.seat(name)
                    except FACT_ERRORS:
                        seats[name] = None
                seat = seats[name]
                samples[path] = stamp, _read_quiet(service, seat, Path(path), stamp) if seat is not None else None
        self.sampled = samples
        if not isinstance(prior, tuple):
            return prior

        def compared(path, stamp):
            old, new = self.accepted.get(path), samples.get(path)
            if old is not None and new is not None and old[0] == stamp and old[1] is not None and old[1] == new[1]:
                return path, new[0]
            return path, stamp

        return tuple(compared(path, stamp) for path, stamp in prior)

    def accept(self):
        self.accepted = self.sampled

    def clear(self):
        self.accepted = self.sampled = {}


def _metadata_source(ship, path):
    from . import watch_broker

    if path == str(ship.file):
        return StatusMetadataSource.DECLARATION
    prefix = str(ship.runtime) + '/'
    if not path.startswith(prefix):
        return StatusMetadataSource.UNKNOWN
    relative = path[len(prefix):]
    if relative in RUNTIME_SOURCES:
        return RUNTIME_SOURCES[relative]
    if relative in runtime_hints():
        return StatusMetadataSource.HINT
    parts = relative.split('/')
    if len(parts) == 3:
        folder, _, name = parts
        if folder == trusted_files.TRUSTED:
            if name in LAUNCH_INPUTS:
                return StatusMetadataSource.LAUNCH_OR_PIN
            if name in SERVICE_OBSERVATIONS:
                return StatusMetadataSource.SERVICE_OWNED
        if folder == 'seats' and name in (watch_broker.REQUEST, watch_broker.RECEIPTS):
            return StatusMetadataSource.HINT
        if folder == 'program-releases' and name == 'state.json':
            return StatusMetadataSource.HINT
    return StatusMetadataSource.UNKNOWN


def _unknown_family(ship, path):
    family = StatusMetadataFamily
    prefix = str(ship.runtime) + '/'
    if path.startswith(prefix):
        relative = path[len(prefix):]
        if relative == 'hwa':
            return family.RUNTIME_WAKE
        if relative == 'server-recovery.json':
            return family.SERVER_RECOVERY
        parts = relative.split('/')
        if len(parts) == 3:
            folder, _, name = parts
            if folder == trusted_files.TRUSTED:
                if name in TRUSTED_WAKE_INPUTS:
                    return family.TRUSTED_WAKE
                if name in TRUSTED_ALARM_OR_HOLD_INPUTS:
                    return family.TRUSTED_ALARM_OR_HOLD
                return family.TRUSTED_OTHER
            if folder == 'seats':
                return family.SEAT_WATCH if name in SEAT_WATCH_INPUTS else family.SEAT_LOCAL
    return family.UNMATCHED


def metadata_attribution(ship, before, after):
    """Return sources, unknown families and trusted-other kinds from the scheduler's snapshots."""
    unknown = StatusMetadataSource.UNKNOWN
    family = StatusMetadataFamily
    if not isinstance(before, tuple) or not isinstance(after, tuple):
        return frozenset({unknown}), frozenset({family.SNAPSHOT_UNAVAILABLE}), frozenset()
    old, new = dict(before), dict(after)
    missing = object()  # an omitted path differs from a stamped path whose lstat found it absent
    sources, families, kinds = set(), set(), set()
    for path in old.keys() | new.keys():
        if old.get(path, missing) == new.get(path, missing):
            continue
        source = _metadata_source(ship, path)
        sources.add(source)
        if source is unknown:
            changed_family = _unknown_family(ship, path)
            families.add(changed_family)
            if changed_family is family.TRUSTED_OTHER:
                name = path.rsplit('/', 1)[1]
                kinds.add(TRUSTED_OTHER_KINDS.get(name, StatusTrustedInputKind.UNMATCHED))
    if not sources:
        return frozenset({unknown}), frozenset({family.NO_CHANGED_PATH}), frozenset()
    return frozenset(sources), frozenset(families), frozenset(kinds)


def door_seats(ship, before, after):
    """Seats whose own pending or drop folder changed between two post readings: their door is read again."""
    old, changed = dict(before or ()), set()
    for path, stamp in after:
        if old.get(path) == stamp:
            continue
        for kind in ('pending', 'drop'):
            prefix = str(ship.runtime / 'post' / kind) + '/'
            if path.startswith(prefix) and '/' not in path[len(prefix):]:
                changed.add(path[len(prefix):])
    return frozenset(changed)
