"""A completed retirement sweep may wait; its certificate never permits a move."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import stat
import sqlite3
import time

from . import post, request_queue, retirement_proof, service_status, trusted_files


@dataclass(frozen=True)
class Reading:
    inputs: tuple
    at: int = field(compare=False)


def capture(service):
    """Mutable evidence is stamped per file; immutable publication by its containing folder."""
    started = time.time_ns()
    valid = True
    found = []

    def observe(path, value):
        nonlocal valid
        if value is not None:
            if not (stat.S_ISREG(value[2]) or stat.S_ISDIR(value[2])):
                valid = False
            if max(value[4:]) + post.POST_TIMESTAMP_TICK_NS >= started:
                valid = False
        found.append((str(path), value))
        return value

    def stamp(path):
        return observe(path, service_status.fingerprint(path))

    def requests(folder):
        nonlocal valid
        before = service_status.request_snapshot(folder)
        states = []
        for name, value in before:
            path = folder / name
            observe(path, value)
            if name.endswith('.json'):
                state = request_queue.state_path(path)
                stamp_value = stamp(state)
                if stamp_value is not None and not stat.S_ISREG(stamp_value[2]):
                    valid = False
                states.append((state, stamp_value))
        # Fence the active state reads with the same visible request inventory.
        if (service_status.request_snapshot(folder) != before
                or any(service_status.fingerprint(path) != value for path, value in states)):
            valid = False

    def files(folder, *, nested=False, json_only=False):
        nonlocal valid
        before = stamp(folder)
        if before is None or not stat.S_ISDIR(before[2]):
            return
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                path = folder / entry.name
                if nested and entry.is_dir(follow_symlinks=False):
                    files(path, json_only=True)
                elif not entry.name.endswith(('.tmp', '.lock')) and (not json_only or entry.name.endswith('.json')):
                    stamp(path)
        if stamp(folder) != before:
            valid = False

    try:
        runtime = Path(service.runtime)
        stamp(service.ship.file)
        stamp(runtime / 'service.delivery')
        for name in ('store', 'imports', 'forwarded', 'addressed'):
            stamp(runtime / 'post' / name)
        files(runtime / 'post' / 'attempts', json_only=True)
        files(runtime / 'post' / 'pending', nested=True, json_only=True)
        requests(runtime / 'requests')
        # Batch indexes and completed markers are immutable publications. Active journals above are mutable.
        for name in ('index', 'completed', 'attempts'):
            stamp(runtime / 'post' / 'retired' / name)
        archived = runtime / 'post' / 'retired' / 'pending'
        archived_before = stamp(archived)
        if archived.is_dir() and not archived.is_symlink():
            for path in sorted(archived.iterdir()):
                stamp(path)  # immutable journal bodies; publication changes the seat folder
            if stamp(archived) != archived_before:
                valid = False
        root = trusted_files.root(runtime)
        root_before = stamp(root)
        names = set(service.ship.seats)
        if root.is_dir() and not root.is_symlink():
            names.update(entry.name for entry in root.iterdir() if entry.is_dir() and not entry.is_symlink())
        for name in sorted(names):
            launch = trusted_files.path(runtime, name, trusted_files.LAUNCH)
            if stamp(launch) is None:
                stamp(launch.parent)  # a young removal cannot date a stable missing launch
            for path in retirement_proof.trusted_sources(runtime, name):
                if stamp(path) is None:
                    stamp(path.parent)
        reads = getattr(service, '_post_retirement_reads', None)
        if reads is not None:
            for path in sorted(reads.records):
                stamp(path)
                stamp(Path(str(path) + '-wal'))
        if stamp(root) != root_before:
            valid = False
        catching_up = service.ledger.catching_up()
        ended = time.time_ns()
        return (Reading((tuple(found), repr(service.ship), catching_up), ended)
                if valid and started <= ended else None)
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error):
        return None


@dataclass
class Sweep:
    reading: Reading
    names: frozenset | None = None
    visited: set = field(default_factory=set)
    preliminary: tuple | None = None

    def covered(self, visited):
        if visited is None:
            return True
        inventory, start, end = visited
        size = len(inventory.finished)
        previous, following, count = self.preliminary or (None, 0, 0)
        if previous is not inventory or following != start:
            count = 0
        count = min(size, count + end - start)
        self.preliminary = inventory, (0 if end == size else end), count
        return count == size


class Gate:
    def __init__(self):
        self.sweep = None
        self.certificate = None
        self.until = None
        self.wall = None
        self.monotonic = None
        self.before = None

    def reject(self):
        self.sweep = self.certificate = self.until = None

    def begin(self, service, now):
        current = capture(service)
        reversed_clock = (self.monotonic is not None and now < self.monotonic
                          or current is not None and self.wall is not None and current.at < self.wall)
        self.monotonic = now
        if current is not None:
            self.wall = current.at
        self.before = current
        if current is None or reversed_clock:
            self.reject()
            return True
        if self.certificate == current and self.until is not None and now < self.until:
            return False
        if self.certificate is not None or self.sweep is None or self.sweep.reading != current:
            self.reject()
            self.sweep = Sweep(current)
        return True

    def prior(self):
        return frozenset(self.sweep.visited) if self.sweep is not None else frozenset()

    def finish(self, service, result, progress, interval, *, recheck_at=None):
        after = capture(service) if self.before is not None else None
        finished = time.monotonic()
        reversed_clock = (self.monotonic is not None and finished < self.monotonic
                          or after is not None and self.before is not None and after.at < self.before.at)
        self.monotonic = finished
        if after is not None:
            self.wall = after.at
        if (self.before is None or after != self.before or reversed_clock
                or self.sweep is None or progress is None
                or progress.blocked or result.get('held') or result.get('failed')
                or result['attempts'] or result['journals'] or result.get('watch_evidence')):
            self.reject()
            return
        if progress.names is None:
            return  # a recovery, not a whole eligibility sweep
        if getattr(progress, 'expired_negatives', False):
            self.sweep = Sweep(after)
        self.sweep.names = (self.sweep.names or frozenset()) | progress.names
        self.sweep.visited.update(progress.visited)
        covered = self.sweep.covered(getattr(progress, 'preliminary', None))
        if (covered and not result.get('paused') and not getattr(progress, 'watch_pending', False)
                and self.sweep.visited >= self.sweep.names):
            self.certificate = after
            self.until = finished + interval
            if recheck_at is not None:
                self.until = min(self.until, recheck_at)
            self.sweep = None
