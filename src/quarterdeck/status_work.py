"""Counts of one status reading's work, so that readings of equal work can be compared (service-timing).

A status job, full, metadata or post-only, in the service's reader child or in the service itself, counts what it
did in one fixed vector of whole numbers: no seat, record, message, path or content, and nothing enumerated again
to count it. The job returns the vector beside its result, and the service charges it once to the request's own
bucket (trigger, mode, outcome) when the request is finalized, obsolete and failed ones included.

What is counted, where it happens:

- Operations: prepare attempts (presentation.prepare, a declined refresh's fallback included), collections
  (watch.collect), whole readings (watch.status_reading), post refreshes and those declined (watch.refresh_post),
  seats selected and readable, steps run and steps that stopped their seat, post or door steps run again by a
  refresh, and the door seats a post request names.
- Record reads, as the service's own memo sees them (watch.HeldReadings, which reading_scope.read uses during a
  status job): logical requests, memo hits, loads kept in the memo, loads not kept (a record too young to keep, a
  fingerprint that could not be read, or one that changed during the load), and memo entries dropped at the end.
  Only harness readings that go through reading_scope are covered; a record read another way is not counted.
- The job's own export worklist classifications and reuses (fleet_post.ExportWorklist), as deltas.

What is not counted, and why: physical record opens, bytes read and the native readers' lower cache hits. Those
happen in harness/reading_scope.py, json_record.py and record_file.py, which every program's reader stamp hashes:
a counter there would make every program read its records again. Their fields are absent, never zero.

``complete`` is False where the vector cannot stand for the job's whole work as counted: a count that would pass
the bound (saturated), or loads that do not add up. A packet without a valid vector is charged as absent or
invalid, never as zero work.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import threading

FIELDS = (
    'prepares', 'collections', 'whole_readings', 'post_refreshes', 'post_refreshes_declined',
    'seats_selected', 'seats_readable', 'steps_run', 'steps_stopped', 'post_steps_rerun', 'door_seats',
    'record_requests', 'memo_hits', 'loads_kept', 'loads_unkept', 'memo_dropped',
    'export_classifications', 'export_reuses',
)
LIMIT = 2 ** 64 - 1  # saturating unsigned 64-bit counts

_CURRENT = ContextVar('status_work', default=None)


class Work:
    """One job's counts. Safe across the threads that share the job's context."""

    def __init__(self, exports=None):
        self.counts = dict.fromkeys(FIELDS, 0)
        self.saturated = False
        self.lock = threading.Lock()
        self.exports = exports
        self.exported = _export_totals(exports)
        self.popped = {}  # the memo's entry popped by a reading, until that reading puts it back or not

    def add(self, field: str, count: int = 1) -> None:
        with self.lock:
            total = self.counts[field] + count
            if total > LIMIT:
                total, self.saturated = LIMIT, True
            self.counts[field] = total

    def packet(self) -> dict:
        """The vector as the job returns it: counts and whether they are complete as counted."""
        counts = dict(self.counts)
        unkept = counts['record_requests'] - counts['memo_hits'] - counts['loads_kept']
        complete = not self.saturated and unkept >= 0
        counts['loads_unkept'] = max(0, unkept)
        if self.exports is not None:
            # A worklist was supplied: its deltas are part of the work, so one that cannot be measured is partial.
            now = _export_totals(self.exports)
            if self.exported is None or now is None:
                complete = False
            else:
                counts['export_classifications'] = max(0, now['classification'] - self.exported['classification'])
                counts['export_reuses'] = max(0, now['reuse'] - self.exported['reuse'])
                complete = complete and now['classification'] >= self.exported['classification'] \
                    and now['reuse'] >= self.exported['reuse']
        return dict(counts=counts, complete=complete)


def _export_totals(exports):
    try:
        total = exports.counts()['total'] if exports is not None else None
    except Exception:  # a worklist that cannot say: its deltas stay zero and the vector incomplete
        return None
    if not isinstance(total, dict) or not all(type(total.get(kind)) is int for kind in ('classification', 'reuse')):
        return None
    return total


def current() -> Work | None:
    return _CURRENT.get()


def add(field: str, count: int = 1) -> None:
    """Count in the running status job; outside one, nothing."""
    work = _CURRENT.get()
    if work is not None and count:
        work.add(field, count)


@contextmanager
def job(exports=None):
    """One status job's counting context."""
    work = Work(exports)
    token = _CURRENT.set(work)
    try:
        yield work
    finally:
        _CURRENT.reset(token)


# The memo's view (watch.HeldReadings): reading_scope.read pops a record's entry once per logical read, puts the very
# same entry back on a hit, and puts a new entry back only when it keeps the load.

def memo_popped(key, value) -> None:
    work = _CURRENT.get()
    if work is None:
        return
    work.add('record_requests')
    if value is not None:
        with work.lock:
            work.popped[key] = value


def memo_put(key, value) -> None:
    work = _CURRENT.get()
    if work is None:
        return
    with work.lock:
        previous = work.popped.pop(key, None)
    work.add('memo_hits' if previous is not None and previous is value else 'loads_kept')


def door_seats(command) -> int:
    """The door seats a post-only request names, counted from the request itself, so a reading that falls back to
    full for want of a kept collection still carries them."""
    return len(command['doors']) if command.get('mode') == 'post' else 0


def valid(packet) -> dict | None:
    """A job's vector as charged, or None: exactly the fields, each a whole number in bounds, and the flag."""
    if not isinstance(packet, dict) or packet.keys() != {'counts', 'complete'}:
        return None
    counts, complete = packet['counts'], packet['complete']
    if type(complete) is not bool or not isinstance(counts, dict) or set(counts) != set(FIELDS):
        return None
    if not all(type(value) is int and 0 <= value <= LIMIT for value in counts.values()):
        return None
    return packet


def charge(row: dict, counts: dict) -> bool:
    """Add one job's counts into a summary row's own, saturating; True where a total saturated, so the caller
    marks the bucket partial rather than letting the bound pass silently."""
    total = row.setdefault('work', dict.fromkeys(FIELDS, 0))
    saturated = False
    for field in FIELDS:
        value = total[field] + counts[field]
        if value > LIMIT:
            value, saturated = LIMIT, True
        total[field] = value
    return saturated
