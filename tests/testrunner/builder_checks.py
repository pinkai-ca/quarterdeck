"""``run --builder-checks SITE``: a builder's run starts only on a quiet enough machine.

Opt in, and checked once, at admission: after the run holds its own slots (and after any ``--wait``), before it
recovers, reserves a run id or makes anything. A failing check refuses the run in fixed words naming the check, and
its slots are released as for any other refusal. Without the option nothing here is read.

SITE is a JSON object, read whole, naming the site's facts; every key is required and none may be empty:
  {"ship_runtime": DIR, "landing_window": FILE, "comparison_lock": FILE,
   "signing_seats": [SEAT, ...], "render_marker": FILE, "render_processes": [NAME, ...]}
Evidence that is required and cannot be read holds the run. The installed copy may be behind main only where main has
not changed the source since, proved from git and from the copy's own files (``behind``): a test-only landing needs no
sync.

During an admitted builder run, Watch reads free disk through the run's own step loop, at most once a WATCH_SECONDS.
Under 57 GiB it says once that no new builder run is admitted (admission's 65 GiB floor already refuses one). Under
53 GiB the newest builder run alone stops itself; every other run goes on, and no other run is ever signalled. Which
run is newest is told by each builder's admission stamp, kept in its slot note through every re-description; a run
that stops itself records so in the tool's folder (MARK) before it lets go of its slots.
"""
from __future__ import annotations

from datetime import datetime
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import time

from . import gitops, headroom, layout, procs
from .layout import Refused

GIB = 1024 ** 3
MEMORY_GIB = 30
DISK_GIB = 65
MAX_BUILDERS = 2
RISING_FLOOR = 0.5
KEYS = ('ship_runtime', 'landing_window', 'comparison_lock', 'signing_seats', 'render_marker', 'render_processes')
LISTS = ('signing_seats', 'render_processes')
CHECKS = ('sync', 'catch-up', 'landing window', 'comparison', 'signing run', 'builder runs', 'memory', 'render',
          'pressure', 'disk')
SLOT_CHECKS = ('signing run', 'builder runs')
BUILDER_LANES = ('fast', 'targets')  # the lanes a builder runs; 'whole' signs; any other lane, or none, is unknown
UNREADABLE = 'cannot be read'
UNPROVED = 'a slot holder cannot be proved'
PROC = Path('/proc')
LOG_CHUNK = 1 << 20
LOG_LINE_LIMIT = 1 << 20
LEDGER_TIMEOUT = 2.0
NOTICE_GIB = 57
STOP_GIB = 53
WATCH_SECONDS = 10.0
LOW = 'testrun: builder disk: under 57 GiB free; no new builder run is admitted'
SPACE_UNREADABLE = 'testrun: builder disk: free space cannot be read; this run goes on'
NEWEST_UNPROVED = 'testrun: builder disk: under 53 GiB free; the newest builder run cannot be proved; this run goes on'
NEWER_HOLDS = 'testrun: builder disk: under 53 GiB free; a newer builder run holds slots; this run waits for it'
NEWER_STOPPED = 'testrun: builder disk: under 53 GiB free; a newer builder run stopped itself; this run goes on'
UNRECORDED = 'testrun: builder disk: this run\'s stop could not be recorded'
STOPPED = 'builder disk: under 53 GiB free; the newest builder run stopped itself'
MARK = 'builder-disk-stop.json'  # in the tool's own folder: the last builder run that stopped itself for disk
MARK_LIMIT = 4096  # bytes: a whole record is about 150
NOT_INSTALLED = 'main is not installed'
DRIFTED = 'the installed copy does not match its commit'
SOURCE = 'src/quarterdeck'  # the package the install copies, and what it must still hold
COPY_MARKER = '.quarterdeck-copy.json'  # the copy root's own identity, written by the install
COPY_MARKER_LIMIT = 4096  # bytes: the marker holds a commit and an instance
RECORD_LIMIT = 262144  # bytes: the installed record, as large as the install's own reader accepts
COMMIT = re.compile(r'[0-9a-f]{40}\Z')  # a full commit id; git blob ids here are SHA-1, so a SHA-256 commit proves nothing
INSTANCE = re.compile(r'[0-9a-f]{32}\Z')
DIGEST = re.compile(r'[0-9a-f]{64}\Z')


