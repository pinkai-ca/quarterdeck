"""The compaction count reads past an exact data-flow-records envelope and does not inspect its items.

Generated records only (tests/compaction_shapes.py). A plain row of a response beside an unknown-source event, with
no Read event, is an unmeasured item form: the quiet reader and the receipt reader still refuse it, and the count
does not. A snapshot of that same pair is measured bookkeeping, so the snapshot separation uses items neither reader
accepts. A malformed envelope, an unknown kind, and a session that does not match still refuse the count. No row of
a real seat is copied.
"""

import json

import pytest

from quarterdeck.harness import claude, json_record
from tests.compaction_shapes import Native

from .test_claude_data_flow_metadata import RESPONSE, UNKNOWN_EVENT, metadata
from .test_compactions_incremental import candidate_boundary

SECRET = 'synthetic-secret-words'
VERSION = '2.1.331'
UNMEASURED = [RESPONSE, UNKNOWN_EVENT]  # one response, one unknown-source event, no Read event
# Values no item recognizer takes, plain or in a snapshot. A snapshot of UNMEASURED is measured bookkeeping.
UNINSPECTED = [None, 1, 'synthetic', [SECRET], {'secret': SECRET}]


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(json_record, '_KEEP_ROWS', False)
    json_record._snapshots.clear()
    yield
    json_record._snapshots.clear()


def versioned(native):
    for row in native.rows:
        if 'uuid' in row:
            row.setdefault('version', VERSION)


def counted(tmp_path, items, *, snapshot=False, boundaries=1):
    """A finished turn, ``boundaries`` automatic boundaries, then one data-flow-records row."""
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    versioned(native)
    for _ in range(boundaries):
        candidate_boundary(native, 'auto')
        versioned(native)
    fields = dict(records=items, snapshot=True) if snapshot else dict(records=items)
    native.rows.append(metadata(native, 'data-flow-records', **fields))
    native.flush()
    return native


def reread(native):
    native.flush()
    json_record._snapshots.clear()
    return claude.compactions(native.path)


def test_an_unmeasured_item_form_in_an_exact_envelope_counts_its_boundaries(tmp_path):
    native = counted(tmp_path, UNMEASURED, boundaries=2)
    row = native.rows[-1]
    assert claude.data_flow_items_text(claude.data_flow_items(row)) == (
        'plain row: 1 response, 1 unknown-source event')
    assert not claude.data_flow_metadata(row)
    reading = claude.compactions(native.path)
    assert (reading.count, reading.reason) == (2, None)


@pytest.mark.parametrize('items,snapshot', [
    pytest.param(UNMEASURED, False, id='plain-response-and-unknown-source'),
    pytest.param([], False, id='plain-empty'),
    pytest.param([], True, id='snapshot-empty'),
    pytest.param(UNINSPECTED, False, id='plain-uninspected'),
    pytest.param(UNINSPECTED, True, id='snapshot-uninspected'),
])
def test_the_count_does_not_read_the_items(tmp_path, items, snapshot):
    native = counted(tmp_path, items, snapshot=snapshot)
    if items:
        assert not claude.data_flow_metadata(native.rows[-1])
    assert (reread(native).count, reread(native).reason) == (1, None)
    assert SECRET not in (reread(native).reason or '')


def test_a_later_boundary_after_the_envelope_still_counts(tmp_path):
    native = counted(tmp_path, UNMEASURED)
    assert reread(native).count == 1
    native.begin('Synthetic later task')
    native.finish()
    versioned(native)
    candidate_boundary(native, 'auto')
    assert (reread(native).count, reread(native).reason) == (2, None)


def test_read_through_appends_equals_a_whole_reading(tmp_path):
    native = counted(tmp_path, UNMEASURED, boundaries=2)
    rows, native.rows = native.rows, []
    for row in rows:
        native.rows.append(row)
        native.flush()
        claude.compactions(native.path)
    incremental = claude.compactions(native.path)
    json_record._snapshots.clear()
    whole = claude.compactions(native.path)
    assert (incremental.count, incremental.reason) == (whole.count, whole.reason) == (2, None)


@pytest.mark.parametrize('change', [
    lambda row: row.update(v=2),
    lambda row: row.update(v=True),
    lambda row: row.update(v=1.0),
    lambda row: row.update(v='1'),
    lambda row: row.pop('v'),
    lambda row: row.update(records={'secret': SECRET}),
    lambda row: row.update(records=SECRET),
    lambda row: row.pop('records'),
    lambda row: row.update(snapshot=False),
    lambda row: row.update(snapshot=1),
    lambda row: row.update(snapshot='true'),
    lambda row: row.update(extra=SECRET),
    lambda row: row.update(sessionId=''),
    lambda row: row.update(sessionId=None),
    lambda row: row.pop('sessionId'),
    lambda row: row.update(agentId='synthetic-child'),
], ids=[
    'v-2', 'v-bool', 'v-float', 'v-text', 'v-missing', 'records-object', 'records-text', 'records-missing',
    'snapshot-false', 'snapshot-integer', 'snapshot-text', 'extra-key', 'empty-session', 'null-session',
    'session-missing', 'agent-id',
])
def test_a_malformed_envelope_still_refuses_the_count(tmp_path, change):
    native = counted(tmp_path, UNMEASURED)
    change(native.rows[-1])
    reading = reread(native)
    base = 'native compaction history refused at data-flow-records row: unknown native data-flow metadata'
    items = claude.data_flow_items(native.rows[-1])
    expected = base if items is None else f'{base} ({claude.data_flow_items_text(items)})'
    assert reading.count is None and reading.reason == expected
    assert SECRET not in reading.reason


