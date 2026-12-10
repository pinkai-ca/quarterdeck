"""Generated rows for exact Bash completion and the task-queue forms that still need proof."""

from datetime import timedelta
from itertools import product

import pytest

from quarterdeck.harness import claude, claude_background as background, claude_record, json_record

from .test_claude_2331_background import (
    AT, SESSION, SHELL_CALL, bash_notice, native_end, queue, row, standalone_task_callback, write,
)
from .test_claude_2331_early_watch_notice import faulted as early_fault, turn as early_turn
from .test_claude_2331_notice_completion_forms import MEASURED, NO_MATCHES, OUTPUT, call_start
from .test_claude_enqueue_hold_expiry import carrier, delayed, dequeued, notice, typed
from .test_claude_monitor_callback import launch, seat_record


def no_matches_rows():
    start = call_start('background', described=True)
    start.append(native_end(5, 'synthetic-previous-end', start[-1]['uuid']))
    text = bash_notice(7, output=OUTPUT)[0]['content'].replace(MEASURED, NO_MATCHES)
    return start, standalone_task_callback(text)


def reading(record):
    state = claude.state(record)
    receipts = claude.inputs(record)
    return state.queue_error, state.pending_tools, state.queued, state.consumed, (
        getattr(state, 'queue_holds', ())), tuple(receipts), receipts.diagnostics()


def member_rows(record):
    snapshot = claude_record.parse(record)
    previous = snapshot.readers.get(claude._Reader)
    reader = previous[0] if previous else claude._Reader(record, snapshot)
    return reader.task_queue.proved_dequeued_notice_rows(snapshot, claude.monitor_launch_scope(record))


def full_reader(*_args):
    raise claude_record.CompatibilityRefusal('generated whole reader comparison')


@pytest.mark.parametrize('fault', [None, 'wrong-parent', 'wrong-text', 'wrong-identity', 'other-version',
                                  'missing-ack', 'wrong-summary', 'duplicate', 'still-queued', 'person-ahead',
                                  'unrecorded-ahead', 'draft-returns-another-item'])
def test_no_matches_background_completion_needs_an_owned_dequeue(tmp_path, monkeypatch, fault):
    start, rows = no_matches_rows()
    enqueue, dequeue, carrier_row = rows[:3]
    if fault == 'wrong-parent':
        carrier_row['parentUuid'] = 'synthetic-other-end'
    elif fault == 'wrong-text':
        carrier_row['message']['content'] += '\n'
    elif fault == 'wrong-identity':
        enqueue['content'] = carrier_row['message']['content'] = enqueue['content'].replace(
            '<task-id>synthetic-shell', '<task-id>unowned-shell')
    elif fault == 'other-version':
        carrier_row['version'] = '2.1.333'
    elif fault == 'missing-ack':
        del start[2]['toolUseResult']['backgroundCwdHint']
    elif fault == 'wrong-summary':
        enqueue['content'] = carrier_row['message']['content'] = enqueue['content'].replace(
            'No matches found', 'Other result')
    elif fault == 'duplicate':
        rows.insert(1, dict(enqueue, timestamp=row('x', 7.005)['timestamp']))
    elif fault == 'still-queued':
        rows.remove(dequeue)
    elif fault == 'person-ahead':
        rows.insert(0, queue(6, 'enqueue', content='Generated input still waiting.'))
    elif fault == 'unrecorded-ahead':
        rows.insert(0, queue(6, 'enqueue'))
    elif fault == 'draft-returns-another-item':
        rows[:0] = [queue(6, 'enqueue', content='Generated editable input.'),
                    queue(6.1, 'enqueue'),
                    queue(6.2, 'popAll', content='Generated editable input.')]
    record = seat_record(tmp_path, start)
    launch(record, -1)
    with record.open('a') as stream:
        stream.write('\n')  # physical lines and parsed row ordinals differ
    reading(record)
    for entry in rows:
        write(record, [entry], 'a')
        cached = reading(record)
    task = claude._Reader(record).background.tasks[SHELL_CALL]
    expected_members = (tuple(range(len(start) + 2, len(start) + 5)),) if fault is None else ()
    if fault:
        assert task.terminal is None
        assert cached[0] and cached[-1]['queue_holds']
        if fault == 'person-ahead':
            assert cached[2] == ('Generated input still waiting.',)
        elif fault == 'unrecorded-ahead':
            assert cached[2] == (claude.UNRECORDED,)
    else:
        assert task.terminal == 'completed'
        assert cached[:5] == (None, (), (), (), ())
    assert member_rows(record) == expected_members
    json_record.release(record)
    assert reading(record) == cached
    assert member_rows(record) == expected_members
    json_record.release(record)
    monkeypatch.setattr(claude_record, '_scan_layout', full_reader)
    assert reading(record) == cached
    assert member_rows(record) == expected_members


