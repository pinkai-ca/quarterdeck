"""Finished inbox-watch markers, moved unchanged out of the delivery attempts folder.

An admitted watch registration writes ``post/attempts/.watch-<generation>-unoffered``, and the first attempt
opened for that generation renames it to ``-offered``. Four readers look for a marker, and none of them looks
anywhere else for it:

- the next registration of its seat reads the canonical generation's marker, to tell generations apart;
- retain_binding reads the canonical generation's marker, under post admission, to bind its acknowledgement;
- begin_attempt renames the marker of the generation an attempt is opened for, under the attempts lock: the
  canonical one (a brokered offer), or the live watcher's own (a waiting watch, under post admission);
- the native record reader (claude_watch._no_offer) reads the unoffered marker and asks whether the offered name
  exists, for every generation a durable watch binding names. A binding outlives its watch.

So a marker is finished only when its generation is no longer canonical and a newer canonical generation has
superseded it, its original watcher has ended, and no binding, pending offer, open watch evidence or retirement
warning names it. Nothing else reads it. Such a marker moves, under the same name and with its original bytes, to
``post/retired/watch-markers``; every other marker stays where it is, and no reader changes. The move is one
no-replace rename, as post retirement's are: a cut leaves the marker under one name or the other, never both, and,
as there, power-loss persistence is left to the operating system. Every reading here is
complete or holds: a link, an unreadable or malformed file, a conflicting pair or an archive collision holds its
marker, and an incomplete dependency reading holds every marker. Decisions are made again under the seat's
lifecycle claim, its post admission and the attempts lock, taken in that order. A pass is bounded in markers and
in time, resumes from a cursor, and logs counts only.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from datetime import datetime
import errno
import json
import os
from pathlib import Path
import re
import stat
import time

from . import post_dir, ship_locks
from .ship import ShipError


NAME = re.compile(r'\.watch-([0-9a-f]{32})-(unoffered|offered)')
HEX = re.compile(r'[0-9a-f]{32}')
FIELDS = frozenset(('seat', 'generation', 'launch', 'watch', 'process_start', 'launch_at', 'launch_pid',
                    'launch_pane', 'launch_pool', 'launch_harness', 'previous'))
MARKER_BOUND = 4096       # inbox_watch.EVIDENCE_BOUND: the bound every marker reader keeps
SEAT_BOUND = 4096         # a seat's watch-generation or watch-retirement.json
OFFER_BOUND = 1 << 20
BATCH = 200               # marker generations examined in one pass
SECONDS = 0.5             # wall time of one pass, past which it pauses at its cursor
INTERVAL = 300.0
ARCHIVE = ('retired', 'watch-markers')
REASONS = ('current', 'running', 'not_superseded', 'cited', 'conflict', 'collision', 'unreadable', 'malformed',
           'unsafe', 'incomplete', 'busy')


class Hold(Exception):
    """One generation's marker stays where it is, for the named reason."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def archive(runtime: Path) -> Path:
    return runtime.joinpath('post', *ARCHIVE)


# -- readings outside runtime/post, never following a link ---------------------------------------------------------


def _open_dir(parent, name):
    """A real directory under an opened one; a link or a non-directory is unsafe, a missing one is None."""
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise Hold('unsafe')
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise Hold('unsafe') from None
        raise


