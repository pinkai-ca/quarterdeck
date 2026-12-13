"""Measured bookkeeping marked no_message does not leave a person's quiet time unknown.

On Claude Code 2.1.331 the program may add no_message: true to two of its measured bookkeeping items: a native Read
event, alone in a plain data-flow row; and SendMessage's record of a write to a session, in a plain row of tool
records and restated in each compaction snapshot. The quiet reader reads exactly those two, in those rows, of the
record's own session, as the bookkeeping they are. Any other value, field, tool, row, session or version stays
unknown in the words it had before, and real typing and Remote Control input still count. The shared recognizers,
the receipt reader and the compaction reader are unchanged. Generated records only; no row of a real seat is copied.
"""

import json

import pytest

from quarterdeck.harness import claude, json_record
from quarterdeck.harness.claude import ClaudeHarness

from .test_claude_quiet_remote_input import (  # noqa: F401 (fixture)
    SESSION, at, compacted, event, flow, fresh_cache, phone, read, record, snapshot, typed)

READ_EVENT = 'event_00000000-0000-4000-8000-{:012d}'.format(41)
SESSION_ID = '00000000-0000-4000-8000-{:012d}'.format(42)
ROW_WORDS = claude.UNKNOWN_ROW + ' [data-flow-records]'


def marked_read(**extra):
    return dict(dict(tool_name='Read', event_id=READ_EVENT, no_message=True), **extra)


def marked_send(**touched):
    return dict(tool_name='SendMessage', tool_use_id='toolu_synthetic9', no_message=True,
                touched=dict(dict(action='write', kind='session', id=SESSION_ID), **touched))


def tool_record(n):
    return dict(tool_name='Bash', tool_use_id=f'toolu_synthetic{n}', no_message=True)


def with_typing(native, *rows):
    typed(native, 30)
    native.rows.extend(rows)
    native.flush()
    return native


def test_a_marked_read_event_alone_is_bookkeeping(tmp_path):
    native = with_typing(record(tmp_path))
    before = read(native)
    native.rows.append(flow([marked_read()]))
    assert read(native) == before


def test_a_marked_session_write_among_tool_records_is_bookkeeping(tmp_path):
    native = with_typing(record(tmp_path))
    before = read(native)
    native.rows.append(flow([tool_record(1), tool_record(2), marked_send()]))
    assert read(native) == before


def test_a_snapshot_restating_a_marked_session_write_is_bookkeeping(tmp_path):
    native = with_typing(record(tmp_path))
    before = read(native)
    compacted(native, marked_send())
    compacted(native, marked_send())
    assert read(native) == before


def test_a_snapshot_with_a_marked_write_and_a_counted_remote_input_restates_it(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    before = read(native)
    compacted(native, event(1), marked_send())
    assert read(native) == before


def test_a_snapshot_with_a_marked_write_and_an_uncounted_remote_input_stays_unknown(tmp_path):
    native = record(tmp_path)
    phone(native, 60)
    compacted(native, event(2), marked_send())
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == ROW_WORDS


def test_typing_after_marked_bookkeeping_still_counts(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]), flow([tool_record(1), marked_send()]))
    compacted(native, marked_send())
    typed(native, 900)
    assert max(read(native)) == at(900)


def test_a_remote_input_after_marked_bookkeeping_still_counts(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]))
    phone(native, 1200)
    assert max(read(native)) == at(1200)