class SiteShape(Exception):
    """The site text is JSON but does not name every required fact."""


def _text(value) -> bool:
    return isinstance(value, str) and bool(value)


def decode(raw: str | bytes) -> dict:
    """The site object shared with the landing reader, so the shape is written once.

    ``ValueError`` when it is not JSON. ``SiteShape`` when a fact is missing, extra or empty. A landing window
    that is relative or contains a NUL is the landing reader's own refusal: builder admission does not add it.
    """
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != set(KEYS)
            or not all(_text(data[key]) for key in KEYS if key not in LISTS)
            or not all(isinstance(data[key], list) and data[key] and all(map(_text, data[key])) for key in LISTS)):
        raise SiteShape('must name every site fact: ' + ', '.join(KEYS))
    return data


def site(path: str) -> dict:
    """The site's facts. Refused whole when the file cannot be read or any key is missing, extra or empty."""
    try:
        return decode(Path(path).read_text())
    except (OSError, ValueError):
        raise Refused('builder checks: the site file cannot be read') from None
    except SiteShape:
        raise Refused('builder checks: the site file must name every site fact: ' + ', '.join(KEYS)) from None


def admit(facts: dict, slot, target) -> None:
    """Refuse unless every check passes. Called while this run holds its slots."""
    failed = [f'{name}: {why}' for name, why in evaluate(facts, slot, target) if why]
    if failed:
        raise Refused('builder checks: ' + '; '.join(failed))


def evaluate(facts: dict, slot, target) -> list[tuple[str, str | None]]:
    """[(check, None when it passes, else its fixed words)], every check in CHECKS order. The slot holders are read
    last, just before the decision, so that a signer that takes a slot during the slower reads is still seen."""
    runtime = Path(facts['ship_runtime'])
    checks = {
        'sync': lambda: sync(runtime, target.project),
        'catch-up': lambda: catch_up(runtime),
        'landing window': lambda: present(facts['landing_window']) and 'a landing window is open',
        'comparison': lambda: locked(Path(facts['comparison_lock'])) and 'a comparison holds its lock',
        'memory': memory,
        'render': lambda: render(facts['render_marker'], facts['render_processes']),
        'pressure': pressure,
        'disk': lambda: disk(target.project),
    }
    results = {name: _check(checks[name]) for name in CHECKS if name not in SLOT_CHECKS}
    try:
        found = slot_holders(slot)
    except _Unproved:
        found = UNPROVED
    except Exception:  # noqa: BLE001 - required evidence that cannot be read holds
        found = UNREADABLE
    for name, decide in (('signing run', lambda: signing(found, facts['signing_seats'])),
                         ('builder runs', lambda: builders(found))):
        results[name] = found if isinstance(found, str) else _check(decide)
    return [(name, results[name]) for name in CHECKS]


def _check(reading) -> str | None:
    try:
        return reading() or None
    except Exception:  # noqa: BLE001 - required evidence that cannot be read holds
        return UNREADABLE


# -- slots ------------------------------------------------------------------------------------------------------

# The fixed words that name why a slot's holder is unproved. Of a slot file's own text, only a well-formed run id
# and seat are ever kept beside them.
CONDITIONS = ('owner', 'pid namespace', 'run', 'seat', 'admission time', 'slot count', 'lane', 'unreadable')
_RUN_ID = re.compile(r'\d{8}-\d{6}-[0-9a-f]{4}')
_SEAT = re.compile(r'[a-z][a-z0-9-]{0,31}')


def unproved_slot(index: int | None, condition: str, note=None) -> dict:
    """One unproved slot: its index (None when no one slot is to blame), its fixed condition, and the note's run id
    and seat where each is well formed."""
    if condition not in CONDITIONS:
        raise ValueError(condition)
    entry = {'slot': index, 'condition': condition}
    if isinstance(note, dict):
        for key, form in (('run', _RUN_ID), ('seat', _SEAT)):
            if type(value := note.get(key)) is str and form.fullmatch(value):
                entry[key] = value
    return entry