def test_an_unknown_kind_still_refuses_the_count(tmp_path):
    native = counted(tmp_path, UNMEASURED)
    native.rows.append(dict(type=SECRET, sessionId=native.conversation, v=1, records=[]))
    reading = reread(native)
    assert (reading.count, reading.reason) == (
        None, 'native compaction history refused at unknown row: unknown native history')
    assert SECRET not in reading.reason


def test_a_malformed_other_data_flow_kind_still_refuses_the_count(tmp_path):
    native = counted(tmp_path, [])
    assert reread(native).count == 1
    native.rows.append(metadata(native, 'data-flow-incomplete', codes=[True]))
    assert reread(native).count is None
    native.rows[-1] = metadata(native, 'derived-from', sessions=[
        dict(type='claude_code_session', id='foreign', via='fork')])
    reading = reread(native)
    assert reading.count is None
    assert 'unknown native data-flow metadata' in reading.reason


def test_a_measured_other_data_flow_kind_still_counts(tmp_path):
    native = counted(tmp_path, UNMEASURED)
    native.rows.append(metadata(native, 'data-flow-incomplete', codes=[9]))
    native.rows.append(metadata(native, 'derived-from', sessions=[
        dict(type='claude_code_session', id=native.conversation, via='resume')]))
    assert (reread(native).count, reread(native).reason) == (1, None)


def test_a_matching_session_counts_and_another_session_is_mixed(tmp_path):
    native = counted(tmp_path, UNMEASURED)
    assert reread(native).reason is None
    native.rows[-1]['sessionId'] = 'synthetic-other-conversation'
    reading = reread(native)
    assert (reading.count, reading.reason) == (
        None, 'native compaction history refused at data-flow-records row: mixed native conversation')


def test_a_data_flow_row_before_the_origin_keeps_the_session_it_names(tmp_path):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    first = native.rows[0]['sessionId']
    note = metadata(native, 'data-flow-records', records=UNMEASURED)
    native.rows.insert(0, note)
    native.flush()
    reading = claude.compactions(native.path)
    assert (reading.count, reading.reason, reading.conversation) == (0, None, first)

    note['sessionId'] = 'synthetic-other-conversation'
    native.flush()
    json_record._snapshots.clear()
    reading = claude.compactions(native.path)
    assert reading.count is None
    # The envelope is exact, so the row is kept. The origin that follows names another session, and that check
    # still refuses, on the origin's own row.
    assert reading.reason == 'native compaction history refused at user row: mixed native conversation'


def test_two_sessions_before_the_origin_still_refuse(tmp_path):
    native = Native(tmp_path / 'before.jsonl', 'claude')
    native.rows[:] = [
        metadata(native, 'data-flow-records', records=UNMEASURED),
        metadata(native, 'data-flow-records', records=[]),
    ]
    native.rows[1]['sessionId'] = 'synthetic-other-conversation'
    reading = reread(native)
    assert reading.count is None
    assert reading.reason == (
        'native compaction history refused at data-flow-records row: mixed native conversation')


def test_the_quiet_reader_and_the_receipt_reader_still_refuse_the_unmeasured_form(tmp_path):
    native = counted(tmp_path, UNMEASURED, boundaries=2)
    row = native.rows[-1]
    assert not claude.data_flow_metadata(row)
    assert claude._count_data_flow_envelope(row)
    found = claude.inputs(native.path)
    line = len(native.rows)
    assert dict(line=line, kind='data-flow-records', reason='unknown native data-flow metadata') in found.skipped
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())
    reading = claude.compactions(native.path)
    assert (reading.count, reading.reason) == (2, None)


def test_a_snapshot_of_uninspected_items_stays_unknown_to_both_readers(tmp_path):
    native = counted(tmp_path, UNINSPECTED, snapshot=True)
    row = native.rows[-1]
    assert not claude.data_flow_metadata(row)
    assert claude._count_data_flow_envelope(row)
    found = claude.inputs(native.path)
    assert found.skipped == [dict(line=len(native.rows), kind='data-flow-records',
                                  reason='unknown native data-flow metadata')]
    assert SECRET not in json.dumps(found.skipped)
    with pytest.raises(ValueError, match='unknown native data-flow metadata'):
        claude.person_inputs(native.path, ())
    assert claude.compactions(native.path).count == 1


def test_the_envelope_round_trips_as_json_without_keeping_a_secret_in_the_reason(tmp_path):
    native = counted(tmp_path, [{'secret': SECRET}, SECRET])
    text = native.path.read_text()
    assert json.loads(text.splitlines()[-1])['records'][1] == SECRET
    reading = claude.compactions(native.path)
    assert reading.reason is None and SECRET not in json.dumps(
        dict(count=reading.count, conversation=reading.conversation))