def _walk(runtime: Path, parts):
    """An opened real directory at runtime/<parts>, or None where one is missing. The caller closes it."""
    descriptor = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for name in parts:
            child = _open_dir(descriptor, name)
            os.close(descriptor)
            descriptor = child
            if descriptor is None:
                return None
        found, descriptor = descriptor, None
        return found
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _read_file(runtime: Path, parts, bound):
    """A whole regular file at runtime/<parts>, or None where it is missing."""
    folder = _walk(runtime, parts[:-1])
    if folder is None:
        return None
    try:
        try:
            info = os.stat(parts[-1], dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise Hold('unsafe')
        if info.st_size > bound:
            raise Hold('malformed')
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or not stat.S_ISREG(opened.st_mode):
                raise Hold('unsafe')
            data = os.read(descriptor, bound + 1)
            if len(data) != opened.st_size or len(data) > bound:
                raise Hold('unreadable')
            return data
        finally:
            os.close(descriptor)
    finally:
        os.close(folder)


def _entries(descriptor):
    return [(name, os.stat(name, dir_fd=descriptor, follow_symlinks=False).st_mode)
            for name in sorted(os.listdir(descriptor))]


def bound_generations(runtime: Path):
    """Every generation a durable watch binding names: runtime/trusted/<seat>/watch-bindings/<record>/<gen>.json.

    claude_watch.bindings_path is the only place a binding is written or read, and its reader resolves the marker
    from that folder's runtime. A name counts whatever its kind; a link anywhere on the way makes the reading
    incomplete, which is None."""
    found = set()
    try:
        trusted = _walk(runtime, ('trusted',))
        if trusted is None:
            return found
        try:
            for seat, mode in _entries(trusted):
                if stat.S_ISLNK(mode):
                    return None
                if not stat.S_ISDIR(mode):
                    continue
                seat_dir = _open_dir(trusted, seat)
                if seat_dir is None:
                    return None  # it was listed and is gone: the reading is not whole
                try:
                    bindings = _open_dir(seat_dir, 'watch-bindings')
                    if bindings is None:
                        continue
                    try:
                        for record, kind in _entries(bindings):
                            if stat.S_ISLNK(kind):
                                return None
                            if not stat.S_ISDIR(kind):
                                continue
                            folder = _open_dir(bindings, record)
                            if folder is None:
                                return None
                            try:
                                found.update(name[:-5] for name in os.listdir(folder) if name.endswith('.json'))
                            finally:
                                os.close(folder)
                    finally:
                        os.close(bindings)
                finally:
                    os.close(seat_dir)
        finally:
            os.close(trusted)
    except (OSError, Hold):
        return None
    return found


def pending_generations(runtime: Path):
    """Generations an open offer or unpruned watch evidence names; None where either cannot be read whole."""
    found = set()
    try:
        try:
            found.update(name for name, _ in post_dir.list_children(runtime / 'post' / 'watch-evidence'))
        except FileNotFoundError:
            pass
        try:
            offers = post_dir.list_children(runtime / 'post' / 'watch-offers')
        except FileNotFoundError:
            offers = []
        for name, mode in offers:
            if not name.endswith('.json'):
                continue
            if not stat.S_ISREG(mode):
                return None
            data = json.loads(post_dir.read_bytes(runtime / 'post' / 'watch-offers' / name, limit=OFFER_BOUND))
            if not isinstance(data, dict) or not isinstance(data.get('generation'), str):
                return None
            found.add(data['generation'])
    except (OSError, ShipError, ValueError, UnicodeError, RecursionError):
        return None
    return found


def _seat(runtime: Path, seat: str):
    """The seat's canonical generation and the generations its retirement warning names."""
    raw = _read_file(runtime, ('seats', seat, 'watch-generation'), SEAT_BOUND)
    if raw is None:
        raise Hold('not_superseded')
    try:
        canonical = raw.decode('ascii').strip()
    except UnicodeError:
        raise Hold('not_superseded') from None
    if HEX.fullmatch(canonical) is None:
        raise Hold('not_superseded')
    cited = set()
    warning = _read_file(runtime, ('seats', seat, 'watch-retirement.json'), SEAT_BOUND)
    if warning is not None:
        try:
            data = json.loads(warning)
            cited.add(data['generation'])
        except (ValueError, UnicodeError, TypeError, KeyError, RecursionError):
            raise Hold('cited') from None  # a warning that cannot be read could name any generation
    return canonical, cited


# -- the marker itself -----------------------------------------------------------------------------------------------


def _registered(data):
    pid, at = data['watch'].split()
    if not pid.isascii() or not pid.isdigit() or not 0 < int(pid) <= 2**31 - 1:
        raise ValueError('watch pid')
    moment = datetime.fromisoformat(at)
    if moment.utcoffset() is None:
        raise ValueError('untimed watch')
    return int(pid), moment


def read_marker(runtime: Path, generation: str, names):
    """The one marker of this generation in the attempts folder: its name, bytes, stamp and fields."""
    if len(names) != 1:
        raise Hold('conflict')
    name = names[0]
    path = runtime / 'post' / 'attempts' / name
    try:
        info = post_dir.metadata(path)
        if info is None:
            raise Hold('unreadable')
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Hold('unsafe')
        raw = post_dir.read_bytes(path, limit=MARKER_BOUND)
        after = post_dir.metadata(path)
    except post_dir.ReadLimit:
        raise Hold('malformed') from None
    except post_dir.NotRegular:
        raise Hold('unsafe') from None
    except ShipError as error:
        raise Hold('unsafe' if post_dir.LINK_HELD in str(error) else 'unreadable') from None
    except OSError:
        raise Hold('unreadable') from None
    stamp = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
    if after is None or stamp(after) != stamp(info) or len(raw) != info.st_size:
        raise Hold('unreadable')
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != FIELDS or data['generation'] != generation
                or not isinstance(data['seat'], str) or not post_dir._plain_name(data['seat'])
                or not isinstance(data['process_start'], str) or re.fullmatch(r'[0-9]+', data['process_start']) is None):
            raise ValueError('marker fields')
        pid, registered = _registered(data)
    except (ValueError, UnicodeError, TypeError, AttributeError, RecursionError):
        raise Hold('malformed') from None
    return name, raw, stamp(info), data, pid, registered