class _Unproved(Exception):
    """A held slot whose holder cannot be proved, named by unproved_slot."""

    def __init__(self, *slots: dict):
        super().__init__()
        self.slots = list(slots)


class _Unread(Exception):
    """The first failing slot could not be read at all: admission still calls this unreadable, not unproved. Every
    failing slot is named, as for _Unproved."""

    def __init__(self, *slots: dict):
        super().__init__()
        self.slots = list(slots)


def slot_holders(slot) -> dict[int, list[dict]]:
    """Each other run holding a slot, by owner pid, with the seat and lane of each slot it holds. This run's own slots are skipped by their
    open files. A slot is held when /proc/locks or its noted owner's own descriptors show the flock; the kernel may
    skip a /proc/locks line (layout._proc_locks), so absence there alone clears nothing. A note on a slot that neither
    shows held is stale and holds nothing. Every slot is read; each that fails is named. The first failure decides
    what is raised: _Unproved for a held slot whose holder cannot be proved, _Unread for a slot that could not be read
    at all, so that admission judges it as it did when the first failure stopped the read."""
    own = {_key(fd) for fd in slot.held}
    table = layout._flock_files()
    holders = {}
    failed, first = [], None
    for index, fd in enumerate(slot.fds, 1):
        try:
            found = _holder(index, fd, own, table)
        except _Unproved as error:
            failed += error.slots
            first = first or _Unproved
            continue
        except Exception:  # noqa: BLE001 - named by its index alone; the first failure keeps its kind
            failed.append(unproved_slot(index, 'unreadable'))
            first = first or _Unread
            continue
        if found:
            pid, entry = found
            holders.setdefault(pid, []).append(entry)
    if failed:
        raise first(*failed)
    return holders


def _holder(index, fd, own, table):
    """One slot: None when it is ours, empty and free, or a stale note on a free slot; else (pid, entry)."""
    key = _key(fd)
    if key in own:
        return None
    raw = os.pread(fd, 4096, 0)
    try:
        note = json.loads(raw) if raw.strip() else None
    except ValueError:
        raise _Unproved(unproved_slot(index, 'unreadable')) from None  # possibly a holder writing its note
    if note is None:
        if key in table:
            raise _Unproved(unproved_slot(index, 'unreadable'))
        return None
    if not isinstance(note, dict) or type(note.get('pid')) is not int:
        raise _Unproved(unproved_slot(index, 'unreadable', note))
    held = True if key in table else layout._owner_flock(note, key)
    if held is None and layout._slot_owner(note['pid']) is not None:
        # a running process that might hold it, and its descriptors cannot say
        raise _Unproved(unproved_slot(index, 'owner', note))
    if not held:
        return None  # a stale note on a free slot
    if not live_owner(note):
        raise _Unproved(unproved_slot(index, 'owner', note))
    return note['pid'], {'seat': note.get('seat'), 'lane': note.get('lane'), 'admitted': note.get('admitted')}


def _key(fd: int) -> tuple[int, int]:
    info = os.fstat(fd)
    return info.st_dev, info.st_ino


def live_owner(note: dict) -> bool:
    """The note's pid runs now, in this pid namespace, as the process the note recorded where it recorded one; a run
    just admitted records its owner only once it has a run id."""
    now = layout._slot_owner(note['pid'])
    if now is None:
        return False
    recorded = note.get('owner')
    if recorded is None:
        return 'run' in note and note['run'] is None
    return isinstance(recorded, dict) and all(recorded.get(key) == now[key] for key in ('boot', 'start'))


def signing(found: dict, seats: list[str]) -> str | None:
    """Every slot's note is read, so a multi-slot holder whose notes disagree cannot hide a signing note."""
    entries = [entry for notes in found.values() for entry in notes]
    if any(entry['seat'] in seats or entry['lane'] == 'whole' for entry in entries):
        return 'a signing run holds a slot'
    if any(entry['lane'] not in BUILDER_LANES for entry in entries):
        return 'a slot holder does not say whether it signs'
    if any(any(entry != notes[0] for entry in notes) for notes in found.values()):
        return UNPROVED  # one holder, notes that disagree
    return None


def builders(found: dict) -> str | None:
    return 'more than two builder runs would hold slots' if len(found) + 1 > MAX_BUILDERS else None


