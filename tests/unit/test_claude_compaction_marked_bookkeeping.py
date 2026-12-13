"""The compaction count reads past measured bookkeeping marked no_message.

On Claude Code 2.1.331 the program may add no_message: true to two of its measured bookkeeping items: a native Read
event, alone in a plain data-flow row; and SendMessage's record of a write to a session, in a plain row of tool
records and restated in each compaction snapshot (with or without a Remote Control input beside it). The count
reads any exact data-flow-records envelope, so a near miss of those items still counts when the envelope is exact.
A foreign session, an extra key, another v, or snapshot not true still refuses. The receipt reader and the shared
recognizers are unchanged.
Generated records only (tests/compaction_shapes.py); no row of a real seat is copied.
"""

import pytest

from quarterdeck.harness import claude, json_record
from tests.compaction_shapes import Native

from .test_claude_quiet_flagged_bookkeeping import NEAR_MISSES, marked_read, marked_send, tool_record
from .test_claude_quiet_remote_input import SESSION, event, fresh_cache  # noqa: F401 (fixture)
from .test_compactions_incremental import candidate_boundary

VERSION = '2.1.331'


def records(items, **extra):
    return dict(type='data-flow-records', v=1, sessionId=SESSION, records=items, **extra)


def versioned(native, version=VERSION):
    for row in native.rows:
        if 'uuid' in row:
            row.setdefault('version', version)


def marked_record(tmp_path, *, snapshot_items=None, later=(), version=VERSION):
    """A turn; a marked Read alone; a turn whose rows carry the marked write among tool records; an automatic
    boundary whose snapshot restates the write; a later turn and boundary; then ``later``. Every row is built
    afresh, so a test that changes one changes no other test's record."""
    if snapshot_items is None:
        snapshot_items = (marked_send(),)
    native = Native(tmp_path / f'{SESSION}.jsonl', 'claude', conversation=SESSION)
    for row in native.rows:
        row['version'] = version
    native.call()
    native.result()
    native.finish()
    versioned(native, version)
    native.rows.append(records([marked_read()]))
    native.begin('Synthetic second task')
    native.rows[-1]['version'] = version
    native.rows.append(records([tool_record(1), tool_record(2), marked_send()]))
    native.finish()
    versioned(native, version)
    candidate_boundary(native, 'auto')
    native.rows[-1]['version'] = version
    native.rows.append(records([dict(tool_name='Read', tool_use_id='toolu_synthetic3'), *snapshot_items],
                               snapshot=True))
    native.begin('Synthetic third task')
    native.finish()
    versioned(native, version)
    candidate_boundary(native, 'auto')
    native.rows[-1]['version'] = version
    native.rows.extend(later)
    native.flush()
    return native


def reread(native):
    native.flush()
    json_record._snapshots.clear()
    return claude.compactions(native.path)


def test_both_marked_shapes_and_their_snapshot_count_through(tmp_path):
    reading = reread(marked_record(tmp_path))
    assert (reading.count, reading.reason) == (2, None)


def test_a_snapshot_restating_the_marked_write_beside_a_remote_input_counts_through(tmp_path):
    reading = reread(marked_record(tmp_path, snapshot_items=(event(1), marked_send())))
    assert (reading.count, reading.reason) == (2, None)


def test_a_later_compaction_is_still_counted(tmp_path):
    native = marked_record(tmp_path)
    assert reread(native).count == 2
    native.begin('Synthetic fourth task')
    native.finish()
    versioned(native)
    candidate_boundary(native, 'auto')
    native.rows.append(records([marked_send()], snapshot=True))
    assert (reread(native).count, reread(native).reason) == (3, None)


def test_the_same_record_without_marks_counts_the_same(tmp_path):
    """The marks change nothing about what is counted: the record reads as its unmarked twin does."""
    native = marked_record(tmp_path)
    marked = reread(native)
    for row in native.rows:
        for item in row.get('records') or ():
            item.pop('no_message', None) if item.get('tool_name') in ('Read', 'SendMessage') else None
    unmarked = reread(native)
    assert (marked.count, marked.reason) == (unmarked.count, unmarked.reason) == (2, None)


# Item shape is not a compaction check. These keep an exact envelope and the two boundaries still count.
# A foreign session, an extra key, another v, or snapshot not true still refuses.
COUNTED_NEAR_MISSES = {
    'read-mark-false', 'read-mark-none', 'read-mark-text', 'send-mark-false', 'read-another-field',
    'read-bad-event-id', 'read-another-tool', 'read-remote-input', 'read-remote-link', 'read-beside-a-response',
    'read-beside-a-tool-record', 'read-twice', 'read-in-a-snapshot', 'send-read-action', 'send-artifact-kind',
    'send-bad-id', 'send-another-tool', 'send-another-field', 'send-bad-call-id', 'send-beside-an-unmeasured-item',
    'send-in-a-snapshot-beside-an-unmeasured-item',
}


@pytest.mark.parametrize('case', NEAR_MISSES)
def test_every_near_miss_still_refuses_the_history(tmp_path, case):
    native = marked_record(tmp_path, later=[NEAR_MISSES[case]()])
    reading = reread(native)
    if case in COUNTED_NEAR_MISSES:
        assert (reading.count, reading.reason) == (2, None)
    else:
        assert reading.count is None and reading.reason.startswith(claude.HISTORY_REFUSED)


@pytest.mark.parametrize('version', ['2.1.330'])
def test_another_program_version_still_counts_an_exact_envelope(tmp_path, version):
    """The envelope is not gated on the program version. A 2.1.330 automatic boundary still counts, as before."""
    reading = reread(marked_record(tmp_path, version=version))
    assert (reading.count, reading.reason) == (2, None)


def test_the_count_follows_the_session_in_the_rows_not_the_file_name(tmp_path):
    native = marked_record(tmp_path)
    renamed = native.path.with_name('synthetic-other-name.jsonl')
    native.path.rename(renamed)
    json_record._snapshots.clear()
    reading = claude.compactions(renamed)
    assert (reading.count, reading.reason) == (2, None)


def test_the_receipt_reader_and_the_shared_recognizer_are_unchanged(tmp_path):
    native = marked_record(tmp_path)
    marked_lines = {n for n, row in enumerate(native.rows, 1)
                    if any(isinstance(item, dict) and item.get('no_message') is True
                           and item.get('tool_name') in ('Read', 'SendMessage') for item in row.get('records') or ())}
    assert len(marked_lines) == 3
    for line in marked_lines:
        assert not claude.data_flow_metadata(native.rows[line - 1])
    skipped = {item['line'] for item in claude.inputs(native.path).skipped
               if item['reason'] == 'unknown native data-flow metadata'}
    assert marked_lines <= skipped


def test_read_through_appends_equals_a_whole_reading(tmp_path):
    native = marked_record(tmp_path)
    rows, native.rows = native.rows, []
    for row in rows:
        native.rows.append(row)
        native.flush()
        claude.compactions(native.path)
    incremental = claude.compactions(native.path)
    json_record._snapshots.clear()
    whole = claude.compactions(native.path)
    assert (incremental.count, incremental.reason) == (whole.count, whole.reason) == (2, None)
