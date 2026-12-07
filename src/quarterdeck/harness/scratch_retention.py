"""Retire managed Claude scratch after a settled stop and a joined fresh successor."""

from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
from uuid import UUID

from .. import lifecycle, seat_files, shutdown, trusted_files
from . import record_file, scratch
from ..ship import ShipError


JOURNAL = 'scratch-retention.sqlite'
KEEP_SECONDS = 7 * 24 * 60 * 60
SEATS_PER_TICK = 4
ENTRIES_PER_SEAT = 128
DEPTH_LIMIT = 32
PROCESS_HOLD = 'old process end unproved'
RECORD_HOLD = 'old record changed or unreadable'
IDLE_HOLDS = {
    'turn-open': 'old turn open',
    'turn-unknown': 'old turn state unknown',
    'queue-unknown': 'old input queue unknown',
    'queue-pending': 'old input queue pending',
    'queue-unrecorded': 'old unrecorded input queued',
    'input-unknown': 'old input state unknown',
    'tools-unknown': 'old tool state unknown',
    'tools-pending': 'old tools pending',
    'completion': 'old input completion unproved',
}
ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, ShipError, sqlite3.Error)


class Unproved(ValueError):
    """Scratch identity or eligibility could not be proved."""


class SliceEnded(Exception):
    """The next tick may continue removing this same tree."""


def seat_class(seat):
    spec, session = seat.spec, seat.session
    if spec.temporary or spec.role == 'hand':
        return None
    if (seat.name == 'desk' or spec.role in ('desk', 'office') or session.name == 'office'
            or session.human is True or seat.ship.kind == 'office'):
        return 'permanent'
    if seat.ship.kind == 'crew' and session.human is False:
        return 'crew'
    return None


def _uuid(value):
    try:
        return UUID(value).hex
    except (ValueError, TypeError, AttributeError):
        return None


def _launch_session(launch):
    if launch.harness != 'claude':
        return None
    if launch.resume is not None:
        return _uuid(launch.resume)
    if launch.argv.count('--session-id') != 1:
        return None
    index = launch.argv.index('--session-id') + 1
    return _uuid(launch.argv[index]) if index < len(launch.argv) else None