# -- the ship ---------------------------------------------------------------------------------------------------

def sync(runtime: Path, project: Path) -> str | None:
    if locked(runtime / 'locks' / 'install.lock'):
        return 'an install holds its lock'
    installed = json.loads(regular_bytes(runtime / 'installed.json', RECORD_LIMIT).decode())  # strict UTF-8
    if not isinstance(installed, dict) or 'pending' not in installed:
        raise ValueError('installed record')  # the install always writes its pending key; without it, nothing is known
    if installed.get('pending') is not None:
        return 'an install is pending'
    tip = gitops.git(project, 'rev-parse', '--verify', 'refs/heads/main^{commit}').strip()
    if installed.get('commit') == tip:
        return None
    return behind(runtime, project, installed, tip)


def behind(runtime: Path, project: Path, installed: dict, tip: str) -> str | None:
    """An installed copy behind main still serves when main has not changed its source since: the installed commit is
    a full commit and an ancestor of main, `git diff --quiet` finds no change under src between the two, and the copy's
    own good proof, its marker and every file of its package agree with that commit. Anything not proved refuses."""
    if 'format' in installed and (type(installed['format']) is not int or installed['format'] != 1):
        raise ValueError('installed format')  # as the install's own reader refuses it
    commit, fact = installed.get('commit'), installed.get('current') if 'format' in installed else None
    if (installed.get('proof') == 'failed' or not isinstance(commit, str) or not COMMIT.fullmatch(commit)
            or not good_proof(fact, commit)):
        return NOT_INSTALLED
    if not (gitops.ok(project, 'cat-file', '-e', commit + '^{commit}')
            and gitops.ok(project, 'merge-base', '--is-ancestor', commit, tip)
            and gitops.ok(project, 'diff', '--quiet', commit, tip, '--', 'src')):
        return NOT_INSTALLED
    copy = runtime / 'venv'
    package = installed_package(copy)
    if json.loads(regular_bytes(copy / COPY_MARKER, COPY_MARKER_LIMIT)) != {'commit': commit, 'instance': fact['instance']}:
        return DRIFTED
    files = inventory(package)
    digest = hashlib.sha256()  # the install's own record of the package: each .py path and its bytes, in Path order
    for path in sorted(name for name in files if name.suffix == '.py'):
        if files[path] is None:
            return DRIFTED
        digest.update(path.as_posix().encode() + b'\0' + files[path] + b'\0')
    if digest.hexdigest() != fact['package_digest']:
        return DRIFTED
    prefix = SOURCE + '/'
    committed = {name[len(prefix):]: entry for name, entry in gitops.committed(project, tip).items()
                 if name.startswith(prefix)}
    if not committed or any(mode not in ('100644', '100755') for mode, _ in committed.values()):
        return DRIFTED
    found = {path.as_posix(): None if data is None else gitops.blob_sha(data) for path, data in files.items()}
    return None if found == {name: sha for name, (_, sha) in committed.items()} else DRIFTED


def good_proof(fact, commit: str) -> bool:
    """The copy's recorded proof, as the install's own reader accepts a proved copy: this commit, a ref, a zoned time,
    a good proof, its instance, its package digest and whether it has the laws."""
    if not isinstance(fact, dict) or not isinstance(fact.get('at'), str):
        return False
    try:
        zoned = datetime.fromisoformat(fact['at']).tzinfo is not None
    except ValueError:
        return False
    return (zoned and fact.get('commit') == commit and isinstance(fact.get('ref'), str) and bool(fact['ref'])
            and fact.get('proof') == 'good' and isinstance(fact.get('instance'), str)
            and INSTANCE.fullmatch(fact['instance']) is not None and isinstance(fact.get('package_digest'), str)
            and DIGEST.fullmatch(fact['package_digest']) is not None and type(fact.get('have_laws')) is bool)


def installed_package(copy: Path) -> Path:
    """The copy's one package folder, found without importing it, with no link anywhere on the way to it."""
    def real(path: Path) -> Path:
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError('not a directory')
        return path
    with os.scandir(real(real(copy) / 'lib')) as entries:
        versions = [Path(entry.path) for entry in entries if entry.name.startswith('python')]
    if len(versions) != 1:
        raise ValueError('installed package')
    return real(real(real(versions[0]) / 'site-packages') / Path(SOURCE).name)


