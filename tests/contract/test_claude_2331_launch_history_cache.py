"""Generated shapes of a cached Claude reading whose trusted launch history changes between two readings.

The queue ledger settles a resumed process's stopped envelope against the launches the ship's journal joined to the
record. A reader carried over an append, or kept for unchanged record bytes, must not keep a history the journal has
since changed: a launch joined between two appends retires the dying launch's unconsumed notice in a cold reading,
and the cached reading must agree with it. An unchanged journal keeps the carried reader; an unproved history stays
unproved in both.
"""
from contextlib import nullcontext
import json
import os
import time

import pytest

from quarterdeck import trusted_files
from quarterdeck.harness import base, claude, claude_record, json_record, reading_scope
from quarterdeck.harness.claude_children import launch_folder

from .test_claude_2331_background import write
from .test_claude_2331_ledger_resume_and_draft import RESUMED_AT, resumed
from .test_claude_monitor_callback import launch, seat_record
from .test_claude_remaining_task_notices import full_reader, member_rows, no_matches_rows, reading

EARLIER = -30  # a launch the journal held before the resumed one joined


@pytest.fixture(autouse=True)
def fresh_cache():
    json_record._snapshots.clear()
    yield
    json_record._snapshots.clear()


def shapes():
    """The old process's call and killed notice (first append); the stopped envelope, the resumed queue and an owned
    completion with its carrier (second append)."""
    start, callback = no_matches_rows()
    rows = [*resumed(), *start, *callback]
    return rows[:2], rows[2:]


def cold(record):
    json_record.release(record)
    found = reading(record), member_rows(record)
    json_record.release(record)
    return found


def cached(record):
    return reading(record), member_rows(record)


def reader_of(record):
    kept = claude_record.parse(record).readers.get(claude._Reader)
    return kept[0] if kept is not None else None


def modes(monkeypatch, mode, keep_rows):
    if mode == 'compatible':
        monkeypatch.setattr(claude_record, '_scan_layout', full_reader)
    monkeypatch.setattr(json_record, '_KEEP_ROWS', keep_rows)


@pytest.mark.parametrize('outer', [False, True])
@pytest.mark.parametrize('keep_rows', [False, True])
@pytest.mark.parametrize('mode', ['projected', 'compatible'])
def test_a_launch_joined_between_two_appends_reads_as_a_cold_reading(tmp_path, monkeypatch, mode, keep_rows, outer):
    """In every carry: the projected stream's, the whole reader's bytes and its kept text, and inside one reading pass,
    whose outer fingerprint already sees the journal."""
    modes(monkeypatch, mode, keep_rows)
    first, second = shapes()
    record = seat_record(tmp_path, first)
    launch(record, EARLIER)
    with reading_scope.reading_pass() if outer else nullcontext():
        cached(record)
        launch(record, EARLIER, RESUMED_AT)  # the resumed launch joins between the appends
        write(record, second, 'a')
        found = cached(record)
    assert found == cold(record)
    assert found[0][0] is None, 'the joined launch retires the dying launch\'s notice'
    assert found[1], 'and the owned completion is proved'


def test_without_the_joined_launch_both_readings_still_hold(tmp_path):
    first, second = shapes()
    record = seat_record(tmp_path, first)
    launch(record, EARLIER)
    cached(record)
    write(record, second, 'a')
    found = cached(record)
    assert found == cold(record)
    assert found[0][0] is not None and found[1] == ()


@pytest.mark.parametrize('certified', [False, True])
def test_a_launch_joined_with_the_record_bytes_unchanged_reads_as_a_cold_reading(tmp_path, monkeypatch, certified):
    if certified:  # every stamp is old enough to be served from the cache without reading the record again
        monkeypatch.setattr(json_record, '_TIMESTAMP_TICK_NS', -(1 << 62))
    first, second = shapes()
    record = seat_record(tmp_path, first + second)
    launch(record, EARLIER)
    before = cached(record)
    assert before == cold(record) and before[0][0] is not None
    cached(record)
    launch(record, EARLIER, RESUMED_AT)
    found = cached(record)
    assert found == cold(record)
    assert found[0][0] is None