@contextmanager
def _db(trusted, *, create=False, read_only=False):
    path = trusted / JOURNAL
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not create:
            yield None
            return
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise Unproved('journal identity unknown')
    mode = 'ro' if read_only else 'rw'
    with closing(sqlite3.connect(f'{path.as_uri()}?mode={mode}', uri=True, timeout=0)) as db, db:
        db.row_factory = sqlite3.Row
        if create:
            db.execute('''CREATE TABLE IF NOT EXISTS conversations (
                session TEXT PRIMARY KEY, parent TEXT NOT NULL, folder TEXT NOT NULL,
                permanent INTEGER NOT NULL, record TEXT, record_stamp TEXT, pid INTEGER, start TEXT,
                successor TEXT, retired INTEGER, hold TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS by_retirement ON conversations(retired, session)')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS by_record ON conversations(record)')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS by_successor ON conversations(successor)')
        yield db


def _identity(info):
    return f'{info.st_dev}:{info.st_ino}'


def _mount(fd):
    with open(f'/proc/self/fdinfo/{fd}', encoding='ascii') as stream:
        for line in stream:
            if line.startswith('mnt_id:'):
                return int(line.split()[1])
    raise Unproved('mount identity unknown')


@contextmanager
def _directory(name, *, parent=None, owned=False):
    fd = os.open(name, scratch.OPEN_DIR, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or (owned and stat.S_IMODE(info.st_mode) != 0o700):
            raise Unproved('directory ownership unknown')
        if parent is not None and _mount(fd) != _mount(parent):
            raise Unproved('separate mount in scratch')
        yield fd, _identity(info)
    finally:
        os.close(fd)


def _binding(seat, session):
    # The original empty binding marker stays readable by older copies.
    with _directory(seat.trusted / scratch.BINDINGS, owned=True) as (markers, _):
        info = os.stat(session, dir_fd=markers, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise Unproved('binding marker unknown')


def prepared(seat, binding):
    """Keep the new folder's identity, or invalidate an earlier stop before any resume."""
    try:
        if binding.fresh:
            # Do not backfill an inode for a pre-existing binding.
            with _directory(seat.folder) as (seat_fd, _):
                with _directory(scratch.ROOT, parent=seat_fd, owned=True) as (root, root_id):
                    session = binding.session.hex
                    _binding(seat, session)
                    with _directory(session, parent=root, owned=True) as (_, folder_id):
                        with _db(seat.trusted, create=True) as db:
                            db.execute('INSERT INTO conversations(session, parent, folder, permanent) VALUES (?, ?, ?, ?)',
                                       (session, root_id, folder_id, seat_class(seat) != 'crew'))
        else:
            with _db(seat.trusted) as db:
                if db is not None:
                    db.execute('''UPDATE conversations SET record=NULL, record_stamp=NULL, pid=NULL, start=NULL, successor=NULL,
                                  retired=NULL, hold=NULL, permanent=max(permanent, ?) WHERE session=?''',
                               (seat_class(seat) != 'crew', binding.session.hex))
    except ERRORS:
        if not binding.fresh:
            # A resume must invalidate any prior stop or deletion eligibility before the launch is allowed.
            raise ShipError(f'{seat.name}: Claude scratch retirement evidence could not be cleared for resume') from None
        # A failed publication gives this binding no retirement eligibility.


def _process_gone(pid, start):
    return (type(pid) is int and pid > 0 and isinstance(start, str) and start.isdecimal()
            and shutdown.process_gone({'pid': pid, 'start': start}))


def _record_stamp(record):
    fd, info = record_file.open_record(record)
    os.close(fd)
    return json.dumps((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


def _same_record(row):
    try:
        return bool(row['record'] and row['record_stamp']
                    and _record_stamp(Path(row['record'])) == row['record_stamp'])
    except ERRORS:
        return False


def _save_hold(db, session, reason):
    db.execute('UPDATE conversations SET hold=? WHERE session=? AND hold IS NOT ?',
               (reason, session, reason))


def stopped(seat, launch, program, tree):
    """Record positive evidence from the successful, identity-bound stop path."""
    if launch is None or (session := _launch_session(launch)) is None:
        return
    try:
        with _db(seat.trusted) as db:
            if db is None or db.execute('SELECT 1 FROM conversations WHERE session=?', (session,)).fetchone() is None:
                return
            if program is None:
                _save_hold(db, session, 'old process identity unproved')
                return
            if tree.get(program[0]) != program[1]:
                _save_hold(db, session, 'old process tree identity unproved')
                return
            try:
                gone = all(_process_gone(pid, start) for pid, start in tree.items())
            except ERRORS:
                gone = False
            if not gone:
                _save_hold(db, session, PROCESS_HOLD)
                return
            try:
                record = seat.lookup_record()  # the stop already linked the launch's final record
            except ERRORS:
                record = None
            if record is None:
                _save_hold(db, session, 'old record join unproved')
                return
            stamp, why = _settled(seat, record, session)
            if why is not None:
                _save_hold(db, session, why)
                return
            db.execute('''UPDATE conversations SET record=?, record_stamp=?, pid=?, start=?,
                          permanent=max(permanent, ?), hold=NULL WHERE session=? AND retired IS NULL''',
                       (str(record), stamp, *program, seat_class(seat) != 'crew', session))
    except ERRORS:
        pass  # stopping still succeeds; this scratch stays


def _settled(seat, record, session):
    from .. import handoff_refresh, idle, pending
    from . import after_turn, claude

    reason = 'old record stamp unavailable'
    try:
        before = _record_stamp(record)
        reason = 'old record session unproved'
        native_session = claude.session_id(record)
        if _uuid(native_session) != session:
            return None, reason
        reason = 'old pending delivery unknown'
        if pending.active(seat):
            return None, 'old delivery pending'
        reason = 'old record reading unavailable'
        state, turns = seat.harness.read(record)
        if state is None:
            return None, reason
        reason = 'old record idle unproved'
        if hold := idle.check(state):
            return None, IDLE_HOLDS.get(hold.dimension, reason)
        reason = 'old failure state unknown'
        if state.failure is not None:
            return None, 'old record reports failure'
        reason = 'old completed turn unproved'
        if not state.completed_turns:
            return None, 'old completed turn missing'
        reason = 'old turn end unproved'
        if handoff_refresh.unproved(state, turns) is not None:
            return None, reason
        reason = 'old record tail unproved'
        if after_turn.stopped_claude_work(record, state.completed_turns[-1].ended, native_session) is not None:
            return None, reason
        reason = 'old final record stamp unavailable'
        if _record_stamp(record) != before:
            return None, 'old record changed while settling work'
    except ERRORS:
        return None, reason
    return before, None


def predecessor(seat):
    """Remember the old pin before a new conversation clears it."""
    try:
        return seat_files.read_text(seat.trusted / trusted_files.RECORD)
    except ERRORS:
        return None


def _launch_key(launch):
    return json.dumps((launch.pane, launch.pid, launch.start, launch.at))


def started(seat, previous, launch):
    """Tie a settled stop to the fresh launch that reached the end of startup."""
    if not previous or launch.resume is not None or launch.start is None:
        return
    try:
        with _db(seat.trusted) as db:
            if db is not None:
                db.execute('''UPDATE conversations SET successor=?, permanent=max(permanent, ?)
                              WHERE record=? AND start IS NOT NULL AND retired IS NULL''',
                           (_launch_key(launch), seat_class(seat) != 'crew', previous.strip()))
    except ERRORS:
        pass


def _confirm(seat, db, launch, record, now):
    if launch is None or launch.resume is not None or not launch.start or record is None:
        return
    # The retained join must be this fresh launch's new record, not the old pin.
    if str(record) in launch.records_before:
        return
    row = db.execute('''SELECT * FROM conversations WHERE successor=? AND record<>? AND retired IS NULL''',
                     (_launch_key(launch), str(record))).fetchone()
    if row is None:
        return
    if not _same_record(row):
        _save_hold(db, row['session'], RECORD_HOLD)
        return
    db.execute('''UPDATE conversations SET retired=?, hold=NULL, permanent=max(permanent, ?) WHERE session=?''',
               (now, seat_class(seat) != 'crew', row['session']))


def observe_successor(seat, launch):
    """Record the last join before a successor can be stopped between service ticks."""
    if launch.resume is not None or not launch.start:
        return
    try:
        with _db(seat.trusted) as db:
            if (db is not None and seat_class(seat) is not None
                    and db.execute('SELECT 1 FROM conversations WHERE successor=? AND retired IS NULL LIMIT 1',
                                   (_launch_key(launch),)).fetchone() is not None):
                _confirm(seat, db, launch, seat.lookup_record(), time.time())
    except ERRORS:
        pass


def _entry(parent, name):
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _same(parent, name, identity):
    if _identity(_entry(parent, name)) != identity:
        raise Unproved('scratch entry changed')


def _prune_tree(fd, remaining, mount, guard, depth=0):
    if depth >= DEPTH_LIMIT:
        raise Unproved('scratch depth limit')
    with os.scandir(fd) as entries:
        for entry in entries:
            if not remaining[0]:
                raise SliceEnded
            remaining[0] -= 1
            info = entry.stat(follow_symlinks=False)
            if info.st_uid != os.getuid():
                raise Unproved('scratch entry ownership unknown')
            identity = _identity(info)
            if stat.S_ISDIR(info.st_mode):
                with _directory(entry.name, parent=fd) as (child, opened):
                    if opened != identity:
                        raise Unproved('scratch directory changed')
                    def child_guard():
                        guard()
                        _same(fd, entry.name, identity)

                    _prune_tree(child, remaining, mount, child_guard, depth + 1)
                    child_guard()
                    os.rmdir(entry.name, dir_fd=fd)
            else:
                leaf = os.open(entry.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                try:
                    if _identity(os.fstat(leaf)) != identity or _mount(leaf) != mount:
                        raise Unproved('scratch entry identity unknown')
                    guard()
                    _same(fd, entry.name, identity)
                    os.unlink(entry.name, dir_fd=fd)
                finally:
                    os.close(leaf)


def _prune(seat, row):
    session = row['session']
    if _uuid(session) != session:
        raise Unproved('binding identity unknown')
    with _directory(seat.folder) as (seat_fd, _):
        with _directory(scratch.ROOT, parent=seat_fd, owned=True) as (root, root_id):
            if root_id != row['parent']:
                raise Unproved('scratch root changed')
            _binding(seat, session)
            try:
                existing = _entry(root, session)
            except FileNotFoundError:
                return  # a cut after rmdir and before the journal commit
            if _identity(existing) != row['folder']:
                raise Unproved('conversation scratch changed')
            with _directory(session, parent=root, owned=True) as (tree, identity):
                if identity != row['folder']:
                    raise Unproved('conversation scratch changed')
                def guard():
                    _same(seat_fd, scratch.ROOT, root_id)
                    _same(root, session, identity)

                _prune_tree(tree, [ENTRIES_PER_SEAT], _mount(tree), guard)
                guard()
                os.rmdir(session, dir_fd=root)


def _hold(seat):
    from .. import jail_end, relaunch_intent

    return (relaunch_intent.held(seat) or seat.route_resume_hold()
            or (jail_end.held(seat.trusted) is not None and 'sandbox stop held')
            or (relaunch_intent.pending(seat) and 'relaunch pending'))


def _candidate(db, now, cursor):
    # Take the two newest from all retirements, before filtering by age or protection.
    newest = db.execute('''SELECT retired, session FROM conversations WHERE retired IS NOT NULL
                           ORDER BY retired DESC, session DESC LIMIT 1 OFFSET 1''').fetchone()
    if newest is None:
        return None
    return db.execute('''SELECT * FROM conversations WHERE (retired, session)<(?, ?)
                         AND (retired, session)>(?, ?) AND retired<=?
                         ORDER BY retired, session LIMIT 1''',
                      (*newest, *cursor, now - KEEP_SECONDS)).fetchone()


@dataclass
class Sweep:
    seat_index: int = 0
    cursors: dict = field(default_factory=dict)

    def tick(self, service, *, now=None, on_error=None):
        names = tuple(service.ship.seats)
        if not names:
            return
        now = time.time() if now is None else now
        for _ in range(min(SEATS_PER_TICK, len(names))):
            name = names[self.seat_index % len(names)]
            self.seat_index += 1
            trusted = trusted_files.folder(service.ship.runtime, name)
            if not os.path.lexists(trusted / JOURNAL):
                continue
            try:
                with lifecycle.claim(service.ship.runtime, name):
                    self.visit(service.seat(name), now)
            except ERRORS as error:
                if on_error is not None:
                    on_error(error)

    def visit(self, seat, now):
        with _db(seat.trusted) as db:
            if db is None or getattr(seat, 'error', None) is not None or seat_class(seat) is None:
                return
            launch = seat.launched()
            record = seat.lookup_record()
            _confirm(seat, db, launch, record, now)
            if seat_class(seat) != 'crew':
                return
            row = _candidate(db, now, self.cursors.get(seat.name, (0, '')))
            if row is None:
                self.cursors.pop(seat.name, None)
                return
            session = row['session']
            if row['permanent']:
                self.cursors[seat.name] = (row['retired'], session)
                return
            if _hold(seat):
                why = 'seat lifecycle held'
            elif (record is None or str(record) == row['record'] or _uuid(record.stem) == session
                  or (launch is not None and launch.harness == 'claude' and _launch_session(launch) in (None, session))):
                why = 'active or resumable conversation cannot be ruled out'
            elif not _process_gone(row['pid'], row['start']):
                why = PROCESS_HOLD
            elif not _same_record(row):
                why = RECORD_HOLD
            else:
                why = None
                try:
                    _prune(seat, row)
                except SliceEnded:
                    return
                except Unproved as error:
                    why = str(error)
                except OSError:
                    why = 'scratch tree unreadable'
                else:
                    db.execute('DELETE FROM conversations WHERE session=?', (session,))
            if why:
                _save_hold(db, session, why)
        self.cursors[seat.name] = (row['retired'], session)


def counts(trusted):
    """Aggregate trusted lifecycle evidence for detailed status; missing evidence is unknown."""
    try:
        with _db(trusted, read_only=True) as db:
            if db is None:
                return 0, 0, 0, {}
            rows = list(db.execute('SELECT retired, permanent, hold FROM conversations LIMIT ?', (scratch.MAX_ENTRIES + 1,)))
            if len(rows) <= scratch.MAX_ENTRIES:
                retired = [row for row in rows if row['retired'] is not None]
                holds = Counter(row['hold'] for row in rows if row['hold'] is not None)
                return len(rows), len(retired), sum(row['permanent'] for row in retired), dict(holds)
    except ERRORS:
        pass
    return None, None, None, None