def _watch_ended(pid, start):
    from .harness.claude_watch import _watch_ended
    return _watch_ended(pid, start)  # the same ruling the record reader makes of the same saved process


def classify(runtime: Path, generation: str, names, archived, bound, pending, seats):
    """The marker to move, as read_marker gives it, or Hold. ``archived`` is the archive's names."""
    if bound is None or pending is None:
        raise Hold('incomplete')
    for suffix in ('unoffered', 'offered'):
        if f'.watch-{generation}-{suffix}' in archived:
            raise Hold('collision' if f'.watch-{generation}-{suffix}' in names else 'conflict')
    marker = read_marker(runtime, generation, names)
    data = marker[3]
    if generation in bound or generation in pending:
        raise Hold('cited')
    if data['seat'] not in seats:
        try:
            seats[data['seat']] = _seat(runtime, data['seat'])
        except Hold as hold:
            seats[data['seat']] = hold
        except OSError:
            seats[data['seat']] = Hold('unreadable')
    seat = seats[data['seat']]
    if isinstance(seat, Hold):
        raise seat
    canonical, cited = seat
    if canonical == generation:
        raise Hold('current')
    if generation in cited:
        raise Hold('cited')
    _superseded(runtime, data, marker[5], canonical)
    if not _watch_ended(marker[4], data['process_start']):
        raise Hold('running')
    return marker


def _superseded(runtime, data, registered, canonical):
    """The canonical generation is this seat's, and was registered after this one."""
    names = [name for name in (f'.watch-{canonical}-unoffered', f'.watch-{canonical}-offered')
             if post_dir.mode(runtime / 'post' / 'attempts' / name) is not None]
    try:
        newer = read_marker(runtime, canonical, names)
    except Hold:
        raise Hold('not_superseded') from None
    if newer[3]['seat'] != data['seat'] or not newer[5] > registered:
        raise Hold('not_superseded')


# -- the sweep ------------------------------------------------------------------------------------------------------


def inventory(runtime: Path):
    """Marker names by generation, and the names that are no plain marker but look like one."""
    by_generation, unsafe = {}, set()
    try:
        children = post_dir.list_children(runtime / 'post' / 'attempts')
    except FileNotFoundError:
        children = []
    for name, mode in children:
        match = NAME.fullmatch(name)
        if match is None:
            continue
        by_generation.setdefault(match[1], []).append(name)
        if not stat.S_ISREG(mode):
            unsafe.add(match[1])
    return by_generation, unsafe


def _archived(runtime):
    try:
        return {name for name, _ in post_dir.list_children(archive(runtime))}
    except FileNotFoundError:
        return set()


def plan(runtime: Path):
    """Read-only: every generation's decision, 'move' or a hold reason. Used by the replay, never by the sweep."""
    by_generation, unsafe = inventory(runtime)
    archived, bound, pending, seats = _archived(runtime), bound_generations(runtime), pending_generations(runtime), {}
    decisions = {}
    for generation, names in sorted(by_generation.items()):
        try:
            if generation in unsafe:
                raise Hold('unsafe')
            classify(runtime, generation, sorted(names), archived, bound, pending, seats)
            decisions[generation] = 'move'
        except Hold as hold:
            decisions[generation] = hold.reason
        except (OSError, ShipError):
            decisions[generation] = 'unreadable'
    return decisions


