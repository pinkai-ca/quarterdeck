"""The ship's authenticated program windows, kept beyond the one footer sample a seat overwrites.

Each entry is one tuple, a program, its exact writer version and its exact model as both ends spell it, with the one
window a footer sample proved for it at its origin, that sample's key and the seat whose sample it was. The
observation path takes one in only after the sample's key matched its own source launch, record and conversation
(the adapter's compaction_window), its stamp matched the observed prefix, and the prefix was proved. A conversation
summary whose own record proves the same program, version and model may then take that window, in any conversation
of any seat. No other setting is part of the tuple: no selector shared by both ends is proved (see the change's
findings), and the window itself never splits a tuple.

A tuple becomes a lasting Conflict on either of two kinds of evidence, kept apart: a second authenticated window
(each distinct window with the seat that first proved it, the first included), or a summary whose own proved size
strictly exceeds a window the tuple would supply (the size with the seat that reported it, beside that window and its
origin). A size is evidence against a window, never a window. No summary not already priced takes a window from a
conflict, and none is chosen by recency. An unreadable or invalid file proves nothing and prices nothing. What one
observation saw but could not save holds that tuple for that observation (take); a disagreement is then carried in the
seat's journal in its minimal form, until the file records it (settle).

The file is small and bounded (MAX_TUPLES, MAX_CONFLICT, MAX_BYTES, the encoded size checked before every write) and
read without blocking. It is rewritten whole, under the ship's lock with a short wait, only when an entry is added or
changed. Status and every detailed reading only read it (held).
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

FILE = 'compaction-windows.json'
LOCK = 'compaction-windows.lock'
FORMAT = 1
MAX_TUPLES = 256
MAX_CONFLICT = 8
MAX_BYTES = 256 * 1024
LOCK_WAIT = 0.1  # a sample never stalls an observation: an unsaved one only holds its tuple (take)
KEY = re.compile('[0-9a-f]{64}')
SEAT = re.compile('[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
# A pending dispute names a tuple the file already holds or a window this seat armed, so there are never more than
# MAX_TUPLES in practice. More are never cut short: all are carried, and the seat holds every new window until they
# are recorded.
MAX_DISPUTES = MAX_TUPLES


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


def _number(value) -> bool:
    return type(value) is int and 0 < value <= 2**63 - 1


def _seat(value) -> bool:
    return isinstance(value, str) and SEAT.fullmatch(value) is not None


def _pairs(items):
    """Distinct-by-number (number, seat) pairs, the first seat kept for each number, sorted by number."""
    first = {}
    for number, seat in items:
        first.setdefault(number, seat)
    return tuple(sorted(first.items()))


@dataclass(frozen=True)
class Conflict:
    """A tuple no unpriced summary may take a window from. WINDOWS: authenticated (window, origin seat) pairs. SIZES:
    (size, reporting seat) pairs of summaries whose own proved size strictly exceeds a window listed here."""
    windows: tuple
    sizes: tuple = ()

    @staticmethod
    def of(windows, sizes=()):
        """The canonical Conflict of these pairs, or None where they prove none."""
        windows = _pairs((w, s) for w, s in windows if _number(w) and _seat(s))[:MAX_CONFLICT]
        sizes = tuple(p for p in _pairs((n, s) for n, s in sizes if _number(n) and _seat(s))
                      if windows and p[0] > windows[0][0])[:MAX_CONFLICT]
        if len(windows) >= 2 or (windows and sizes):
            return Conflict(windows, sizes)
        return None

    def minimal(self):
        """The least evidence that still proves it, for a seat's carry: two windows, or one window and one size that
        exceeds it."""
        if len(self.windows) >= 2:
            return Conflict(self.windows[:2])
        return Conflict(self.windows[:1], self.sizes[:1])

    def merged(self, other):
        return Conflict.of([*self.windows, *other.windows], [*self.sizes, *other.sizes]) or self


def _proved(state) -> bool:
    return (isinstance(state, tuple) and len(state) == 3 and _number(state[0]) and isinstance(state[1], str)
            and _seat(state[2]))


def _conflict(state) -> bool:
    return isinstance(state, Conflict)


def _items(value, field, bound):
    """A file's list of {field, seat} pairs, exactly canonical (distinct, in order), or None."""
    if not isinstance(value, list) or len(value) > bound:
        return None
    pairs = []
    for part in value:
        if (not isinstance(part, dict) or part.keys() != {field, 'seat'} or not _number(part[field])
                or not _seat(part['seat'])):
            return None
        pairs.append((part[field], part['seat']))
    return tuple(pairs) if _pairs(pairs) == tuple(pairs) else None