NEAR_MISSES = {
    # the mark itself
    'read-mark-false': lambda: flow([marked_read(no_message=False)]),
    'read-mark-none': lambda: flow([marked_read(no_message=None)]),
    'read-mark-text': lambda: flow([marked_read(no_message='true')]),
    'send-mark-false': lambda: flow([tool_record(1), dict(marked_send(), no_message=False)]),
    # the marked Read event
    'read-another-field': lambda: flow([marked_read(source='synthetic')]),
    'read-bad-event-id': lambda: flow([marked_read(event_id='event_synthetic')]),
    'read-another-tool': lambda: flow([marked_read(tool_name='Bash')]),
    'read-remote-input': lambda: flow([marked_read(tool_name='RemoteControlInput')]),
    'read-remote-link': lambda: flow([marked_read(tool_name='RemoteControlLinked')]),
    'read-beside-a-response': lambda: flow([marked_read(), dict(response_id='msg_Synthetic1', listed=[])]),
    'read-beside-a-tool-record': lambda: flow([marked_read(), tool_record(1)]),
    'read-twice': lambda: flow([marked_read(), marked_read()]),
    'read-in-a-snapshot': lambda: snapshot(marked_read()),
    # the marked session write
    'send-read-action': lambda: flow([tool_record(1), marked_send(action='read')]),
    'send-artifact-kind': lambda: flow([tool_record(1), marked_send(kind='artifact')]),
    'send-bad-id': lambda: flow([tool_record(1), marked_send(id='synthetic')]),
    'send-another-tool': lambda: flow([tool_record(1), dict(marked_send(), tool_name='Artifact')]),
    'send-another-field': lambda: flow([tool_record(1), dict(marked_send(), web=[[0]])]),
    'send-bad-call-id': lambda: flow([tool_record(1), dict(marked_send(), tool_use_id='synthetic')]),
    'send-beside-an-unmeasured-item': lambda: flow([marked_send(), dict(synthetic=True)]),
    'send-in-a-snapshot-beside-an-unmeasured-item': lambda: snapshot(marked_send(), dict(synthetic=True)),
    # the row
    'another-session': lambda: dict(flow([marked_read()]), sessionId='other-session'),
    'snapshot-of-another-session': lambda: dict(snapshot(marked_send()), sessionId='other-session'),
    'row-with-another-field': lambda: flow([marked_read()], agentId='synthetic-child'),
    'another-data-flow-version': lambda: dict(flow([marked_read()]), v=2),
    'snapshot-false': lambda: flow([marked_send()], snapshot=False),
}


@pytest.mark.parametrize('case', NEAR_MISSES)
def test_every_near_miss_stays_unknown_in_its_earlier_words(tmp_path, case):
    native = with_typing(record(tmp_path), NEAR_MISSES[case]())
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) in ClaudeHarness.person_quiet_reasons
    assert 'person_inputs' not in str(raised.value)


@pytest.mark.parametrize('version', ['2.1.330'])
def test_marked_bookkeeping_needs_the_measured_version(tmp_path, version):
    native = with_typing(record(tmp_path))
    native.rows[-1]['version'] = version
    native.rows.append(flow([marked_read()]))
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == ROW_WORDS


def test_the_shared_recognizer_and_the_receipt_reader_are_unchanged(tmp_path):
    rows = [flow([marked_read()]), flow([tool_record(1), tool_record(2), marked_send()]), snapshot(marked_send())]
    for row in rows:
        assert not claude.data_flow_metadata(row)
    native = with_typing(record(tmp_path), *rows)
    lines = {n for n, row in enumerate(native.rows, 1) if row.get('type') == 'data-flow-records'}
    skipped = {item['line'] for item in claude.inputs(native.path).skipped
               if item['reason'] == 'unknown native data-flow metadata'}
    assert lines <= skipped


def test_the_compaction_reader_still_refuses_marked_bookkeeping(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]))
    json_record._snapshots.clear()
    reading = claude.compactions(native.path)
    assert reading.reason is not None and 'unknown native data-flow metadata' in reading.reason


def test_read_through_appends_equals_a_whole_reading(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]), flow([tool_record(1), marked_send()]))
    compacted(native, marked_send())
    typed(native, 900)
    native.flush()
    rows = [json.loads(line) for line in native.path.read_text().splitlines()]
    whole = read(native)
    native.rows = []
    readings = []
    for row in rows:
        native.rows.append(row)
        native.flush()
        try:
            readings.append(max(ClaudeHarness().person_inputs(native.path, ())))
        except ValueError as error:
            readings.append(str(error))
    assert readings[-1] == max(whole) == at(900)
    assert ROW_WORDS not in readings
    times = [item for item in readings if not isinstance(item, str)]
    assert times == sorted(times)
