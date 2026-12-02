"""Synthetic per-enqueue queue holds on 2.1.331: each discharged only by its own proved consumption."""

from datetime import timedelta
import json

import pytest

from quarterdeck import trusted_files
from quarterdeck.harness import claude, claude_background, claude_record
from quarterdeck.harness.types import Input

from .test_claude_2331_background import (AT, SESSION, absorbed_bash_transcript, native_end, queue, result, row,
                                          tool, write)
from .test_claude_monitor_callback import agree, launch, reasons, seat_record


UNRESOLVED = 'task notification queue unresolved'
PROMPT = 'synthetic-typed-prompt'


def notice(task='synthetic-gone', call='synthetic-gone-call'):
    """A measured completed Bash notice naming a task this record never started: the queue cannot take it."""
    return (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>{call}</tool-use-id>\n'
            f'<output-file>/synthetic/{task}.output</output-file>\n<status>completed</status>\n'
            f'<summary>Background command "Synthetic" completed (exit code 0)</summary>\n</task-notification>')


def typed(second, prompt=PROMPT, uuid='synthetic-typed'):
    return row('user', second, uuid=uuid, message=dict(role='user', content='synthetic prompt'),
               origin=dict(kind='human'), promptSource='typed', turnOrigin='human', promptId=prompt,
               turnPromptId=prompt)


def reply(second, uuid, parent):
    return row('assistant', second, uuid=uuid, parentUuid=parent,
               message=dict(role='assistant', content=[dict(type='text', text='Synthetic reply.')]))


def carrier(second, text, parent, prompt='synthetic-carrier-prompt'):
    return row('user', second, uuid='synthetic-carrier', parentUuid=parent, message=dict(role='user', content=text),
               origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run'),
               promptSource='system', rowSource='recorded', turnOrigin='task_notification',
               queueSkipAttachments=True, promptId=prompt, turnPromptId=prompt)


def dequeued(text=None):
    """An ended turn, then the notice's enqueue, its textless dequeue at the head, its carrier, a reply and its end."""
    text = text or notice()
    first = typed(0)
    answer = reply(1, 'synthetic-answer', first['uuid'])
    start = [first, answer, native_end(2, 'synthetic-previous-end', answer['uuid'])]
    deliver = carrier(5.02, text, 'synthetic-previous-end')
    answered = reply(6, 'synthetic-callback-reply', deliver['uuid'])
    rows = [queue(5, 'enqueue', content=text), queue(5.01, 'dequeue'), deliver, answered,
            native_end(7, 'synthetic-callback-end', answered['uuid'])]
    return start, rows


def delayed(text=None):
    """The same dequeue at the head, but a typed turn comes before the carrier: the queue holds at that turn, and the
    late carrier is still this enqueue's own one consumption, ending in its own turn."""
    text = text or notice()
    start, rows = dequeued(text)
    enqueue, dequeue, deliver, answered, end = rows
    between = typed(5.5, 'synthetic-between-prompt', 'synthetic-between')
    between_reply = reply(5.7, 'synthetic-between-reply', between['uuid'])
    between_end = native_end(5.9, 'synthetic-between-end', between_reply['uuid'])
    deliver.update(parentUuid=between_end['uuid'], timestamp=row('x', 6.02)['timestamp'])
    answered['timestamp'], end['timestamp'] = row('x', 6.5)['timestamp'], row('x', 7)['timestamp']
    return start, [enqueue, dequeue, between, between_reply, between_end, deliver, answered, end]