def _entry(item, *, minimal=False):
    """One valid entry as ((program, version, model), state); None for anything else. MINIMAL: a carried dispute,
    which must be exactly two windows, or one window and one size that exceeds it."""
    if not isinstance(item, dict):
        return None
    name = _tuple(item.get('program'), item.get('version'), item.get('model'))
    if name is None:
        return None
    if not minimal and item.keys() == {'program', 'version', 'model', 'window', 'key', 'seat'}:
        if _number(item['window']) and isinstance(item['key'], str) and KEY.fullmatch(item['key']) \
                and _seat(item['seat']):
            return name, (item['window'], item['key'], item['seat'])
        return None
    if item.keys() == {'program', 'version', 'model', 'conflict', 'exceeded'}:
        windows = _items(item['conflict'], 'window', MAX_CONFLICT)
        sizes = _items(item['exceeded'], 'size', MAX_CONFLICT)
        if windows is None or sizes is None:
            return None
        found = Conflict.of(windows, sizes)
        if found is None or found != Conflict(windows, sizes):
            return None  # every listed size must exceed a listed window, and nothing may be repeated
        if minimal and found != found.minimal():
            return None
        return name, found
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
    return (state[0], state[1]) if _proved(state) else None


def origin(tuples, name):
    """(window, origin seat) of NAME's one proved window, for evidence against it; None otherwise."""
    state = tuples.get(name) if isinstance(tuples, dict) else None
    return (state[0], state[2]) if _proved(state) else None


def recorded(tuples, name) -> bool:
    """Whether TUPLES already records NAME as a conflict: a durable conflict suffices, whatever its evidence."""
    return isinstance(tuples, dict) and _conflict(tuples.get(name))


def _merged(tuples, name, window, key, seat):
    """TUPLES with one authenticated sample taken in, or None where nothing changes (or nothing may). A further
    distinct window joins a conflict, with its seat, up to MAX_CONFLICT, as evidence only: a conflict holds already."""
    state = tuples.get(name)
    if state is None:
        if len(tuples) >= MAX_TUPLES:
            return None  # bounded: a tuple beyond the bound stays unproved
        return {**tuples, name: (window, key, seat)}
    if _proved(state):
        if state[0] == window:
            return None  # one origin key for a proved tuple: the first stays
        return {**tuples, name: Conflict.of([(state[0], state[2]), (window, seat)])}
    if (not _conflict(state) or any(w == window for w, _ in state.windows)
            or len(state.windows) >= MAX_CONFLICT):
        return None
    return {**tuples, name: state.merged(Conflict.of([*state.windows, (window, seat)]) or state)}


def _text(tuples) -> str:
    items = []
    for (program, version, model), state in sorted(tuples.items()):
        item = dict(program=program, version=version, model=model)
        if _proved(state):
            item.update(window=state[0], key=state[1], seat=state[2])
        else:
            item.update(conflict=[dict(window=w, seat=s) for w, s in state.windows],
                        exceeded=[dict(size=n, seat=s) for n, s in state.sizes])
        items.append(item)
    return json.dumps(dict(format=FORMAT, tuples=items), sort_keys=True) + '\n'


def _write(runtime, tuples) -> bool:
    """Replace the file with TUPLES, only within its encoded bound: a larger one is never written."""
    text = _text(tuples)
    if len(text.encode('utf-8')) > MAX_BYTES:
        return False
    from . import durable
    durable.replace_file(path(runtime), text, encoding='utf-8')
    return True


def _valid(program, version, model, window, key, seat):
    return (_tuple(program, version, model) is not None and _number(window)
            and isinstance(key, str) and KEY.fullmatch(key) is not None and _seat(seat))


def record(runtime, program, version, model, window, key, seat) -> bool:
    """Save one sample the caller has authenticated at its origin (SEAT's own) and checked against the observed
    prefix. Writes only on change, under the ship's lock with a short wait; an unreadable file is left as it is. True
    where the file changed. A held lock raises the lock's Busy; a failed write raises OSError."""
    if not _valid(program, version, model, window, key, seat):
        return False
    name = (program, version, model)
    if (current := load(runtime)) is UNREADABLE or _merged(current, name, window, key, seat) is None:
        return False  # the common case, no change, takes no lock
    from . import ship_locks
    with ship_locks.held(ship_locks.path(runtime, LOCK), 'compaction windows', wait=LOCK_WAIT):
        current = load(runtime)  # again, under the lock: another writer may have changed it
        if current is UNREADABLE or (merged := _merged(current, name, window, key, seat)) is None:
            return False
        return _write(runtime, merged)


