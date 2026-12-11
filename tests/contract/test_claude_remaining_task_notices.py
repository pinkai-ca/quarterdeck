"""Generated rows for exact Bash completion and the task-queue forms that still need proof."""

from datetime import timedelta
from itertools import product
import json

import pytest

from quarterdeck.harness import claude, claude_background as background, claude_record, json_record

from .test_claude_2331_background import (
    AT, SESSION, SHELL_CALL, bash_notice, native_end, queue, row, standalone_task_callback, write,
)
from .test_claude_2331_early_watch_notice import faulted as early_fault, turn as early_turn
from .test_claude_2331_notice_completion_forms import MEASURED, NO_MATCHES, OUTPUT, call_start
from .test_claude_enqueue_hold_expiry import carrier, delayed, dequeued, notice, typed
from .test_claude_monitor_callback import agree, launch, reasons, seat_record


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


def aggregate_stop():
    return ('<task-notification>\n<task-id>synthetic first task</task-id>\n<task-id>synthetic-second-task</task-id>\n'
            '<status>stopped</status>\n<summary>Generated stopped tasks</summary>\n'
            '<note>Generated transcript notice</note>\n</task-notification>')


def transcript_stop(text):
    return [queue(7, 'enqueue', content=text), queue(7.01, 'dequeue'), queue(7.021, 'enqueue'),
            queue(7.03, 'dequeue'),
            dict(type='file-history-snapshot', messageId='synthetic-history', isSnapshotUpdate=False,
                 snapshot=dict(messageId='synthetic-history', trackedFileBackups={}, timestamp=row('x', 7.04)['timestamp'])),
            row('user', 7.02, uuid='synthetic-transcript', parentUuid='synthetic-previous-end',
                promptId='synthetic-transcript-prompt', rowSource='harness', promptSource='system',
                queueSkipAttachments=True, queueTranscriptOnly=True, origin={'kind': 'task-notification'},
                message={'role': 'user', 'content': text})]


def start_with_unrelated_task():
    start = call_start('background', described=True)
    return start + [native_end(5, 'synthetic-previous-end', start[-1]['uuid'])]


def test_an_aggregate_stop_proves_only_its_transcript_transport(tmp_path, monkeypatch):
    start, rows = start_with_unrelated_task(), transcript_stop(aggregate_stop())
    record = seat_record(tmp_path, start)
    launch(record, -1)
    original, turns = claude.read(record)
    original_receipts = claude.inputs(record)
    for entry in rows:
        write(record, [entry], 'a')
        claude.read(record)
        claude.inputs(record)
    waiting = 'Synthetic ordinary input still waiting.'
    later = queue(8, 'enqueue', content=waiting)
    write(record, [later], 'a')
    state, after_turns, receipts = agree(tmp_path, record, start + rows + [later], (-1,))
    assert state.queue_error is None and not getattr(state, 'queue_holds', ())
    assert state.pending_tools == original.pending_tools == ('Bash',)
    assert after_turns == turns and state.completed_turns == original.completed_turns
    assert state.queued == (claude.UNRECORDED, waiting)
    assert [(item.text, item.kind) for item in receipts if item not in original_receipts] == [(waiting, 'queued')]
    assert 'task notification queue unresolved' not in reasons(receipts)
    reader = claude._Reader(record)
    assert reader.background.tasks[SHELL_CALL].terminal is None
    ledger = reader.task_queue.ledger
    slot = ledger.unique(rows[0]['content'])
    assert ledger.transcript_span(slot) is not None and ledger.consumption_span(slot) is None
    assert background.recorded_task_notice_text(rows[-1]) is None
    assert background.stopped_resume_notice(rows[-1], SESSION) is None
    assert member_rows(record) == ()
    cached = reading(record)
    json_record.release(record)
    monkeypatch.setattr(claude_record, '_scan_layout', full_reader)
    assert reading(record) == cached