def inventory(package: Path) -> dict[PurePosixPath, bytes | None]:
    """{path: bytes} for every entry of the package but folders, Python's own caches aside, and None for anything that
    is not a regular file. A folder that cannot be listed raises: no part of the package goes unseen."""
    files: dict[PurePosixPath, bytes | None] = {}
    pending = [(package, PurePosixPath())]
    while pending:
        folder, relative = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    if entry.name != '__pycache__':
                        pending.append((Path(entry.path), relative / entry.name))
                else:
                    files[relative / entry.name] = regular_bytes(Path(entry.path)) if stat.S_ISREG(mode) else None
    return files


def regular_bytes(path: Path, limit: int | None = None) -> bytes:
    """A regular file's bytes, opened without following a link or waiting on a device; anything else raises."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('not a regular file')
        chunks, size = [], 0
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
            size += len(chunk)
            if limit is not None and size > limit:
                raise ValueError('too large')
    finally:
        os.close(fd)
    return b''.join(chunks)


def catch_up(runtime: Path) -> str | None:
    reason = _accounting_proof(runtime / 'log' / 'service.jsonl')
    if reason:
        return reason
    flag = pending(runtime / 'ledger.sqlite')  # a catch-up can begin again with no new start line
    if flag is None:
        return 'the ledger\'s pending flag is unknown'
    return 'the ledger shows a catch-up pending' if flag else None


def _accounting_proof(path: Path) -> str | None:
    """Read newest first, pairing jobs only until a complete proof or the latest service start."""
    # A scoped retry can settle a full pass without announcing catch-up. Switch to the settled line when
    # accounting separates settlement from the quiet gate's caught-up announcement.
    newer = None  # the next job in time, already paired on the way back
    ending = reset = None
    for row in _service_events(path):
        event = row['event']
        if event == 'start':
            if ending is not None:
                return 'an accounting job end has no matching start'
            if newer is not None:
                return 'no full accounting job has ended since the service started'
            return 'accounting has not caught up since the service started'
        if event == 'accounting-caught-up':
            if ending is not None:
                return 'an accounting job end has no matching start'
            return None
        if event not in ('accounting-job-start', 'accounting-job-end', 'accounting-job-reset'):
            continue
        job = row.get('job')
        if type(job) is not int or job <= 0:
            return 'the accounting job number is invalid'
        if newer is not None and job >= newer:
            return 'the accounting job rows do not match'
        if event == 'accounting-job-reset':
            seats = row.get('seats')
            if reset is not None or 'error' in row:
                return 'the accounting job reset is unproved'
            if row.get('reason') == 'full-scan-due':
                # The driver abandons a scoped job without an end. Only a later good end lets us pass it.
                if ending is not None or seats != []:
                    return 'the accounting job reset is unproved'
                if newer is None:
                    return 'no accounting job has ended since the reset'
                ending, reset = job, 'abandoned'
            else:
                # Invalid seats are logged before the normal end. Keep that end paired with its own start.
                if 'reason' in row or not isinstance(seats, list) or not seats or not all(map(_text, seats)):
                    return 'the accounting job reset is unproved'
                if ending != job:
                    return 'the accounting job rows do not match'
                reset = 'retry'
            continue
        if event == 'accounting-job-end':
            if ending is not None:
                return 'the accounting job rows do not match'
            if type(row.get('pending')) is not bool or 'error' in row:
                return 'the accounting job end is unproved'
            if newer is None and row['pending']:
                return 'the latest accounting job ended pending'
            ending = job
            continue
        if ending is None:
            return 'an accounting job has no end'
        if ending != job:
            return 'the accounting job rows do not match'
        scope = row.get('scope')
        if 'scope' in row and scope is None:
            if reset == 'abandoned':
                return 'the accounting job reset is unproved'
            return None  # a paired full end and the latest end was clear, possibly on a scoped retry
        if not isinstance(scope, list) or not all(map(_text, scope)):
            return 'the accounting job scope is unproved'
        newer, ending, reset = job, None, None
    if newer is not None or ending is not None:
        return 'the service log shows no start'
    return 'the service log shows no start or catch-up'


def _service_events(path: Path):
    """Read backwards in bounded blocks. A broken line cannot uncover an older proof."""
    with path.open('rb') as log:
        position = log.seek(0, os.SEEK_END)
        tail = b''
        while position > 0:
            step = min(LOG_CHUNK, position)
            position -= step
            log.seek(position)
            lines = (log.read(step) + tail).split(b'\n')
            tail = lines.pop(0) if position > 0 else b''
            for line in reversed(lines):
                if len(line) > LOG_LINE_LIMIT:
                    raise ValueError('service line too long')
                if not line.strip():
                    continue
                entry = json.loads(line.decode())
                if not isinstance(entry, dict) or not _text(entry.get('event')):
                    raise ValueError('service event')
                yield entry
            # The partial line precedes every row in this block. Check it only if we still need older rows.
            if len(tail) > LOG_LINE_LIMIT:
                raise ValueError('service line too long')


def pending(path: Path) -> bool | None:
    """The ledger's accounting_progress.pending, literally: True for 1, False for 0, None for no table, no row or any
    other value. Opened read-only with a short busy timeout; a ledger that cannot be opened raises."""
    if not path.is_file():
        raise FileNotFoundError(path.name)
    db = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=LEDGER_TIMEOUT)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='accounting_progress'").fetchone():
            return None
        row = db.execute('SELECT pending FROM accounting_progress WHERE singleton=1').fetchone()
    finally:
        db.close()
    value = row[0] if row is not None else None
    return value == 1 if type(value) is int and value in (0, 1) else None


# -- files, locks and processes ---------------------------------------------------------------------------------

def present(path: str) -> bool:
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def locked(path: Path) -> bool:
    """Whether another holds an exclusive flock on this file: a brief nonblocking shared flock on a separate read-only
    descriptor, released at once. A missing file is not held."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('not a regular file')
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def render(marker: str, names: list[str]) -> str | None:
    if present(marker):
        return 'a graphics card is lent for a render'
    wanted = [name.lower() for name in names]
    for entry in os.scandir(PROC):
        if not entry.name.isdecimal():
            continue
        try:
            comm = (PROC / entry.name / 'comm').read_text().strip().lower()
        except (FileNotFoundError, ProcessLookupError):
            continue  # ended while being read
        if comm.startswith(tuple(wanted)):
            return 'a render program is running'
    return None