def _move(runtime, marker):
    """Move the original file under its own name, with post retirement's no-replace rename."""
    from .post_retirement import move
    name, raw, stamp = marker[0], marker[1], marker[2]
    source = runtime / 'post' / 'attempts' / name
    destination = archive(runtime) / name
    current = post_dir.metadata(source)
    if current is None or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns,
                           current.st_ctime_ns) != stamp:
        raise Hold('unreadable')
    post_dir.ensure_directory(archive(runtime))
    try:
        if not move(source, destination):
            raise Hold('unreadable')
    except ShipError as error:
        if 'already exists' in str(error):
            raise Hold('collision') from None
        raise
    return post_dir.read_bytes(destination, limit=MARKER_BOUND) == raw


def run(service, *, limit=BATCH, seconds=SECONDS):
    """One bounded pass from the cursor. Returns its counts: moved, examined, held by reason, paused."""
    from . import lifecycle, post
    runtime = service.runtime
    deadline = time.monotonic() + seconds
    counts = Counter()
    by_generation, unsafe = inventory(runtime)
    generations = sorted(by_generation)
    cursor = getattr(service, 'watch_marker_cursor', '') or ''
    start = bisect_right(generations, cursor)
    # A cycle walks the sorted names once, from the start; a held marker is examined once a cycle, not every pass.
    window = generations[start:start + limit]
    paused = start + limit < len(generations)
    # An unlocked reading groups the window by seat; nothing it finds is authority for a move.
    archived, bound, pending, seats = _archived(runtime), bound_generations(runtime), pending_generations(runtime), {}
    groups, done = {}, set()
    for generation in window:
        try:
            if generation in unsafe:
                raise Hold('unsafe')
            marker = classify(runtime, generation, sorted(by_generation[generation]), archived, bound, pending, seats)
            groups.setdefault(marker[3]['seat'], []).append(generation)
            continue
        except Hold as hold:
            counts[hold.reason] += 1
        except (OSError, ShipError):
            counts['unreadable'] += 1
        done.add(generation)
    for seat, group in sorted(groups.items()):
        if time.monotonic() >= deadline:
            paused = True
            break
        done.update(group)
        try:
            with lifecycle.claim(runtime, seat), post.admission(runtime, seat), service.attempts._locked():
                # Read again beneath every lock: a registration, an offer or a binding can no longer change.
                current, unsafe = inventory(runtime)
                archived, bound, pending = _archived(runtime), bound_generations(runtime), pending_generations(runtime)
                fresh = {}
                for generation in group:
                    try:
                        if generation not in current:
                            continue  # gone since the reading; nothing to move
                        if generation in unsafe:
                            raise Hold('unsafe')
                        marker = classify(runtime, generation, sorted(current[generation]), archived, bound,
                                          pending, fresh)
                        if marker[3]['seat'] != seat:
                            raise Hold('conflict')
                        counts['moved' if _move(runtime, marker) else 'changed'] += 1
                    except Hold as hold:
                        counts[hold.reason] += 1
                    except (OSError, ShipError):
                        counts['unreadable'] += 1
        except (lifecycle.Busy, ship_locks.Busy):
            counts['busy'] += len(group)
    # The cursor stops before the first generation of the window this pass did not decide.
    for position, generation in enumerate(window):
        if generation not in done:
            service.watch_marker_cursor = window[position - 1] if position else cursor
            break
    else:
        service.watch_marker_cursor = window[-1] if paused else ''
    moved = counts.pop('moved', 0)
    return dict(moved=moved, examined=len(done), held=dict(sorted(counts.items())), paused=paused)


def due(service):
    """A pass every INTERVAL, or at once after a pass that paused at its bound."""
    if not isinstance(getattr(service, 'runtime', None), Path) or getattr(service, 'attempts', None) is None:
        return
    now = time.monotonic()
    if now < getattr(service, 'watch_marker_due', 0):
        return
    result = None
    try:
        result = run(service)
    finally:
        paused = result is None or result['paused']
        service.watch_marker_due = now if paused and result is not None else time.monotonic() + INTERVAL
        if result is not None and (result['moved'] or result['held'] != getattr(service, 'watch_marker_held', {})):
            service.watch_marker_held = result['held']
            service.log('watch-markers-retired', **result)