def absorbed(text=None):
    """A notice enqueued during a typed turn, held at the next model row, then removed as absorbed_mid_turn and bound
    through its one attachment to that turn's own tool result, and the turn's own end."""
    text = text or notice()
    first = typed(0)
    call = tool(1, 'synthetic-read', 'Read', file_path='/synthetic')
    call.update(uuid='synthetic-call-row', parentUuid=first['uuid'])
    start = [first]
    removal = queue(3, 'remove', content=text, reason='absorbed_mid_turn', commandUuid='synthetic-command',
                    deliveryId='synthetic-delivery')
    done = result(3.5, 'synthetic-read', 'synthetic')
    done.update(uuid='synthetic-result', parentUuid=call['uuid'], sourceToolAssistantUUID=call['uuid'],
                promptId=PROMPT)
    attachment = row('attachment', 3.6, uuid='synthetic-attachment', parentUuid=done['uuid'], attachment=dict(
        type='queued_command', prompt=text, source_uuid='synthetic-command', delivery_id='synthetic-delivery',
        commandMode='task-notification', origin=dict(kind='task-notification', producer='session-task')))
    answered = reply(4, 'synthetic-final', attachment['uuid'])
    rows = [queue(.5, 'enqueue', content=text), call, removal, done, attachment, answered,
            native_end(5, 'synthetic-turn-end', answered['uuid'])]
    return start, rows


def read(tmp_path, rows, launches=(-1,)):
    record = seat_record(tmp_path, rows)
    if launches is not None:
        launch(record, *launches)
    state, _, receipts = agree(tmp_path, record, rows, launches)
    return record, state, receipts


def cleared(state, receipts):
    return state.queue_error is None and state.pending_tools == () and not receipts.skipped


def held(state, receipts):
    return state.queue_error == UNRESOLVED and state.pending_tools is None and reasons(receipts) == [UNRESOLVED]


def test_recorded_bash_absorption_settles_under_a_saved_launch(tmp_path):
    start, rows, tail = absorbed_bash_transcript()
    enqueue, _, _, _, removal, _, attachment = rows
    # Give the notice a different output so the queue reading alone must account for its absorption.
    text = enqueue['content'].replace('/synthetic/shell.output', '/synthetic/other-shell.output')
    enqueue['content'] = removal['content'] = attachment['attachment']['prompt'] = text
    tail[-1] = native_end(8, 'synthetic-turn-end', attachment['uuid'])
    taken, waiting = 'Synthetic taken input.', 'Synthetic waiting input.'
    record = seat_record(tmp_path, start + rows + tail + [
        queue(9, 'enqueue', content=taken), queue(10, 'remove', content=taken),
        queue(11, 'enqueue', content=waiting),
    ])
    launch(record, -1)

    state = claude.state(record)
    receipts = claude.inputs(record)
    assert state.queued == (waiting,)
    assert state.consumed == (taken,)
    assert receipts == [Input('synthetic prompt', AT),
                        Input(taken, AT + timedelta(seconds=9), 'consumed', AT + timedelta(seconds=10)),
                        Input(waiting, AT + timedelta(seconds=11), 'queued')]
    assert state.queue_error is None, receipts.diagnostics()
    assert not receipts.skipped


@pytest.mark.parametrize('form', ['delayed', 'absorbed'])
def test_a_hold_is_discharged_by_its_own_consumption_at_its_turns_end(tmp_path, form):
    start, rows = delayed() if form == 'delayed' else absorbed()
    record = seat_record(tmp_path, start + rows[:-1])
    launch(record, -1)
    for count in range(len(rows) - 1):
        partial = seat_record(tmp_path / f'step-{count}', start + rows[:count + 1])
        launch(partial, -1)
        assert claude.state(partial).queue_error in (None, UNRESOLVED)
    assert claude.state(record).queue_error == UNRESOLVED  # held until its consuming turn's own end
    with record.open('a') as stream:
        stream.write(json.dumps(rows[-1]))
    assert claude.state(record).queue_error == UNRESOLVED  # an end not yet complete proves nothing
    with record.open('a') as stream:
        stream.write('\n')
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    reader = claude._Reader(record)
    assert reader.task_queue.holds and not reader.task_queue.causes  # discharged, never forgotten
    assert state.queue_error is None and not receipts.skipped and state.queued == ()
    if form == 'delayed':
        assert state.pending_tools == ()  # its private carrier names a call this record never started
    else:
        # The absorbed remove and attachment reach the Bash reading, which keeps a notice for a call it never saw
        # start as early evidence: that separate tool uncertainty stays.
        assert state.pending_tools is None and reader.background.early