# -- capacity ---------------------------------------------------------------------------------------------------

def memory() -> str | None:
    amount, unit = headroom.field(headroom.read(PROC / 'meminfo'), 'MemAvailable:')
    if unit != 'kB':
        raise ValueError('MemAvailable unit')
    return 'under 30 GiB available' if headroom.number(amount) * 1024 < MEMORY_GIB * GIB else None


def pressure() -> str | None:
    some, = [line.split()[1:] for line in headroom.read(PROC / 'pressure' / 'memory').splitlines()
             if line.split()[:1] == ['some']]
    values = dict(pair.split('=', 1) for pair in some)
    avg10, avg60 = float(values['avg10']), float(values['avg60'])
    if not all(math.isfinite(value) and value >= 0 for value in (avg10, avg60)):
        raise ValueError('pressure average')
    return 'memory pressure is rising' if avg10 > avg60 and avg10 >= RISING_FLOOR else None


def free_bytes(path: Path) -> int:
    info = os.statvfs(path)
    return info.f_bavail * info.f_frsize


def disk(project: Path) -> str | None:
    return 'under 65 GiB free' if free_bytes(project) < DISK_GIB * GIB else None


# -- disk during the run ----------------------------------------------------------------------------------------

def _positive(value) -> bool:
    return type(value) is int and value > 0


