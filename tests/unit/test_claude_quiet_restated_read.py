"""A compaction snapshot that restates a marked Read event the quiet reader has already read is no new input.

Measured on Claude Code 2.1.331: the program writes its native Read event marked no_message: true alone in a plain
data-flow row, which the quiet reader already reads as bookkeeping, and then restates that same event in the next
compaction snapshot beside a response, a memory write of 55, the Remote Control link and the conversation's tool
references. The quiet reader reads such a snapshot as bookkeeping only where every marked Read in it is an event
the reader has already read in a plain row of the same record, earlier. A marked Read it has not read (a novel one,
one read only later, or one of another session) stays unknown, and so does every other near miss, in the words it
had before. Typing and Remote Control input after it still count. The shared recognizer and the receipt reader are
unchanged. Generated records only; no row of a real seat is copied.
"""

import pytest

from quarterdeck.harness import claude
from quarterdeck.harness.claude import ClaudeHarness

from .test_claude_quiet_flagged_bookkeeping import ROW_WORDS, marked_read, marked_send, with_typing
from .test_claude_quiet_remote_input import (  # noqa: F401 (fixture)
    EVENT, SESSION, at, event, flow, fresh_cache, phone, read, record, typed)

OTHER_READ = EVENT.format(43)
MEMORY_55 = ('synthetic_memory_' * 4)[:55]


def measured_snapshot(*marked, extra=()):
    """The measured snapshot's item kinds: one response, one memory write of 55, the Remote Control link, tool
    references, and the marked Read events given (by default the one read earlier)."""
    marked = marked or (marked_read(),)
    return flow([dict(response_id='msg_Synthetic1', mark_sent_by=SESSION, listed=[]),
                 dict(event_id=EVENT.format(55), touched=dict(action='write', kind='memory', id=MEMORY_55)),
                 dict(tool_name='RemoteControlLinked', event_id=EVENT.format(90)),
                 dict(tool_name='Read', tool_use_id='toolu_synthetic1'),
                 dict(tool_name='Bash', tool_use_id='toolu_synthetic2'),
                 *marked, *extra], snapshot=True)


def restated(tmp_path, *rows):
    """Typing, the plain marked Read row read as bookkeeping, a compaction, then ROWS."""
    native = with_typing(record(tmp_path), flow([marked_read()]))
    native.compact()
    native.rows.extend(rows)
    native.flush()
    return native


def test_the_measured_snapshot_restating_the_marked_read_already_read_is_no_new_input(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]))
    before = read(native)
    native.compact()
    native.rows.append(measured_snapshot())
    assert read(native) == before and max(before) == at(30)


def test_two_compactions_each_restating_it_are_no_new_input(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]))
    before = read(native)
    for _ in range(2):
        native.compact()
        native.rows.append(measured_snapshot())
    assert read(native) == before and max(before) == at(30)


def test_the_restatement_does_not_mask_typing_after_it(tmp_path):
    native = restated(tmp_path, measured_snapshot())
    typed(native, 900)
    assert max(read(native)) == at(900)


def test_the_restatement_does_not_mask_a_remote_input_after_it(tmp_path):
    native = restated(tmp_path, measured_snapshot())
    phone(native, 1200)
    assert max(read(native)) == at(1200)


def test_a_counted_remote_input_restated_beside_it_adds_nothing(tmp_path):
    native = with_typing(record(tmp_path), flow([marked_read()]))
    phone(native, 60)
    before = read(native)
    native.compact()
    native.rows.append(measured_snapshot(marked_read(), extra=(event(1),)))
    assert read(native) == before


NOVEL = {
    # a marked Read the reader has not read earlier in the record
    'never-read': lambda: measured_snapshot(marked_read(event_id=OTHER_READ)),
    'a-second-unread-one': lambda: measured_snapshot(marked_read(), marked_read(event_id=OTHER_READ)),
    # an input it does not count, beside the read one
    'beside-an-uncounted-remote-input': lambda: measured_snapshot(extra=(event(7),)),
    # any other item or mark
    'beside-an-unmeasured-item': lambda: measured_snapshot(extra=(dict(synthetic=True),)),
    'mark-false': lambda: measured_snapshot(marked_read(no_message=False)),
    'mark-text': lambda: measured_snapshot(marked_read(no_message='true')),
    'marked-another-tool': lambda: measured_snapshot(marked_read(tool_name='Bash')),
    'marked-remote-input': lambda: measured_snapshot(marked_read(tool_name='RemoteControlInput')),
    'marked-with-another-field': lambda: measured_snapshot(marked_read(source='synthetic')),
    # the row
    'another-session': lambda: dict(measured_snapshot(), sessionId='other-session'),
    'snapshot-false': lambda: dict(measured_snapshot(), snapshot=False),
    'row-with-another-field': lambda: dict(measured_snapshot(), agentId='synthetic-child'),
    'another-data-flow-version': lambda: dict(measured_snapshot(), v=2),
}


@pytest.mark.parametrize('case', NOVEL)
def test_every_novel_or_other_restatement_stays_unknown_in_its_earlier_words(tmp_path, case):
    native = restated(tmp_path, NOVEL[case]())
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) in ClaudeHarness.person_quiet_reasons


def test_a_snapshot_before_its_plain_row_is_not_a_restatement(tmp_path):
    native = with_typing(record(tmp_path))
    native.compact()
    native.rows.extend([measured_snapshot(), flow([marked_read()])])
    with pytest.raises(ValueError) as raised:
        read(native)
    assert str(raised.value) == ROW_WORDS


def test_a_plain_row_of_another_session_does_not_make_it_read(tmp_path):
    native = with_typing(record(tmp_path), dict(flow([marked_read()]), sessionId='other-session'))
    native.compact()
    native.rows.append(measured_snapshot())
    with pytest.raises(ValueError):
        read(native)


def test_a_marked_read_that_was_never_alone_in_a_plain_row_is_not_read(tmp_path):
    # Beside a response it is not the measured plain row, so it never counts as read.
    native = with_typing(record(tmp_path), flow([marked_read(), dict(response_id='msg_Synthetic1', listed=[])]))
    native.compact()
    native.rows.append(measured_snapshot())
    with pytest.raises(ValueError):
        read(native)


@pytest.mark.parametrize('version', ['2.1.330'])
def test_the_restatement_needs_the_measured_version(tmp_path, version):
    native = restated(tmp_path, measured_snapshot())
    for row in native.rows:
        if row.get('type') == 'user':
            row['version'] = version
    with pytest.raises(ValueError):
        read(native)


def test_the_snapshot_with_a_marked_session_write_keeps_its_own_reading(tmp_path):
    native = restated(tmp_path, measured_snapshot(marked_read(), marked_send()))
    with pytest.raises(ValueError):
        read(native)  # the two marks together were never measured in one snapshot


def test_the_shared_recognizer_and_the_receipt_reader_are_unchanged(tmp_path):
    snapshot = measured_snapshot()
    assert not claude.data_flow_metadata(snapshot)
    native = restated(tmp_path, snapshot)
    line = next(n for n, row in enumerate(native.rows, 1) if row.get('snapshot') is True)
    native.flush()
    skipped = {item['line'] for item in claude.inputs(native.path).skipped
               if item['reason'] == 'unknown native data-flow metadata'}
    assert line in skipped
