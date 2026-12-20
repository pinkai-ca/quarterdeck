"""The parser's proof that a file-history-snapshot row carried its snapshot field, which it removes before any reader.

claude_record removes the snapshot value from every file-history-snapshot row it projects. A row whose value it saw
and removed comes out as a SnapshotOmitted (a dated empty checkpoint as its FileHistoryCheckpoint subclass); a row
that never had the field stays a plain dict. Nothing of the value is kept, on the ordinary path or the large-row path,
and claude.measured_snapshot reads exactly the measured envelope from either. Generated rows only."""

import json

import pytest

from quarterdeck.harness import claude, claude_record
from quarterdeck.harness.claude_record import FileHistoryCheckpoint, SnapshotOmitted

SESSION = 'synthetic-snapshot-session'
STAMP = '2026-12-19T12:00:00.000Z'


def snapshot_row(value=..., **extra):
    row = dict(type='file-history-snapshot', messageId='synthetic-message', isSnapshotUpdate=False, **extra)
    if value is not ...:
        row['snapshot'] = value
    return row


def read(tmp_path, *rows):
    """The rows as claude_record's parse hands them to a reader."""
    path = tmp_path / f'{SESSION}.jsonl'
    lead = dict(type='user', sessionId=SESSION, timestamp=STAMP, isSidechain=False, uuid='synthetic-user',
                message=dict(role='user', content='Synthetic.'))
    path.write_text(''.join(json.dumps(row) + '\n' for row in (lead, *rows)))
    return claude_record.entries(path)[1:]


def test_a_seen_snapshot_value_is_removed_and_its_presence_kept(tmp_path):
    [row] = read(tmp_path, snapshot_row({'trackedFileBackups': {'synthetic.py': 'backup'}}))
    assert type(row) is SnapshotOmitted and not isinstance(row, FileHistoryCheckpoint)
    assert set(row) == {'type', 'messageId', 'isSnapshotUpdate'} and 'backup' not in json.dumps(row)
    assert claude.measured_snapshot(row)


def test_a_dated_empty_checkpoint_keeps_its_time_and_is_a_seen_snapshot(tmp_path):
    [row] = read(tmp_path, snapshot_row(dict(messageId='synthetic-message', trackedFileBackups={}, timestamp=STAMP)))
    assert type(row) is FileHistoryCheckpoint and isinstance(row, SnapshotOmitted)
    assert claude_record.file_history_checkpoint(row) == row.at is not None
    assert claude.measured_snapshot(row)


def test_a_row_that_never_had_the_field_proves_nothing(tmp_path):
    [row] = read(tmp_path, snapshot_row())
    assert type(row) is dict and set(row) == {'type', 'messageId', 'isSnapshotUpdate'}
    assert not claude.measured_snapshot(row), 'three keys alone: the field may never have existed'


def test_the_large_row_path_removes_the_value_and_keeps_the_proof(tmp_path):
    [row] = read(tmp_path, snapshot_row({'pad': 'x' * (claude_record.ROW_BYTES + 1024)}))
    assert type(row) is SnapshotOmitted and set(row) == {'type', 'messageId', 'isSnapshotUpdate'}
    assert len(json.dumps(row)) < 200, 'nothing of the value retained'
    assert claude.measured_snapshot(row)


def test_another_row_s_snapshot_key_is_neither_removed_nor_marked(tmp_path):
    other = dict(type='data-flow-records', v=1, sessionId=SESSION, records=[], snapshot=True)
    [row] = read(tmp_path, other)
    assert type(row) is dict and row.get('snapshot') is True


@pytest.mark.parametrize(('row', 'measured'), [
    (dict(type='file-history-snapshot', messageId='m', snapshot={}, isSnapshotUpdate=False), True),  # a full reading
    (SnapshotOmitted(type='file-history-snapshot', messageId='m', isSnapshotUpdate=False), True),
    (dict(type='file-history-snapshot', messageId='m', isSnapshotUpdate=False), False),  # unproved
    (SnapshotOmitted(type='file-history-snapshot', messageId='m', isSnapshotUpdate=False, extra=1), False),
    (SnapshotOmitted(type='file-history-snapshot', isSnapshotUpdate=False), False),  # a retained key missing
    (SnapshotOmitted(type='file-history-snapshot', messageId='m', snapshot={}, isSnapshotUpdate=False), False),
    (dict(type='file-history-snapshot', messageId='m', snapshot={}, isSnapshotUpdate=False, extra=1), False),
    (dict(type='file-history-snapshot', messageId='m', snapshot={}), False),
    (SnapshotOmitted(type='file-history-delta', messageId='m', isSnapshotUpdate=False), False),
    (None, False),
])
def test_measured_snapshot_reads_exactly_the_measured_envelope(row, measured):
    assert claude.measured_snapshot(row) is measured