class Watch:
    """Free disk during an admitted builder run, read by the run's own step loop through check().

    Each reading under STOP_GIB, until the crossing is decided: while a newer stamped builder run holds slots, or a
    holder cannot be proved, this run waits. Once none does, it goes on if a newer run recorded a stop for disk since
    this episode began (free space last read NOTICE_GIB or more, or else since this run's admission), and otherwise it
    records its own stop and stops itself. So a newer run that ends normally shields nobody, and a newer run that
    stops for the crossing and leaves before this run looks never makes it stop too: its record is written before
    its slots are released. The next crossing is armed only once free space reads NOTICE_GIB or more again.

    One double stop is known and accepted: a stopping run whose record cannot be written says UNRECORDED and still
    stops, and if it releases its slots before an older run looks, that run finds no record and stops as well. It
    takes a failed write of that small record, and costs one extra stopped builder run."""

    def __init__(self, slot, admitted: int, project: Path, *, pid: int | None = None, clock=time.monotonic,
                 ns=time.monotonic_ns, say=print):
        self.slot, self.project, self.clock, self.ns, self.say = slot, project, clock, ns, say
        self.own = (admitted, os.getpid() if pid is None else pid)  # ties: the higher pid is the newer
        try:
            self.boot = procs.boot_id()
        except OSError:
            self.boot = None  # no record of another run can then be matched: this run waits rather than stop
        self.episode = admitted
        self.next = None
        self.armed = True
        self.said: set[str] = set()

    def check(self) -> str | None:
        """None, or the stop note when this run is to stop itself."""
        now = self.clock()
        if self.next is not None and now < self.next:
            return None
        self.next = now + WATCH_SECONDS
        try:
            free = free_bytes(self.project)
        except OSError:
            self._once(SPACE_UNREADABLE)
            return None
        if free >= NOTICE_GIB * GIB:
            self.armed, self.said, self.episode = True, set(), self.ns()
            return None
        self._once(LOW)
        if free >= STOP_GIB * GIB or not self.armed:
            return None
        newer = self._newer_holds()  # read before the record: a newer run records its stop before it lets go
        if newer is None:
            self._once(NEWEST_UNPROVED)
            return None
        if newer:
            self._once(NEWER_HOLDS)
            return None
        stopped = self._newer_stopped()
        if stopped is None:
            self._once(NEWEST_UNPROVED)
            return None
        self.armed = False
        if stopped:
            self._once(NEWER_STOPPED)
            return None
        try:
            layout.write_json(self.slot.root.fd, MARK, {'admitted': self.own[0], 'pid': self.own[1],
                                                        'boot': self.boot, 'at': self.ns()})
        except OSError:
            self._once(UNRECORDED)
        return STOPPED

    def _newer_holds(self) -> bool | None:
        """Whether a builder run admitted after this one holds a slot; None when that cannot be proved. A holder with
        no stamp on any of its slots is not a watched builder run (a signing run, an ordinary run, a clean) and never
        counts; a stamp that is not a positive integer, or slots of one holder that disagree on it, cannot be proved."""
        try:
            found = slot_holders(self.slot)
        except Exception:  # noqa: BLE001 - a holder that cannot be proved
            return None
        newer = False
        for pid, notes in found.items():
            stamps = [entry['admitted'] for entry in notes]
            if all(stamp is None for stamp in stamps):
                continue
            if not all(_positive(stamp) for stamp in stamps):
                return None  # absent beside present, or not a positive integer (true, 1.0, a list): checked first
            if len(set(stamps)) != 1:
                return None
            newer = newer or (stamps[0], pid) > self.own
        return newer

    def _newer_stopped(self) -> bool | None:
        """Whether the record names a newer run's stop for disk in this episode, on this boot; None when it cannot be
        read or is not whole: read without blocking, bounded, as this user's regular file of the tool's format, with a
        usable boot, a positive stamp and pid, and its stop no earlier than its own admission."""
        if self.boot is None:
            return None
        try:
            mark = layout.read_json(self.slot.root.fd, MARK, MARK, limit=MARK_LIMIT)
        except (OSError, layout.Refused):
            return None
        if mark is None:
            return False
        boot, stamp, pid, at = (mark.get(key) for key in ('boot', 'admitted', 'pid', 'at'))
        if not (_text(boot) and _positive(stamp) and _positive(pid) and type(at) is int and at >= stamp):
            return None
        return boot == self.boot and at >= self.episode and (stamp, pid) > self.own

    def _once(self, words: str) -> None:
        if words not in self.said:
            self.said.add(words)
            self.say(words, flush=True)
