"""The ship's authenticated program windows, kept beyond the one footer sample a seat overwrites.

Each entry is one tuple, a program, its exact writer version and its exact model, with the one window a footer sample
proved for it at its origin and that sample's key. The observation path takes one in only after the sample's key
matched its own source launch, record and conversation (the adapter's compaction_window), its stamp matched the
observed prefix, and the prefix was proved. A conversation summary whose own record proves the same program, version
and model may then take that window, in any conversation of any seat.

A second window for the same tuple turns the entry into a lasting conflict: no summary not already priced takes a
window from it, and none is chosen by recency. An unreadable or invalid file proves nothing and prices nothing. What
one observation saw but could not save holds that tuple for that observation (take): a conflict stays a conflict, and
a new window is uncertain and prices nothing.

The file is small and bounded (MAX_TUPLES, MAX_CONFLICT, MAX_BYTES) and read without blocking. It is rewritten whole,
under the ship's lock with a short wait, only when an entry is added or changed; a sample that adds nothing writes
nothing. Status and every reader only read it.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

FILE = 'compaction-windows.json'
LOCK = 'compaction-windows.lock'
FORMAT = 1
MAX_TUPLES = 256
MAX_CONFLICT = 8
MAX_BYTES = 256 * 1024
LOCK_WAIT = 0.1  # a sample never stalls an observation: an unsaved one only holds its tuple (take)
KEY = re.compile('[0-9a-f]{64}')


class _Held:
    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name


UNREADABLE = _Held('UNREADABLE')  # what load returns for a file that exists but proves nothing: it prices no summary
UNCERTAIN = _Held('UNCERTAIN')    # in memory only: a tuple this observation saw but could not save


def path(runtime) -> Path:
    return Path(runtime) / FILE


def _tuple(program, version, model):
    if not all(isinstance(value, str) and value for value in (program, version, model)):
        return None
    return program, version, model


def _window(value) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _entry(item):
    """One valid entry as ((program, version, model), state), where state is (window, key) or a sorted tuple of
    conflicting windows; None for anything else."""
    if not isinstance(item, dict):
        return None
    name = _tuple(item.get('program'), item.get('version'), item.get('model'))
    if name is None:
        return None
    if item.keys() == {'program', 'version', 'model', 'window', 'key'}:
        if _window(item['window']) and isinstance(item['key'], str) and KEY.fullmatch(item['key']):
            return name, (item['window'], item['key'])
        return None
    if item.keys() == {'program', 'version', 'model', 'conflict'}:
        windows = item['conflict']
        if (isinstance(windows, list) and 2 <= len(windows) <= MAX_CONFLICT and all(_window(w) for w in windows)
                and windows == sorted(set(windows))):
            return name, tuple(windows)
    return None


def load(runtime):
    """{tuple: state} from the file, {} where there is none, UNREADABLE where it proves nothing. Never blocks: the
    file is opened non-blocking and must be a regular file read whole within MAX_BYTES."""
    target = path(runtime)
    try:
        descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError:
        return UNREADABLE
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            return UNREADABLE
        chunks, size = [], 0
        while size <= MAX_BYTES:
            chunk = os.read(descriptor, MAX_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size != info.st_size or os.fstat(descriptor).st_size != info.st_size:
            return UNREADABLE  # changed while read
        data = b''.join(chunks)
    except OSError:
        return UNREADABLE
    finally:
        os.close(descriptor)
    try:
        saved = json.loads(data)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return UNREADABLE
    if (not isinstance(saved, dict) or saved.keys() != {'format', 'tuples'} or type(saved['format']) is not int
            or saved['format'] != FORMAT or not isinstance(saved['tuples'], list)
            or len(saved['tuples']) > MAX_TUPLES):
        return UNREADABLE
    found = {}
    for item in saved['tuples']:
        entry = _entry(item)
        if entry is None or entry[0] in found:
            return UNREADABLE  # one bad or repeated entry makes the whole file prove nothing
        found[entry[0]] = entry[1]
    return found


def _proved(state) -> bool:
    return isinstance(state, tuple) and len(state) == 2 and _window(state[0]) and isinstance(state[1], str)


def _conflict(state) -> bool:
    return isinstance(state, tuple) and len(state) >= 2 and all(_window(w) for w in state)


def conflicted(tuples, program, version, model) -> bool:
    """True where nothing here may price a summary of this tuple: an unreadable file, a lasting conflict, or a tuple
    this observation saw but could not save."""
    if not isinstance(tuples, dict):
        return tuples is not None  # UNREADABLE holds everything; no store at all (status) holds nothing
    state = tuples.get(_tuple(program, version, model))
    return state is UNCERTAIN or _conflict(state)


def lookup(tuples, program, version, model):
    """(window, key) for a tuple with one proved window; None for an absent, conflicting, uncertain or unreadable one."""
    if not isinstance(tuples, dict):
        return None
    name = _tuple(program, version, model)
    state = tuples.get(name) if name is not None else None
    return state if _proved(state) else None


def _merged(tuples, name, window, key):
    """TUPLES with one authenticated sample taken in, or None where nothing changes (or nothing may)."""
    state = tuples.get(name)
    if state is None:
        if len(tuples) >= MAX_TUPLES:
            return None  # bounded: a tuple beyond the bound stays unproved
        return {**tuples, name: (window, key)}
    if _proved(state):
        if state[0] == window:
            return None  # one origin key for a proved tuple: the first stays
        return {**tuples, name: tuple(sorted({state[0], window}))}
    if not _conflict(state) or window in state or len(state) >= MAX_CONFLICT:
        return None
    return {**tuples, name: tuple(sorted({*state, window}))}


def _text(tuples) -> str:
    items = []
    for (program, version, model), state in sorted(tuples.items()):
        item = dict(program=program, version=version, model=model)
        if _proved(state):
            item.update(window=state[0], key=state[1])
        else:
            item['conflict'] = list(state)
        items.append(item)
    return json.dumps(dict(format=FORMAT, tuples=items), sort_keys=True) + '\n'


def _valid(program, version, model, window, key):
    return (_tuple(program, version, model) is not None and _window(window)
            and isinstance(key, str) and KEY.fullmatch(key) is not None)


def record(runtime, program, version, model, window, key) -> bool:
    """Save one sample the caller has authenticated at its origin and checked against the observed prefix. Writes
    only on change, under the ship's lock with a short wait; an unreadable file is left as it is. True where the file
    changed. A held lock raises the lock's Busy; a failed write raises OSError."""
    if not _valid(program, version, model, window, key):
        return False
    name = (program, version, model)
    if (current := load(runtime)) is UNREADABLE or _merged(current, name, window, key) is None:
        return False  # the common case, no change, takes no lock
    from . import durable, ship_locks
    with ship_locks.held(ship_locks.path(runtime, LOCK), 'compaction windows', wait=LOCK_WAIT):
        current = load(runtime)  # again, under the lock: another writer may have changed it
        if current is UNREADABLE or (merged := _merged(current, name, window, key)) is None:
            return False
        durable.replace_file(path(runtime), _text(merged), encoding='utf-8')
    return True