@pytest.mark.parametrize('change', ['other-launch', 'unfinished-row', 'second-carrier', 'unreadable-row', 'duplicate'])
def test_a_member_proof_requires_the_same_readable_launch_and_one_carrier(tmp_path, change):
    start, rows = no_matches_rows()
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    reading(record)
    assert member_rows(record) == (tuple(range(len(start) + 1, len(start) + 4)),)
    snapshot = claude_record.parse(record)
    reader, _, _ = snapshot.readers[claude._Reader]
    foreign = claude_record.parse(seat_record(tmp_path / 'foreign', start + rows))
    assert reader.task_queue.proved_dequeued_notice_rows(foreign, claude.monitor_launch_scope(record)) == ()

    if change == 'other-launch':
        launch(record, -1, 6)
    elif change == 'unfinished-row':
        with record.open('a') as stream:
            stream.write('{}')
    elif change == 'second-carrier':
        write(record, [carrier(10, rows[0]['content'], rows[-1]['uuid'], 'synthetic-second-carrier')], 'a')
    elif change == 'unreadable-row':
        with record.open('a') as stream:
            stream.write('!\n')
    elif change == 'duplicate':
        write(record, [queue(10, 'enqueue', content=rows[0]['content'])], 'a')
    reading(record)
    assert member_rows(record) == ()


def held_rows(form):
    if form == 'carrier-unsettled':
        stopped = ('<task-notification>\n<task-id>synthetic-task</task-id>\n'
                   '<tool-use-id>synthetic-call</tool-use-id>\n<status>stopped</status>\n'
                   '<summary>Generated stopped task</summary>\n'
                   f'<note>{background.STOPPED_NOTE}</note>\n</task-notification>')
        return [typed(0), queue(2, 'enqueue', content=stopped), queue(3, 'dequeue'),
                row('user', 4, uuid='synthetic-stopped', promptId='synthetic-stop-prompt', rowSource='harness',
                    promptSource='system', queueSkipAttachments=True, queueTranscriptOnly=True,
                    origin={'kind': 'task-notification'}, message={'role': 'user', 'content': stopped})]
    if form == 'early-watch-binding-unproved':
        rows = early_turn() + early_fault('call-other-request')
        for entry in rows:
            for field in ('sessionId', 'session_id'):
                if field in entry:
                    entry[field] = SESSION
        return rows
    start, rows = dequeued()
    if form == 'enqueue-unproved':
        rows[0]['extra'] = True
        return start + rows[:1]
    if form == 'failed-bash-queue-carrier-unproved':
        text = notice().replace('<status>completed', '<status>failed').replace(
            'completed (exit code 0)', 'failed with exit code 2')
        return start + [queue(5, 'enqueue', content=text), queue(6, 'popAll')]
    if form == 'intervening-turn':
        start, rows = delayed()
        return start + rows[:3]
    if form == 'queue-disposition-unproved':
        return start + [rows[0], queue(6, 'popAll')]
    if form == 'recorded-carrier-unmatched':
        return start + rows[2:]
    return start + rows  # the dequeue is proved, but no Bash call owns it