def take(runtime, tuples, program, version, model, window, key, seat):
    """TUPLES as this observation must use them once it has seen one authenticated sample: saved where it can be, and
    where it cannot, the sample still counts against the tuple for this decision. A conflict it saw stays a conflict;
    a new window it could not save is UNCERTAIN and prices nothing. Never waits long for the lock."""
    if not isinstance(tuples, dict) or not _valid(program, version, model, window, key, seat):
        return tuples
    name = (program, version, model)
    if _merged(tuples, name, window, key, seat) is None:
        return tuples
    from .ship import ShipError
    try:
        record(runtime, program, version, model, window, key, seat)
    except (ShipError, OSError):
        pass  # judged below from what the file now holds
    fresh = load(runtime)
    if not isinstance(fresh, dict):
        return fresh
    unsaved = _merged(fresh, name, window, key, seat)
    if unsaved is None:
        return fresh  # saved, by this observation or another writer
    return {**fresh, name: unsaved[name] if _conflict(unsaved[name]) else UNCERTAIN}


# ----------------------------------------------------------------------------------------- disputes carried by a seat

def dispute(tuples, name, found):
    """TUPLES with a known disagreement FOUND (a Conflict) on NAME held for this decision. A dispute never proves a
    window; it only stops every unpriced summary of the tuple taking one."""
    if not isinstance(tuples, dict) or recorded(tuples, name):
        return tuples
    return {**tuples, name: found.minimal()}


def settle(runtime, disputes):
    """Record pending disputes, [(name, Conflict)], in the file: one read, and only where one is not already recorded,
    one lock with a short wait and one whole write within the encoded bound. Returns the disputes still pending (all
    of them where it cannot write)."""
    current = load(runtime)
    if not isinstance(current, dict):
        return list(disputes)
    pending = [(name, found.minimal()) for name, found in disputes if not recorded(current, name)]
    if not pending:
        return []
    from . import ship_locks
    from .ship import ShipError
    try:
        with ship_locks.held(ship_locks.path(runtime, LOCK), 'compaction windows', wait=LOCK_WAIT):
            current = load(runtime)
            if not isinstance(current, dict):
                return pending
            merged = dict(current)
            for name, found in pending:
                if not recorded(merged, name) and (name in merged or len(merged) < MAX_TUPLES):
                    merged[name] = found
            if merged != current:
                _write(runtime, merged)
    except (ShipError, OSError):
        return pending
    current = load(runtime)
    return [(name, found) for name, found in pending if not recorded(current, name)]


def disputes_of(value):
    """A journal's carried disputes as ([(name, Conflict)], malformed): every valid minimal one to be recorded, and
    whatever of the carry is not valid, kept as it is (the whole value where it is not a list). While anything
    malformed is carried, its caller holds every new window."""
    if value is None:
        return [], []
    if not isinstance(value, list):
        return [], [value]
    found, malformed = [], []
    for item in value:
        entry = _entry(item, minimal=True)
        if entry is None:
            malformed.append(item)
        else:
            found.append(entry)
    return found, malformed


def dispute_items(disputes) -> list:
    """The journal's form of DISPUTES, each minimal and canonical, exactly as disputes_of reads it back."""
    items = []
    for (program, version, model), found in disputes:
        least = found.minimal()
        items.append(dict(program=program, version=version, model=model,
                          conflict=[dict(window=w, seat=s) for w, s in least.windows],
                          exceeded=[dict(size=n, seat=s) for n, s in least.sizes]))
    return items


# ---------------------------------------------------------------------------------------------------- detailed view

def held(tuples, carried, name):
    """What holds NAME for a detailed reading, read-only: ('recorded', Conflict) for the file's lasting conflict,
    ('pending', Conflict) for a disagreement this seat still carries, 'unreadable' where the file proves nothing, or
    None. Nothing private and no key."""
    if tuples is UNREADABLE:
        return 'unreadable'
    if recorded(tuples, name):
        return 'recorded', tuples[name]
    for other, found in carried:
        if other == name:
            return 'pending', found
    return None