def take(runtime, tuples, program, version, model, window, key):
    """TUPLES as this observation must use them once it has seen one authenticated sample: saved where it can be, and
    where it cannot, the sample still counts against the tuple for this decision. A conflict it saw stays a conflict;
    a new window it could not save is UNCERTAIN and prices nothing. Never waits long for the lock."""
    if not isinstance(tuples, dict) or not _valid(program, version, model, window, key):
        return tuples
    name = (program, version, model)
    if _merged(tuples, name, window, key) is None:
        return tuples
    from .ship import ShipError
    try:
        record(runtime, program, version, model, window, key)
    except (ShipError, OSError):
        pass  # judged below from what the file now holds
    fresh = load(runtime)
    if not isinstance(fresh, dict):
        return fresh
    unsaved = _merged(fresh, name, window, key)
    if unsaved is None:
        return fresh  # saved, by this observation or another writer
    return {**fresh, name: unsaved[name] if _conflict(unsaved[name]) else UNCERTAIN}



# A pending dispute is carried in its seat's journal until the file records it. It names a tuple the file already
# holds (a conflict is only ever found against a saved window), so there are never more than MAX_TUPLES in practice.
# More than MAX_DISPUTES is never cut short: every one is still carried, and the seat holds every new window until
# they are recorded.
MAX_DISPUTES = MAX_TUPLES


def _pair(windows):
    """Two distinct valid windows prove a disagreement; no more numbers are needed. None where they do not."""
    found = sorted({w for w in windows if _window(w)})
    return found[:2] if len(found) >= 2 else None


def recorded(tuples, name) -> bool:
    """Whether TUPLES already records NAME as a conflict: a durable conflict suffices, whatever its numbers."""
    return isinstance(tuples, dict) and _conflict(tuples.get(name))


def dispute(tuples, name, windows):
    """TUPLES with a known disagreement on NAME held for this decision. A dispute never proves a window; it only stops
    every unpriced summary of the tuple taking one."""
    if not isinstance(tuples, dict) or recorded(tuples, name):
        return tuples
    pair = _pair(windows)
    return {**tuples, name: tuple(pair) if pair else UNCERTAIN}


def settle(runtime, disputes):
    """Record pending disputes in the file: one read, and only where one is not already recorded, one lock with a
    short wait and one whole write. Returns the disputes still pending (all of them where it cannot write)."""
    current = load(runtime)
    if not isinstance(current, dict):
        return list(disputes)
    pending = [(name, pair) for name, pair in disputes if not recorded(current, name)]
    if not pending:
        return []
    from . import durable, ship_locks
    from .ship import ShipError
    try:
        with ship_locks.held(ship_locks.path(runtime, LOCK), 'compaction windows', wait=LOCK_WAIT):
            current = load(runtime)
            if not isinstance(current, dict):
                return pending
            merged = dict(current)
            for name, pair in pending:
                if not recorded(merged, name) and (name in merged or len(merged) < MAX_TUPLES):
                    merged[name] = tuple(pair)
            if merged != current:
                durable.replace_file(path(runtime), _text(merged), encoding='utf-8')
    except (ShipError, OSError):
        return pending
    current = load(runtime)
    return [(name, pair) for name, pair in pending if not recorded(current, name)]


def disputes_of(value):
    """A journal's carried disputes as ([(name, pair)], malformed): every valid one to be recorded, and whatever of
    the carry is not valid, kept as it is (the whole value where it is not a list). While anything malformed is
    carried, its caller holds every new window."""
    if value is None:
        return [], []
    if not isinstance(value, list):
        return [], [value]
    found, malformed = [], []
    for item in value:
        entry = _entry(item)
        if entry is None or not _conflict(entry[1]) or len(entry[1]) != 2:
            malformed.append(item)
        else:
            found.append((entry[0], list(entry[1])))
    return found, malformed


def dispute_items(disputes) -> list:
    return [dict(program=name[0], version=name[1], model=name[2], conflict=list(pair)) for name, pair in disputes]