@pytest.mark.parametrize('fault', ['still-queued', 'duplicate', 'second-carrier', 'no-end', 'zero-end',
                                   'compacted', 'resume', 'later-launch', 'no-launch', 'foreign-dequeue',
                                   'ahead-input', 'unattributed', 'undated-enqueue', 'popall'])
def test_a_dequeued_hold_stays_without_its_exact_consumption(tmp_path, fault):
    text = notice()
    start, rows = delayed(text)
    launches = (-1,)
    if fault == 'still-queued':
        rows = rows[:1] + [typed(6, 'synthetic-next', 'synthetic-next-typed')]
    elif fault == 'duplicate':
        rows.append(queue(8, 'enqueue', content=text))
    elif fault == 'second-carrier':
        rows.append(carrier(8, text, 'synthetic-callback-end', 'synthetic-second'))
    elif fault == 'no-end':
        rows.pop()
    elif fault == 'zero-end':
        rows[-1]['durationMs'] = 0
    elif fault == 'compacted':
        rows.insert(7, row('system', 6.7, uuid='synthetic-compact', parentUuid='synthetic-callback-reply',
                           subtype='compact_boundary', compactMetadata=dict(trigger='auto')))
    elif fault == 'resume':
        rows.insert(1, dict(type='derived-from', v=1, sessionId=SESSION,
                            sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'later-launch':
        launches = (-1, 5.5)  # a launch between the enqueue and its consuming end
    elif fault == 'no-launch':
        launches = None
    elif fault == 'foreign-dequeue':
        rows[1]['sessionId'] = 'synthetic-other-session'
    elif fault == 'ahead-input':
        rows.insert(0, queue(4, 'enqueue', content='a person input ahead'))
    elif fault == 'unattributed':
        rows = rows[5:]  # a carrier and turn with no enqueue of their own
        rows[0]['parentUuid'] = 'synthetic-previous-end'
    elif fault == 'undated-enqueue':
        rows[0]['timestamp'] = rows[0]['timestamp'].split('+')[0]
    elif fault == 'popall':
        rows.insert(1, queue(5.005, 'popAll', content=''))
    _, state, receipts = read(tmp_path, start + rows, launches)
    assert state.queue_error is not None and state.pending_tools is None and receipts.skipped
    # Every hold left is named in both walks; a consumption outside one launch is named as that.
    assert state.queue_holds and receipts.diagnostics()['queue_holds'] == list(state.queue_holds)
    if fault in ('later-launch', 'no-launch'):
        assert state.queue_holds == ('task queue: consumption-launch-unproved',)
    if fault == 'ahead-input':
        assert state.queued == ('a person input ahead',)  # a person's queued input is kept


@pytest.mark.parametrize('fault', ['wrong-result', 'duplicate-result', 'earlier-turn', 'other-prompt',
                                   'foreign-remove', 'foreign-attachment', 'interrupted-end', 'no-end',
                                   'same-ids', 'reused-ids', 'second-attachment', 'other-disposition',
                                   'inexact-remove', 'attachment-before-remove', 'outside-turn'])
def test_an_absorbed_hold_needs_the_exact_result_turn_and_end(tmp_path, fault):
    text = notice()
    start, rows = absorbed(text)
    enqueue, call, removal, done, attachment, answered, end = rows
    if fault == 'wrong-result':
        attachment['parentUuid'] = 'synthetic-unrelated-result'
    elif fault == 'duplicate-result':
        again = dict(done, timestamp=row('user', 3.55)['timestamp'])
        rows.insert(4, again)
    elif fault == 'earlier-turn':
        # The attachment names a result from before the enqueue, not one of the turn it was absorbed into.
        rows[:] = [call, done, enqueue, removal, attachment, answered, end]
        call['timestamp'], done['timestamp'] = row('x', .2)['timestamp'], row('x', .3)['timestamp']
    elif fault == 'other-prompt':
        done['promptId'] = 'synthetic-other-prompt'
    elif fault == 'foreign-remove':
        removal['sessionId'] = 'synthetic-other-session'
    elif fault == 'foreign-attachment':
        attachment['sessionId'] = 'synthetic-other-session'
    elif fault == 'interrupted-end':
        rows.insert(6, row('system', 4.5, uuid='synthetic-compact', parentUuid=answered['uuid'],
                           subtype='compact_boundary', compactMetadata=dict(trigger='auto')))
        end['parentUuid'] = 'synthetic-compact'
    elif fault == 'no-end':
        rows.pop()
    elif fault == 'same-ids':
        removal['deliveryId'] = attachment['attachment']['delivery_id'] = 'synthetic-command'
    elif fault == 'reused-ids':
        rows.append(queue(6, 'enqueue', content='a person input'))
        rows.append(queue(6.5, 'remove', content='a person input', reason='absorbed_mid_turn',
                          commandUuid='synthetic-command', deliveryId='synthetic-other-delivery'))
    elif fault == 'second-attachment':
        rows.insert(5, dict(attachment, uuid='synthetic-second-attachment'))
    elif fault == 'other-disposition':
        removal['reason'] = 'delivered_to_agent'
    elif fault == 'inexact-remove':
        removal['extra'] = True
    elif fault == 'attachment-before-remove':
        rows[:] = [enqueue, call, done, attachment, removal, answered, end]
    elif fault == 'outside-turn':
        start.append(native_end(.2, 'synthetic-early-end', start[0]['uuid']))  # no turn is open at the enqueue
    _, state, receipts = read(tmp_path, start + rows)
    assert state.queue_error is not None and state.pending_tools is None and receipts.skipped


def test_two_successive_holds_keep_their_own_enqueues(tmp_path):
    first_text, second_text = notice('synthetic-one', 'synthetic-one-call'), notice('synthetic-two', 'synthetic-two-call')
    start, rows = delayed(first_text)
    later = [queue(10, 'enqueue', content=second_text), typed(11, 'synthetic-next', 'synthetic-next-typed')]
    record, state, receipts = read(tmp_path, start + rows + later)
    assert held(state, receipts)
    queue_reader = claude._Reader(record).task_queue
    slots = {hold.slot.text: queue_reader.discharged(hold) for hold in queue_reader.holds.values()}
    assert slots == {first_text: True, second_text: False}


def test_a_discharged_notice_keeps_the_tool_it_names_unknown(tmp_path):
    shell = row('assistant', .5, uuid='synthetic-shell-row', parentUuid='synthetic-typed', message=dict(
        role='assistant', content=[dict(type='tool_use', id='synthetic-shell-call', name='Bash',
                                        input=dict(command='sleep 9', description='Synthetic',
                                                   run_in_background=True))]))
    ack = result(.7, 'synthetic-shell-call', 'synthetic acknowledgement', backgroundTaskId='synthetic-shell',
                 interrupted=False, isImage=False, noOutputExpected=False, stdout='', stderr='')
    ack.update(uuid='synthetic-shell-ack', parentUuid=shell['uuid'], sourceToolAssistantUUID=shell['uuid'],
               promptId=PROMPT)
    start, rows = delayed(notice('synthetic-shell', 'synthetic-shell-call'))
    start[1]['parentUuid'] = ack['uuid']
    start[1:1] = [shell, ack]
    record, state, receipts = read(tmp_path, start + rows)
    assert state.queue_error is None and not receipts.skipped  # the queue hold is discharged
    assert state.pending_tools is None  # but the Bash task its notice names stays unknown
    task = claude._Reader(record).background.tasks['synthetic-shell-call']
    assert task.invalid and 'held-task-notification' in task.evidence_errors


def test_a_warm_reading_discharges_when_the_end_arrives(tmp_path):
    start, rows = delayed()
    record = seat_record(tmp_path, start + rows[:-1])
    launch(record, -1)
    assert claude.state(record).queue_error == UNRESOLVED and reasons(claude.inputs(record)) == [UNRESOLVED]
    write(record, rows[-1:], 'a')
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert cleared(state, receipts)
    history = trusted_files.folder(record.parents[5], 'quill') / trusted_files.LAUNCHES
    history.unlink()  # the launch beside the record is read again on every reading
    assert claude.state(record).queue_error == UNRESOLVED and reasons(claude.inputs(record)) == [UNRESOLVED]


def test_the_measured_settlements_are_unchanged(tmp_path):
    """A hold that never existed is not created: the ordinary dequeued person input and receipts read as before."""
    first = typed(0)
    answer = reply(1, 'synthetic-answer', first['uuid'])
    rows = [first, answer, native_end(2, 'synthetic-end', answer['uuid']),
            queue(3, 'enqueue', content='a person input'), queue(3.01, 'dequeue')]
    _, state, receipts = read(tmp_path, rows)
    assert state.queue_error is None and not receipts.skipped
    assert claude._Reader(seat_record(tmp_path / 'again', rows)).task_queue.holds == {}


def test_a_consumed_notice_whose_bash_owner_is_unproved_stays_held(tmp_path):
    """Its enqueue is consumed at the head by its one carrier and its own ended turn, but no Bash task of this walk
    owns the notice: the ownership hold is not a queue hold, and consumption never discharges it."""
    start, rows = dequeued()
    record, state, receipts = read(tmp_path, start + rows)
    assert held(state, receipts)
    queue_reader = claude._Reader(record).task_queue
    assert queue_reader.causes == {'dequeued-bash-owner-unproved'}
    (hold,) = queue_reader.holds.values()
    assert queue_reader.ledger.proved(hold.slot) and not queue_reader.discharged(hold)


def held_callback_with_bash():
    """A Monitor callback held for its owner (no acknowledgement), consumed at the exact head by its one recorded
    carrier, whose own turn starts a Bash with its own acknowledgement; that Bash later reports by its own dequeued
    notice and turn."""
    from .test_claude_monitor_callback import callback, downstream_bash, monitor_payload, monitor_start
    start = monitor_start()
    del start[2]
    start[-1]['parentUuid'] = start[1]['uuid']
    rows = callback(monitor_payload())
    call, ack, later = downstream_bash()
    rows[3]['parentUuid'] = ack['uuid']
    rows[3]['message'].update(model='synthetic-model', usage=dict(input_tokens=5, output_tokens=7))
    rows[3:3] = [call, ack]
    return start, rows, later


def callback_turn(turns):
    found = [turn for turn in turns if turn.started == AT + timedelta(seconds=7.02)]
    assert len(found) == 1
    return found[0]


def test_a_bash_from_a_consumed_held_callback_is_read_in_both_walks(tmp_path):
    from .test_claude_monitor_callback import BASH_CALL
    start, rows, later = held_callback_with_bash()
    record, state, receipts = read(tmp_path, start + rows + later)
    live = claude._Reader(record)
    # The Monitor's own owner hold stays in both walks; the Bash it started is owned by its own proof in both.
    assert live.task_queue.causes == {'monitor-callback-owner-unproved'}
    assert live.background.tasks[BASH_CALL].terminal == 'completed' and live.tools_known
    assert state.queue_error == UNRESOLVED and reasons(receipts) == [UNRESOLVED]
    _, turns = claude.read(record)
    turn = callback_turn(turns)
    assert turn in state.completed_turns and turn.input == '' and turn.tokens.written == 7
    assert [item.text for item in receipts] == ['synthetic prompt']  # no person's input credit


@pytest.mark.parametrize('fault', ['duplicate', 'second-carrier', 'unrelated-duration', 'no-launch', 'later-launch',
                                   'foreign-dequeue', 'not-at-head'])
def test_both_walks_stay_conservative_on_an_unproved_callback_turn(tmp_path, fault):
    from .test_claude_monitor_callback import BASH_CALL, monitor_payload
    start, rows, later = held_callback_with_bash()
    launches = (-1,)
    if fault == 'duplicate':
        later.append(queue(20, 'enqueue', content=monitor_payload()))
    elif fault == 'second-carrier':
        later.append(carrier(20, monitor_payload(), 'synthetic-downstream-end', 'synthetic-late'))
    elif fault == 'unrelated-duration':
        rows[-1]['parentUuid'] = 'synthetic-unrelated-reply'
    elif fault == 'no-launch':
        launches = None
    elif fault == 'later-launch':
        launches = (-1, 7.5)
    elif fault == 'foreign-dequeue':
        rows[1]['sessionId'] = 'synthetic-other-session'
    elif fault == 'not-at-head':
        rows.insert(0, queue(6.5, 'enqueue', content='a person input ahead'))
    record, state, receipts = read(tmp_path, start + rows + later, launches)
    assert state.queue_error is not None and state.pending_tools is None and receipts.skipped
    _, turns = claude.read(record)
    found = [turn for turn in turns if turn.started == AT + timedelta(seconds=7.02)]
    assert not found or (found[0].successful is None and found[0] not in state.completed_turns)
    if fault == 'not-at-head':
        assert 'a person input ahead' in state.queued  # kept, beside the event the queue did not take
    # The later notice gets no ownership from the carrier's turn: where that turn opened provisionally, the
    # settlement that used its Bash rests on it and holds; where it never opened, the live walk has no such task.
    live = claude._Reader(record)
    owners = live.task_queue.provisional_owners
    if fault in ('duplicate', 'second-carrier', 'unrelated-duration'):
        assert 'dequeued-bash-owner-unproved' in live.task_queue.causes and owners
    elif fault in ('no-launch', 'later-launch'):
        (rested,) = owners.values()
        proved = live.task_queue.ledger.consumption_span(rested)
        assert proved is not None, 'its consumption is proved by the record'
        assert proved in live.task_queue.expiry_spans()  # then refused by its launch
        assert state.queue_error == UNRESOLVED
    else:
        assert not owners and BASH_CALL not in live.background.tasks  # no turn opened: nothing registered live
        assert 'dequeued-bash-owner-unproved' in live.task_queue.causes
    if owners:
        assert callback_turn(turns).tokens.written == 7  # an opened turn keeps its observed usage


def test_a_proved_carrier_turn_is_revoked_by_later_evidence(tmp_path):
    from .test_claude_monitor_callback import monitor_payload
    start, rows, later = held_callback_with_bash()
    record, state, _ = read(tmp_path, start + rows + later)
    assert claude._Reader(record).task_queue.causes == {'monitor-callback-owner-unproved'}
    _, turns = claude.read(record)
    assert callback_turn(turns) in state.completed_turns
    history = trusted_files.folder(record.parents[5], 'quill') / trusted_files.LAUNCHES
    saved = history.read_text()
    history.unlink()  # a warm reading after the launch history goes
    state, turns = claude.read(record)
    assert state.queue_error == UNRESOLVED and state.pending_tools is None
    assert callback_turn(turns) not in state.completed_turns and reasons(claude.inputs(record)) == [UNRESOLVED]
    history.write_text(saved)
    state, turns = claude.read(record)
    assert callback_turn(turns) in state.completed_turns
    write(record, [queue(30, 'enqueue', content=monitor_payload())], 'a')  # a duplicate of the event, appended later
    state, turns = claude.read(record)
    live = claude._Reader(record)
    assert 'dequeued-bash-owner-unproved' in live.task_queue.causes
    assert callback_turn(turns) not in state.completed_turns and callback_turn(turns).tokens.written == 7
    appended = start_rows = start + rows + later + [queue(30, 'enqueue', content=monitor_payload())]
    agree(tmp_path, record, appended, (-1,))  # the warm reading equals a cold one of the same bytes and launch
    assert claude._Reader(seat_record(tmp_path / 'cold', start_rows)).task_queue.causes == live.task_queue.causes
