"""Parent projection cache work in four service sweeps. Only finished numeric rows survive the pass."""

from contextlib import contextmanager
from dataclasses import dataclass, field

from .harness import json_record


SWEEPS = ('compactions', 'output_limits', 'person_quiet', 'authentications')
MAX_TICKS = 8
MAX_RECORDS = 128
LIMIT = 65535
COUNTERS = ('lookups', 'hits', 'misses', 'evictions', 'distinct', 'absent', 'changed', 'recheck',
            'observed', 'repeat', 'repeat_misses', 'after_eviction',
            'count_only', 'bytes_only', 'both', 'after_count_only', 'after_bytes_only', 'after_both')


@dataclass
class Seen:
    sweeps: set = field(default_factory=set)
    previous: str | None = None
    evicted: tuple[str, str] | None = None
    absent: bool = False


class Tick:
    def __init__(self):
        self.rows = {}
        # Compare only existing raw byte proofs. A metadata match alone cannot establish a repeat.
        # Never hold a snapshot or any of its rows. These keys last only until pass exit.
        self.records = {}
        self.overflow = False
        self.failed = False

    def observe(self, name, event, key, entry=None, *facts):
        row = self.rows[name]

        def add(field):
            if row[field] == LIMIT:
                self.overflow = True
            else:
                row[field] += 1

        seen = self.records.get(key)
        if event == 'lookups':
            add(event)
            if seen is None:
                if len(self.records) >= MAX_RECORDS:
                    self.overflow = True
                    return
                seen = self.records[key] = Seen()
            if name not in seen.sweeps:
                seen.sweeps.add(name)
                add('distinct')
            return
        if event == 'evictions':
            count, size = facts
            add(event)
            # The limits can change from both to one during a single insertion.
            pressure = 'both' if count and size else 'count_only' if count else 'bytes_only'
            add(pressure)
            if seen is not None and entry.raw_digest is not None:
                seen.evicted = entry.raw_digest, pressure
            return
        if event == 'misses':
            source, stamp = facts
            add(event)
            if entry is None:
                add('absent')
            elif entry.source != source or entry.stamp != stamp:
                add('changed')
            else:
                add('recheck')
            if seen is not None:
                seen.absent = entry is None
            return

        # One observed projection on a certified hit or a successful scan.
        if event == 'hits':
            add(event)
        digest = entry.claude_full_digest if entry.claude_full else entry.raw_digest
        if digest is not None:
            add('observed')
            if seen is not None and digest == seen.previous:
                add('repeat')
                if event == 'scanned':
                    add('repeat_misses')
                    if seen.absent and seen.evicted is not None and seen.evicted[0] == digest:
                        add('after_eviction')
                        add('after_' + seen.evicted[1])
        if seen is not None:
            seen.previous, seen.evicted = digest, None

    @contextmanager
    def sweep(self, name):
        row = self.rows.setdefault(name, dict.fromkeys(COUNTERS, 0))
        row['completed'] = 0
        with json_record.projection_scope((self, name)):
            yield
            row['completed'] = 1

    def finish(self, completed):
        total = {key: sum(row[key] for row in self.rows.values()) for key in COUNTERS}
        total['distinct'] = len(self.records)
        for row in [*self.rows.values(), total]:
            row['unresolved'] = max(0, row['lookups'] - row['hits'] - row['misses'])
            row['unobserved'] = max(0, row['lookups'] - row['observed'])
        complete = (completed and not self.failed and not self.overflow
                    and not total['unresolved'] and not total['unobserved']
                    and all(self.rows.get(name, {}).get('completed') for name in SWEEPS))
        return dict(complete=int(complete), overflow=int(self.overflow), error=int(self.failed),
                    total=total, sweeps=self.rows)


class Window:
    """A timing publication can happen anywhere inside a tick. Drain only the finished prefix."""

    def __init__(self):
        self.active = None
        self.reset()

    def reset(self):
        self.ticks = []
        self.omitted = 0

    @contextmanager
    def measure(self, name):
        if name == 'pass':
            tick = self.active = Tick()
            completed = False
            try:
                yield
                completed = True
            finally:
                self.active = None
                if len(self.ticks) < MAX_TICKS:
                    try:
                        row = tick.finish(completed)
                    except Exception:  # a broken summary must never replace a pass exception
                        row = dict(complete=0, error=1)
                    self.ticks.append(row)
                else:
                    self.omitted = min(LIMIT, self.omitted + 1)
                tick.records.clear()
        elif self.active is not None and name in SWEEPS:
            with self.active.sweep(name):
                yield
        elif self.active is None:
            yield
        else:
            with json_record.projection_scope():
                yield

    def summary(self):
        return dict(ticks=self.ticks, omitted=self.omitted)
