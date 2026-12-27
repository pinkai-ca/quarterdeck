"""One status reading's counted work (status_work): a fixed vector of whole numbers, bounded, validated once and
charged once; record reads counted as the service's own memo sees them, through the real reading_scope.read.
Synthetic records and fingerprints only; no seat, path or content is counted."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import status_work, watch
from quarterdeck.harness import reading_scope

OLD = 1_000_000_000_000_000_000  # nanoseconds: a record far older than reading_scope's timestamp tick


def fingerprint(changed=0, young=False):
    """reading_scope's fingerprint shape: (present, inode, size, mtime_ns, device, ctime_ns) for the record and its
    write-ahead log. A young record is written now, too recent to keep."""
    import time
    at = time.time_ns() if young else OLD
    return ((True, 7, 100 + changed, at, 1, at), (False, 0, 0, 0, 0, 0))


class Owner:
    """A reader's identity for reading_scope.read, with a fingerprint the test sets."""

    def __init__(self):
        self.current = fingerprint()

    def reading_fingerprint(self, record):
        return self.current


def read(owner, record):
    return reading_scope.read(owner, record, lambda: (SimpleNamespace(record=str(record)), []))


def test_a_vector_has_every_field_and_is_complete_when_its_loads_add_up():
    with status_work.job() as work:
        status_work.add('prepares')
        status_work.add('record_requests', 3)
        status_work.add('memo_hits')
        status_work.add('loads_kept')
    packet = work.packet()
    assert set(packet['counts']) == set(status_work.FIELDS) and packet['complete'] is True
    assert packet['counts']['loads_unkept'] == 1 and packet['counts']['prepares'] == 1
    assert status_work.valid(packet) == packet


def test_nothing_is_counted_outside_a_job():
    status_work.add('prepares')
    status_work.memo_popped(('owner', Path('/synthetic')), None)
    assert status_work.current() is None


def test_a_saturated_count_marks_the_vector_incomplete():
    with status_work.job() as work:
        work.add('steps_run', status_work.LIMIT)
        work.add('steps_run', 2)
    packet = work.packet()
    assert packet['counts']['steps_run'] == status_work.LIMIT and packet['complete'] is False


def test_loads_that_do_not_add_up_mark_the_vector_incomplete():
    with status_work.job() as work:
        work.add('memo_hits', 2)
        work.add('record_requests')
    packet = work.packet()
    assert packet['counts']['loads_unkept'] == 0 and packet['complete'] is False


@pytest.mark.parametrize('packet', [
    None, [], {}, dict(counts={}, complete=True),
    dict(counts=dict.fromkeys(status_work.FIELDS, 0), complete=1),
    dict(counts=dict.fromkeys(status_work.FIELDS, 0), complete=True, extra=1),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), other=1), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=-1), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=1.5), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=True), complete=True),
    dict(counts=dict(dict.fromkeys(status_work.FIELDS, 0), steps_run=status_work.LIMIT + 1), complete=True),
], ids=lambda packet: 'case')
def test_an_invalid_vector_is_refused(packet):
    assert status_work.valid(packet) is None


def test_charging_adds_and_saturates():
    row = {}
    status_work.charge(row, dict(dict.fromkeys(status_work.FIELDS, 0), prepares=2))
    status_work.charge(row, dict(dict.fromkeys(status_work.FIELDS, 0), prepares=status_work.LIMIT))
    assert row['work']['prepares'] == status_work.LIMIT and row['work']['steps_run'] == 0


def test_the_export_worklists_own_counts_are_charged_as_deltas():
    totals = dict(classification=4, reuse=1)
    exports = SimpleNamespace(counts=lambda: {'total': dict(totals)})
    with status_work.job(exports) as work:
        totals.update(classification=7, reuse=3)
    counts = work.packet()['counts']
    assert (counts['export_classifications'], counts['export_reuses']) == (3, 2)


def test_record_reads_through_the_memo_count_requests_hits_and_kept_and_unkept_loads(tmp_path):
    """reading_scope.read pops once per logical read, puts the same entry back on a hit, and a new one only when it
    keeps the load. The memo counts exactly that, in a status job alone."""
    memo, owner, record = watch.HeldReadings(), Owner(), tmp_path / 'synthetic-record.jsonl'
    with status_work.job() as work, watch.held_readings(memo):
        read(owner, record)                  # first read, an old record: loaded and kept
        read(owner, record)                  # unchanged: a memo hit
        owner.current = fingerprint(changed=1)
        read(owner, record)                  # changed: loaded again and kept
        owner.current = fingerprint(changed=2, young=True)
        read(owner, record)                  # too young to keep: loaded, not kept
    counts = work.packet()['counts']
    assert (counts['record_requests'], counts['memo_hits'], counts['loads_kept'], counts['loads_unkept']) == \
        (4, 1, 2, 1)
    assert work.packet()['complete'] is True


def test_entries_a_collection_did_not_use_are_counted_as_dropped(tmp_path):
    memo, owner = watch.HeldReadings(), Owner()
    with watch.held_readings(memo):
        read(owner, tmp_path / 'synthetic-one.jsonl')
        read(owner, tmp_path / 'synthetic-two.jsonl')
    assert len(memo) == 2, 'kept by the first collection, counted by none'
    with status_work.job() as work, watch.held_readings(memo):
        read(owner, tmp_path / 'synthetic-one.jsonl')
    counts = work.packet()['counts']
    assert counts['memo_dropped'] == 1 and counts['memo_hits'] == 1 and len(memo) == 1


def test_a_read_outside_any_memo_is_not_counted(tmp_path):
    with status_work.job() as work:
        read(Owner(), tmp_path / 'synthetic-record.jsonl')
    assert work.packet()['counts']['record_requests'] == 0, 'no memo: not a covered read'