@pytest.mark.parametrize('fault', [
    'duplicate carrier', 'different text', 'duplicate enqueue', 'ordinary input ahead', 'foreign queue',
    'foreign carrier', 'later version', 'missing transcript flag', 'repeated task', 'singleton', 'tool call',
    'missing checkpoint', 'different timing', 'unreadable gap', 'no launch', 'crossing launch', 'changed launch',
])
def test_an_aggregate_stop_requires_its_one_complete_joined_sequence(tmp_path, fault):
    text = aggregate_stop()
    if fault == 'repeated task':
        text = text.replace('synthetic-second-task', 'synthetic first task')
    elif fault == 'singleton':
        text = text.replace('<task-id>synthetic-second-task</task-id>\n', '')
    elif fault == 'tool call':
        text = text.replace('<status>', '<tool-use-id>synthetic-call</tool-use-id>\n<status>')
    start, rows = start_with_unrelated_task(), transcript_stop(text)
    carrier_row = rows[-1]
    launches = (-1, 7.015) if fault == 'crossing launch' else None if fault == 'no launch' else (-1,)
    if fault == 'different text':
        carrier_row['message']['content'] += '\n'
    elif fault == 'duplicate enqueue':
        rows.insert(1, queue(7.005, 'enqueue', content=text))
    elif fault == 'ordinary input ahead':
        rows.insert(0, queue(6, 'enqueue', content='Synthetic other input.'))
    elif fault == 'foreign queue':
        rows[1]['sessionId'] = 'synthetic-other-session'
    elif fault == 'foreign carrier':
        carrier_row['sessionId'] = 'synthetic-other-session'
    elif fault == 'later version':
        carrier_row['version'] = '2.1.333'
    elif fault == 'missing transcript flag':
        del carrier_row['queueTranscriptOnly']
    elif fault == 'missing checkpoint':
        del rows[-2]
    elif fault == 'different timing':
        carrier_row['timestamp'] = row('x', 7.019)['timestamp']
    record = seat_record(tmp_path, start + rows[:-1])
    if launches is not None:
        launch(record, *launches)
    claude.read(record)
    claude.inputs(record)
    if fault == 'unreadable gap':
        with record.open('a') as log:
            log.write('!\n')
    write(record, [carrier_row], 'a')
    if fault in ('duplicate carrier', 'changed launch'):
        assert claude.state(record).queue_error is None
        assert 'task notification queue unresolved' not in reasons(claude.inputs(record))
        if fault == 'duplicate carrier':
            duplicate = dict(carrier_row, uuid='synthetic-transcript-again')
            rows.append(duplicate)
            write(record, [duplicate], 'a')
        else:
            launches = (-1, 7.035)  # even the final checkpoint must belong to the carrier's launch
            launch(record, *launches)
    if fault == 'unreadable gap':
        cached = reading(record)
        json_record.release(record)
        assert reading(record) == cached
        assert cached[0] and 'task notification queue unresolved' in reasons(claude.inputs(record))
    else:
        state, _, receipts = agree(tmp_path, record, start + rows, launches)
        if fault == 'later version':
            # This later version's unmeasured notice was already held as a possible turn and unknown input.
            assert state.turn_open and getattr(state, 'unrecorded_hold', None)
            ledger = claude._Reader(record).task_queue.ledger
            assert ledger.transcript_span(ledger.unique(text)) is None
        else:
            assert state.queue_error and 'task notification queue unresolved' in reasons(receipts)
        if fault == 'ordinary input ahead':
            assert 'Synthetic other input.' in state.queued


def test_a_partial_transcript_carrier_cannot_finish_its_notice(tmp_path):
    start, rows = start_with_unrelated_task(), transcript_stop(aggregate_stop())
    record = seat_record(tmp_path, start + rows[:-1])
    launch(record, -1)
    claude.read(record)
    claude.inputs(record)
    with record.open('a') as log:
        log.write(json.dumps(rows[-1]))
    assert claude.state(record).queue_error
    with record.open('a') as log:
        log.write('\n')
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert state.queue_error is None and 'task notification queue unresolved' not in reasons(receipts)


def test_a_singleton_stopped_carrier_keeps_its_named_hold(tmp_path):
    text = ('<task-notification>\n<task-id>synthetic-task</task-id>\n<tool-use-id>synthetic-call</tool-use-id>\n'
            f'<status>stopped</status>\n<summary>Generated stopped task</summary>\n<note>{background.STOPPED_NOTE}</note>\n'
            '</task-notification>')
    start, rows = start_with_unrelated_task(), transcript_stop(text)
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert background.stopped_resume_notice(rows[-1], SESSION) == ('synthetic-call', 'synthetic-task')
    assert state.queue_error == background.STOPPED_RESUME
    assert 'task notification queue unresolved' in reasons(receipts)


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