@pytest.mark.parametrize('keep_rows', [False, True])
@pytest.mark.parametrize('mode', ['projected', 'compatible'])
def test_an_unchanged_journal_keeps_the_carried_reader(tmp_path, monkeypatch, mode, keep_rows):
    """The journal written again with the same launches (a new stamp, the same history) keeps the reader an append
    carries; a joined launch rebuilds it."""
    modes(monkeypatch, mode, keep_rows)
    first, second = shapes()
    record = seat_record(tmp_path, first)
    launch(record, EARLIER)
    cached(record)
    kept = reader_of(record)
    launch(record, EARLIER)
    write(record, second[:1], 'a')
    cached(record)
    assert reader_of(record) is kept
    launch(record, EARLIER, RESUMED_AT)
    write(record, second[1:], 'a')
    cached(record)
    assert reader_of(record) is not kept


def test_an_unproved_history_reads_the_same_cached_and_cold(tmp_path):
    """A journal naming the record under another program proves no history: it stays unproved in both readings, and
    a later proved history is read as a cold reading would."""
    first, second = shapes()
    record = seat_record(tmp_path, first)
    launch(record, EARLIER)
    journal = launch_folder(record) / trusted_files.LAUNCHES
    entry = json.loads(journal.read_text())
    journal.write_text(json.dumps(dict(entry, harness='synthetic-other')) + '\n')
    cached(record)
    write(record, second, 'a')
    found = cached(record)
    assert found == cold(record) and found[0][0] is not None
    launch(record, EARLIER, RESUMED_AT)
    found = cached(record)
    assert found == cold(record) and found[0][0] is None
    os.remove(journal)
    found = cached(record)
    assert found == cold(record) and found[0][0] is not None


def test_a_journal_its_stamp_cannot_prove_is_read_again(tmp_path, monkeypatch):
    """A journal written within a timestamp tick of the reading is read again under an unchanged stamp: a coarse clock
    can leave the stamp the same across a joined launch."""
    real, now = base.record_fingerprint, time.time_ns()
    coarse = (True, 1, 1, now, 1, now), (False, 0, 0, 0, 0, 0)  # one stamp, as recent as the readings
    monkeypatch.setattr(base, 'record_fingerprint', lambda path: coarse if path.name == trusted_files.LAUNCHES
                        else real(path))
    first, second = shapes()
    record = seat_record(tmp_path, first + second)
    launch(record, EARLIER)
    assert cached(record)[0][0] is not None
    launch(record, EARLIER, RESUMED_AT)
    found = cached(record)
    assert found == cold(record) and found[0][0] is None


def test_a_reader_is_built_on_its_own_reading_s_history(tmp_path):
    """A reader of a snapshot takes the history that snapshot's parse read, never a later journal, so its state and
    the history its entry keeps agree; the next parse sees the change and rebuilds it."""
    first, second = shapes()
    record = seat_record(tmp_path, first + second)
    launch(record, EARLIER)
    snapshot = claude_record.parse(record)
    launch(record, EARLIER, RESUMED_AT)
    built = claude._Reader(record, snapshot).task_queue.ledger.launches
    assert built == json_record._entry(snapshot).launch_history[2] and len(built) == 1
    assert len(claude_record.launch_times(record, claude_record.parse(record))) == 2


def test_state_kept_without_a_history_is_never_reused(tmp_path):
    """An entry whose readers were kept with no history read beside them drops them, whatever the journal holds."""
    first, second = shapes()
    record = seat_record(tmp_path, first + second)
    launch(record, EARLIER)
    cached(record)
    kept = reader_of(record)
    json_record._entry(claude_record.parse(record)).launch_history = ()
    assert reader_of(record) is not kept