@pytest.mark.parametrize('form', [
    'carrier-unsettled', 'dequeued-bash-owner-unproved', 'early-watch-binding-unproved', 'enqueue-unproved',
    'failed-bash-queue-carrier-unproved', 'intervening-turn', 'queue-disposition-unproved', 'recorded-carrier-unmatched',
])
def test_each_unproved_form_agrees_in_both_readers_and_has_no_members(tmp_path, monkeypatch, form):
    rows = held_rows(form)
    record = seat_record(tmp_path, rows[:1])
    launch(record, -1)
    reading(record)
    for entry in rows[1:]:
        write(record, [entry], 'a')
        cached = reading(record)
    assert cached[0] and any(form in report for report in cached[4]), cached
    assert cached[-1]['queue_holds'] == list(cached[4])
    assert member_rows(record) == ()
    json_record.release(record)
    assert reading(record) == cached
    assert member_rows(record) == ()
    json_record.release(record)
    monkeypatch.setattr(claude_record, '_scan_layout', full_reader)
    assert reading(record) == cached
    assert member_rows(record) == ()


@pytest.mark.parametrize('transcript_only', [False, True])
def test_delayed_carrier_must_open_a_consuming_turn(tmp_path, monkeypatch, transcript_only):
    start, rows = delayed()
    if transcript_only:
        rows[-3]['queueTranscriptOnly'] = True
    record = seat_record(tmp_path, start)
    launch(record, -1)
    reading(record)
    for entry in rows:
        write(record, [entry], 'a')
        cached = reading(record)

    assert bool(cached[0]) is transcript_only
    if transcript_only:
        assert any('intervening-turn' in reason for reason in cached[4])
        assert cached[-1]['queue_holds'] == list(cached[4])
    assert member_rows(record) == ()
    json_record.release(record)
    assert reading(record) == cached
    json_record.release(record)
    monkeypatch.setattr(claude_record, '_scan_layout', full_reader)
    assert reading(record) == cached


def test_head_dequeue_member_model_through_seven_operations():
    """The exact carrier can only take the unique notice the most recent native dequeue removed."""
    text = notice()
    operations = ('notice', 'person', 'unrecorded', 'dequeue', 'remove', 'draft-return', 'carrier')
    generated = []
    for step in range(7):
        at = AT + timedelta(seconds=step)
        generated.append({
            'notice': (queue(step, 'enqueue', content=text), at),
            'person': (queue(step, 'enqueue', content='Generated input'), at),
            'unrecorded': (queue(step, 'enqueue'), at),
            'dequeue': (queue(step, 'dequeue'), at),
            'remove': (queue(step, 'remove', content=text), at),
            'draft-return': (queue(step, 'popAll', content='Generated input'), at),
            'carrier': (dict(carrier(step, text, 'synthetic-parent'), uuid=f'synthetic-carrier-{step}'), at),
        })
    # Only a carrier can yield members. Every prefix ending in one is tested, including prefixes of longer traces.
    for length in range(7):
        for prefix in product(operations, repeat=length):
            ledger = background.QueueLedger(SESSION)
            waiting = []
            ambiguous = set()
            enqueues = echoes = 0
            last_dequeue = removed_notice = None
            original = None
            for step, operation in enumerate((*prefix, 'carrier'), 1):
                entry, at = generated[step - 1][operation]
                ledger.observe(entry, at)
                if operation in ('notice', 'person', 'unrecorded'):
                    waiting.append((step, operation))
                    if operation == 'notice':
                        enqueues += 1
                        original = ledger.current
                elif operation == 'dequeue':
                    last_dequeue = step
                    if len(waiting) > 1:
                        ambiguous.update(item for item, _ in waiting)
                    if waiting:
                        item, kind = waiting.pop(0)
                        if kind == 'notice' and item not in ambiguous:
                            removed_notice = step
                            echoes = 0
                elif operation == 'remove':
                    first_notice = next((item for item in waiting if item[1] == 'notice'), None)
                    if first_notice is not None:
                        waiting.remove(first_notice)
                elif operation == 'draft-return':
                    # The one waiting input, named by its own text, goes back to the draft; any other form names none.
                    if len(waiting) == 1 and waiting[0][1] == 'person' and waiting[0][0] not in ambiguous:
                        waiting.pop()
                    else:
                        ambiguous.update(item for item, _ in waiting)
                elif operation == 'carrier' and removed_notice is not None:
                    echoes += 1
            expected = (enqueues == 1 and last_dequeue is not None
                        and last_dequeue == removed_notice and echoes == 1)
            assert ledger.dequeued_carrier(original, entry['uuid'], at, last_dequeue) is expected, prefix
