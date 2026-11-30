"""Synthetic standalone Monitor callbacks on 2.1.331, owned by their seat's saved launch."""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import idle, trusted_files
from quarterdeck.harness import claude, claude_background, claude_record, claude_watch

from .test_claude_2331_background import (AT, MONITOR_CALL, MONITOR_TASK, SESSION, VERSION, monitor_payload,
                                          native_end, queue, result, row, tool, write)


UNRESOLVED = 'task notification queue unresolved'
LAUNCH = claude_background.UNPROVED_MONITOR_LAUNCH
PROMPT = 'synthetic-monitor-prompt'
CALLBACK = 'synthetic-callback-prompt'
BASH_CALL = 'synthetic-downstream-call'
BASH_TASK = 'synthetic-downstream'
BASH_OUTPUT = '/synthetic/downstream.output'


def stamp(second):
    return (AT + timedelta(seconds=second)).isoformat()


def seat_record(base, rows):
    path = base / 'runtime/seats/quill/home/projects/workspace' / f'{SESSION}.jsonl'
    write(path, rows)
    return path


def launch(path, *seconds, pin=True):
    """The saved launch of the newest second, its retained history and the record pin, as the service writes them."""
    folder = trusted_files.make(path.parents[5], 'quill')
    newest = seconds[-1]
    data = dict(at=stamp(newest), pane='%21', pid=52345, pool='synthetic', harness='claude', version=VERSION,
                resume=SESSION if len(seconds) > 1 else None)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(data))
    (folder / trusted_files.LAUNCHES).write_text(''.join(
        json.dumps(dict(record=str(path), at=stamp(second), pool='synthetic', harness='claude')) + '\n'
        for second in seconds))
    if pin:
        (folder / trusted_files.RECORD).write_text(str(path) + '\n')


def monitor_start():
    """A typed turn that starts one Monitor and ends: its call, its measured acknowledgement and the timed end."""
    typed = row('user', 0, uuid='synthetic-typed', message=dict(role='user', content='synthetic prompt'),
                origin=dict(kind='human'), promptSource='typed', turnOrigin='human', promptId=PROMPT,
                turnPromptId=PROMPT)
    call = tool(1, MONITOR_CALL, 'Monitor', command='synthetic', timeout_ms=300000)
    call.update(uuid='synthetic-monitor-start', parentUuid=typed['uuid'])
    ack = result(1.5, MONITOR_CALL, f'Monitor started: {MONITOR_TASK}', persistent=False, timeoutMs=300000,
                 taskId=MONITOR_TASK)
    ack.update(uuid='synthetic-monitor-ack', parentUuid=call['uuid'], sourceToolAssistantUUID=call['uuid'],
               promptId=PROMPT)
    return [typed, call, ack, native_end(3, 'synthetic-previous-end', ack['uuid'])]


def callback(text, *, task_only=False, second=7):
    """The adjacent enqueue, textless dequeue, recorded carrier, a reply and the callback's own timed end."""
    origin = dict(kind='task-notification', producer='session-task')
    if not task_only:
        origin['runId'] = 'synthetic-run'
    carrier = row('user', second + .02, uuid='synthetic-callback', parentUuid='synthetic-previous-end',
                  message=dict(role='user', content=text), origin=origin, promptSource='system',
                  rowSource='recorded', turnOrigin='task_notification', queueSkipAttachments=True,
                  promptId=CALLBACK, turnPromptId=CALLBACK)
    reply = row('assistant', second + 1, uuid='synthetic-callback-reply', parentUuid=carrier['uuid'],
                message=dict(role='assistant', content=[dict(type='text', text='Synthetic callback reply.')]))
    return [queue(second, 'enqueue', content=text), queue(second + .01, 'dequeue'), carrier, reply,
            native_end(second + 2, 'synthetic-callback-end', reply['uuid'])]


def agree(tmp_path, record, rows, launches):
    """Warm and cold readings of the same rows, each under its own saved launch, must agree."""
    warm, turns = claude.read(record)
    cold_record = seat_record(tmp_path / 'cold', rows)
    if launches is not None:
        launch(cold_record, *launches)
    cold, cold_turns = claude.read(cold_record)
    assert replace(warm, last_write=cold.last_write) == cold and turns == cold_turns
    receipts, cold_receipts = claude.inputs(record), claude.inputs(cold_record)
    assert receipts == cold_receipts and receipts.skipped == cold_receipts.skipped
    return warm, turns, receipts


def reasons(receipts):
    return [item['reason'] for item in receipts.skipped if item['kind'] == 'queue-operation']


@pytest.mark.parametrize('task_only', [False, True], ids=['terminal', 'task-only'])
def test_an_owned_monitor_callback_settles_at_its_own_end(tmp_path, task_only):
    start = monitor_start()
    payload = monitor_payload(task_only=task_only)
    rows = callback(payload, task_only=task_only)
    record = seat_record(tmp_path, start + rows[:2])
    launch(record, -1)
    waiting = claude.state(record)
    assert waiting.queue_error == UNRESOLVED and waiting.queued == () and waiting.pending_tools is None
    for entry in rows[2:4]:
        write(record, [entry], 'a')
        state = claude.state(record)
        assert state.queue_error == UNRESOLVED and state.turn_open is True and state.pending_tools is None
        assert reasons(claude.inputs(record)) == [UNRESOLVED]
    with record.open('a') as stream:
        stream.write(json.dumps(rows[-1]))  # an end not yet complete settles nothing
    assert claude.state(record).queue_error == UNRESOLVED
    with record.open('a') as stream:
        stream.write('\n')
    state, turns, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert state.queue_error is None and state.turn_open is False and state.pending_tools == ()
    assert state.queued == state.consumed == () and not receipts.skipped
    assert [item.text for item in receipts] == ['synthetic prompt']
    assert [(turn.started, turn.input) for turn in turns if turn.input == ''] == [(AT + timedelta(seconds=7.02), '')]


@pytest.mark.parametrize('fault', ['missing', 'unpinned', 'stale', 'crossing', 'resume', 'later-window'])
def test_monitor_evidence_needs_one_proved_launch(tmp_path, fault):
    start = monitor_start()
    rows = callback(monitor_payload())
    launches = {'missing': None, 'unpinned': (-1,), 'stale': (2,), 'crossing': (-1, 5), 'resume': (-1, 5),
                'later-window': (-1, 20)}[fault]
    if fault == 'resume':
        # The Monitor's own call and acknowledgement come before a resume lineage: the session alone is no owner.
        start.insert(3, dict(type='derived-from', v=1, sessionId=SESSION,
                             sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    record = seat_record(tmp_path, start + rows)
    if launches is not None:
        launch(record, *launches, pin=fault != 'unpinned')
    if fault == 'later-window':
        # The callback lies wholly inside the first retained launch: the history proves it, so it settles.
        state, _, receipts = agree(tmp_path, record, start + rows, launches)
        assert state.queue_error is None and not receipts.skipped
        return
    state = claude.state(record)
    assert state.queue_error == LAUNCH and state.pending_tools is None and state.queued == ()
    assert reasons(claude.inputs(record)) == [LAUNCH]
    # The landed hold details name the launch hold in both walks, whether a cause or the launch window holds it.
    assert state.queue_holds == (f'task queue: {LAUNCH}',)
    assert claude.inputs(record).diagnostics()['queue_holds'] == list(state.queue_holds)


def test_a_launch_that_changes_between_reads_proves_nothing(tmp_path, monkeypatch):
    start = monitor_start()
    rows = callback(monitor_payload())
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    assert claude.state(record).queue_error is None
    read, seen = claude_watch.joined_launches, []

    def changing(path):
        scope = read(path)
        seen.append(scope)
        return scope if len(seen) % 2 else (replace_launch(scope) if scope is not None else None)

    monkeypatch.setattr(claude_watch, 'joined_launches', changing)
    assert claude.state(record).queue_error == LAUNCH
    assert reasons(claude.inputs(record)) == [LAUNCH]


def replace_launch(scope):
    launch_data, history = scope
    return dict(launch_data, pid=launch_data['pid'] + 1), history


def test_the_launch_is_read_fresh_beside_a_cached_record(tmp_path):
    start = monitor_start()
    rows = callback(monitor_payload())
    record = seat_record(tmp_path, start + rows)
    assert claude.state(record).queue_error == LAUNCH and reasons(claude.inputs(record)) == [LAUNCH]
    launch(record, -1)
    assert claude.state(record).queue_error is None and not claude.inputs(record).skipped
    (trusted_files.folder(record.parents[5], 'quill') / trusted_files.LAUNCHES).unlink()
    assert claude.state(record).queue_error == LAUNCH and reasons(claude.inputs(record)) == [LAUNCH]


@pytest.mark.parametrize('fault', ['duplicate-task', 'wrong-call', 'extra-key', 'error-result', 'unlinked-ack',
                                   'transfer', 'bash-task', 'same-prompt', 'no-ack', 'undated-call',
                                   'explicit-success'])
def test_monitor_ownership_is_one_exact_acknowledged_call(tmp_path, fault):
    start = monitor_start()
    call, ack = start[1], start[2]
    payload = monitor_payload()
    if fault == 'duplicate-task':
        other = tool(2, 'synthetic-other-monitor', 'Monitor', command='synthetic', timeout_ms=1000)
        other.update(uuid='synthetic-other-start', parentUuid=ack['uuid'])
        again = result(2.5, 'synthetic-other-monitor', 'Monitor started.', persistent=False, timeoutMs=1000,
                       taskId=MONITOR_TASK)
        again.update(uuid='synthetic-other-ack', parentUuid=other['uuid'], sourceToolAssistantUUID=other['uuid'],
                     promptId=PROMPT)
        start[3:3] = [other, again]
        start[-1]['parentUuid'] = again['uuid']
    elif fault == 'wrong-call':
        payload = payload.replace(MONITOR_CALL, 'synthetic-unrelated-call')
    elif fault == 'extra-key':
        ack['toolUseResult']['outputFile'] = '/synthetic/monitor.output'
    elif fault == 'error-result':
        ack['message']['content'][0]['is_error'] = True
    elif fault == 'unlinked-ack':
        ack['sourceToolAssistantUUID'] = 'synthetic-unrelated-row'
    elif fault == 'transfer':
        ack['sessionId'] = 'synthetic-other-session'
    elif fault == 'bash-task':
        start[3:3] = [tool(2, 'synthetic-bash', 'Bash', command='sleep 1', run_in_background=True),
                      result(2.5, 'synthetic-bash', backgroundTaskId=MONITOR_TASK, interrupted=False,
                             isImage=False, noOutputExpected=False, stdout='', stderr='')]
    elif fault == 'no-ack':
        del start[2]
        start[-1]['parentUuid'] = call['uuid']
    elif fault == 'undated-call':
        call['timestamp'] = call['timestamp'].split('+')[0]
    elif fault == 'explicit-success':
        ack['message']['content'][0]['is_error'] = False
    rows = callback(payload)
    if fault == 'same-prompt':
        rows[2].update(promptId=PROMPT, turnPromptId=PROMPT)
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    if fault == 'explicit-success':
        assert state.queue_error is None and not receipts.skipped
        return
    assert state.queue_error == UNRESOLVED and state.pending_tools is None
    assert reasons(receipts) == [UNRESOLVED]


@pytest.mark.parametrize('fault', ['unrelated-previous', 'no-previous-end', 'zero-previous', 'wrong-end-parent',
                                   'undated-end', 'zero-end', 'no-end', 'reply-before-carrier', 'late-dequeue',
                                   'second-event', 'resume-in-callback', 'foreign-dequeue', 'carrier-mismatch'])
def test_the_callback_needs_its_queue_position_and_both_durations(tmp_path, fault):
    start = monitor_start()
    payload = monitor_payload()
    rows = callback(payload)
    enqueue, dequeue, carrier, reply, end = rows
    if fault == 'unrelated-previous':
        carrier['parentUuid'] = 'synthetic-unrelated-end'
    elif fault == 'no-previous-end':
        start[-1] = row('user', 3, uuid='synthetic-other-input', message=dict(role='user', content='synthetic'))
    elif fault == 'zero-previous':
        start[-1]['durationMs'] = 0
    elif fault == 'wrong-end-parent':
        end['parentUuid'] = 'synthetic-unrelated-reply'
    elif fault == 'undated-end':
        end['timestamp'] = end['timestamp'].split('+')[0]
    elif fault == 'zero-end':
        end['durationMs'] = 0
    elif fault == 'no-end':
        rows.remove(end)
    elif fault == 'reply-before-carrier':
        rows[:] = [enqueue, dequeue, reply, end, carrier]  # the delayed form: a reply and end before the carrier
    elif fault == 'late-dequeue':
        rows.insert(1, row('attachment', 7.005, uuid='synthetic-between', parentUuid='synthetic-previous-end',
                           attachment=dict(type='date')))
    elif fault == 'second-event':
        rows.insert(1, queue(7.005, 'enqueue', content=payload))
    elif fault == 'resume-in-callback':
        rows.insert(4, dict(type='derived-from', v=1, sessionId=SESSION,
                            sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'foreign-dequeue':
        dequeue['sessionId'] = 'synthetic-other-session'
    elif fault == 'carrier-mismatch':
        carrier['message']['content'] = payload + '\n'
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    if fault in CONSUMED:
        # Not the Monitor's measured callback, but its queue item was consumed at the exact head by its one carrier,
        # whose own turn ended: the per-enqueue hold is discharged. The event names no outcome.
        assert state.queue_error is None and not receipts.skipped
        # With no preceding end, an earlier turn is still open in the live reading, so the carrier's turn cannot open
        # beside it and the tools stay unknown.
        assert state.pending_tools is None if fault == 'no-previous-end' else state.pending_tools == ()
        return
    assert state.pending_tools is None and receipts.skipped
    expected = LAUNCH if fault == 'resume-in-callback' else UNRESOLVED
    assert state.queue_error == expected and reasons(receipts) == [expected]


CONSUMED = ('unrelated-previous', 'no-previous-end', 'zero-previous', 'late-dequeue')


def test_independent_queued_input_is_kept(tmp_path):
    start = monitor_start()
    payload = monitor_payload()
    rows = callback(payload)
    rows.insert(4, queue(8.5, 'enqueue', content='independent person input'))
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert state.queue_error is None and state.pending_tools == ()
    assert state.queued == ('independent person input',) and not receipts.skipped
    assert [item.text for item in receipts] == ['synthetic prompt', 'independent person input']


def test_queued_input_ahead_of_the_event_keeps_both_held(tmp_path):
    start = monitor_start()
    payload = monitor_payload()
    rows = callback(payload)
    rows.insert(0, queue(6.5, 'enqueue', content='independent person input'))
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert state.queue_error == UNRESOLVED and state.pending_tools is None
    assert 'independent person input' in state.queued and reasons(receipts) == [UNRESOLVED]


def downstream_bash():
    """In the Monitor's callback turn the model starts a background Bash, which later reports through its own."""
    acknowledgement = (f'{claude_record.BACKGROUND_HEADER}{BASH_TASK}. Output is being written to: {BASH_OUTPUT}. '
                       + claude_background.BASH_ACK_GUIDANCE)
    call = tool(7.5, BASH_CALL, 'Bash', command='sleep 30', description='Synthetic downstream',
                run_in_background=True)
    call.update(uuid='synthetic-downstream-call-row', parentUuid='synthetic-callback')
    ack = result(7.6, BASH_CALL, acknowledgement, backgroundTaskId=BASH_TASK, interrupted=False, isImage=False,
                 noOutputExpected=False, stdout='', stderr='')
    ack['message']['content'][0]['is_error'] = False
    ack.update(uuid='synthetic-downstream-ack', parentUuid=call['uuid'], sourceToolAssistantUUID=call['uuid'],
               promptId=CALLBACK)
    text = ('<task-notification>\n'
            f'<task-id>{BASH_TASK}</task-id>\n<tool-use-id>{BASH_CALL}</tool-use-id>\n'
            f'<output-file>{BASH_OUTPUT}</output-file>\n<status>completed</status>\n'
            '<summary>Background command "Synthetic downstream" completed (exit code 0)</summary>\n'
            '</task-notification>')
    notice = row('user', 12.02, uuid='synthetic-downstream-carrier', parentUuid='synthetic-callback-end',
                 message=dict(role='user', content=text),
                 origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run-2'),
                 promptSource='system', rowSource='recorded', turnOrigin='task_notification',
                 queueSkipAttachments=True, promptId='synthetic-downstream-prompt',
                 turnPromptId='synthetic-downstream-prompt')
    reply = row('assistant', 13, uuid='synthetic-downstream-reply', parentUuid=notice['uuid'],
                message=dict(role='assistant', content=[dict(type='text', text='Synthetic done.')]))
    later = [queue(12, 'enqueue', content=text), queue(12.01, 'dequeue'), notice, reply,
             native_end(14, 'synthetic-downstream-end', reply['uuid'])]
    return call, ack, later


def test_a_bash_started_in_the_monitor_turn_keeps_its_own_proof(tmp_path):
    start = monitor_start()
    rows = callback(monitor_payload())
    call, ack, later = downstream_bash()
    rows[3]['parentUuid'] = ack['uuid']
    rows[3:3] = [call, ack]
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert state.queue_error is None and state.pending_tools == ('Bash',) and not receipts.skipped
    task = claude._Reader(record).background.tasks[BASH_CALL]
    assert task.bash_ack is not None and task.terminal is None
    write(record, later, 'a')
    state, _, receipts = agree(tmp_path, record, start + rows + later, (-1,))
    assert state.queue_error is None and state.pending_tools == () and not receipts.skipped
    assert claude._Reader(record).background.tasks[BASH_CALL].terminal == 'completed'


def owned_turn_rows():
    """A well-formed callback whose reply has model output and usage, with a downstream Bash of its own proof."""
    start = monitor_start()
    rows = callback(monitor_payload())
    call, ack, later = downstream_bash()
    rows[3]['parentUuid'] = ack['uuid']
    rows[3]['message'].update(model='synthetic-model', usage=dict(input_tokens=5, output_tokens=7))
    rows[3:3] = [call, ack]
    return start, rows, later


def monitor_turn(turns):
    found = [turn for turn in turns if turn.started == AT + timedelta(seconds=7.02)]
    assert len(found) == 1
    return found[0]


def proved_reading(tmp_path):
    start, rows, later = owned_turn_rows()
    record = seat_record(tmp_path / 'proved', start + rows + later)
    launch(record, -1)
    return claude.read(record)


@pytest.mark.parametrize('fault', ['missing', 'crossing'])
def test_an_unproved_launch_proves_no_monitor_turn_or_tool_ownership(tmp_path, fault):
    start, rows, later = owned_turn_rows()
    record = seat_record(tmp_path, start + rows[:5])
    launches = None if fault == 'missing' else (-1, 7.5)
    if launches is not None:
        launch(record, *launches)
    claude.read(record)
    assert claude._Reader(record).task_queue.turn is None  # the Monitor's turn lends no turn ownership
    write(record, rows[5:] + later, 'a')
    state, turns = claude.read(record)
    cold_state, cold_turns = claude.read(launched_copy(tmp_path / 'cold', start + rows + later, launches))
    assert replace(state, last_write=cold_state.last_write) == cold_state and turns == cold_turns
    assert claude.turns(record) == turns and claude.state(record) == state
    proved_state, proved_turns = proved_reading(tmp_path)
    unproved, proved = monitor_turn(turns), monitor_turn(proved_turns)
    assert proved.successful is True and proved in proved_state.completed_turns
    assert unproved.successful is None and unproved not in state.completed_turns
    assert unproved == replace(proved, successful=None)  # observed usage, reply and end are kept as read
    assert [turn for turn in turns if turn.index != unproved.index] == [
        turn for turn in proved_turns if turn.index != proved.index]  # unrelated native turns are unchanged
    assert [turn for turn in state.completed_turns] == [
        turn for turn in proved_state.completed_turns if turn.index != proved.index]
    assert state.queue_error == LAUNCH and state.pending_tools is None
    assert proved_state.queue_error is None and proved_state.pending_tools == ()
    assert reasons(claude.inputs(record)) == [LAUNCH]
    task = claude._Reader(record).background.tasks[BASH_CALL]
    assert task.bash_ack is not None and task.terminal == 'completed'  # by its own acknowledgement and notice


def launched_copy(base, rows, launches):
    record = seat_record(base, rows)
    if launches is not None:
        launch(record, *launches)
    return record


def test_a_launch_changed_after_a_warm_read_is_proved_again(tmp_path):
    start, rows, later = owned_turn_rows()
    record = seat_record(tmp_path, start + rows + later)
    launch(record, -1)
    state, turns = claude.read(record)
    assert state.queue_error is None and monitor_turn(turns).successful is True
    assert monitor_turn(turns) in state.completed_turns
    history = trusted_files.folder(record.parents[5], 'quill') / trusted_files.LAUNCHES
    saved = history.read_text()
    history.unlink()
    state, turns = claude.read(record)
    assert state.queue_error == LAUNCH and state.pending_tools is None
    assert monitor_turn(turns).successful is None and monitor_turn(turns) not in state.completed_turns
    assert claude.turns(record) == turns and reasons(claude.inputs(record)) == [LAUNCH]
    launch(record, -1, 30)  # a later launch whose history still holds the callback's own window
    state, turns = claude.read(record)
    assert state.queue_error is None and monitor_turn(turns).successful is True
    history.write_text(saved.replace(stamp(-1), stamp(2)))  # now the Monitor's call predates every launch
    state, turns = claude.read(record)
    assert state.queue_error == LAUNCH and monitor_turn(turns).successful is None


@pytest.mark.parametrize('claim', ['repeated-acknowledgement', 'competing-task'])
def test_a_later_claim_takes_a_completed_callback_back(tmp_path, claim):
    start, rows, later = owned_turn_rows()
    record = seat_record(tmp_path, start + rows + later)
    launch(record, -1)
    state, turns = claude.read(record)
    assert state.queue_error is None and monitor_turn(turns).successful is True
    if claim == 'repeated-acknowledgement':
        again = result(15, MONITOR_CALL, 'Monitor started.', persistent=False, timeoutMs=300000, taskId=MONITOR_TASK)
        again.update(uuid='synthetic-repeated-ack', parentUuid='synthetic-monitor-start',
                     sourceToolAssistantUUID='synthetic-monitor-start', promptId=PROMPT)
        appended = [again]
    else:
        typed = row('user', 14.5, uuid='synthetic-competing-typed', parentUuid='synthetic-downstream-end',
                    message=dict(role='user', content='another synthetic prompt'), origin=dict(kind='human'),
                    promptSource='typed', turnOrigin='human', promptId='synthetic-competing-prompt',
                    turnPromptId='synthetic-competing-prompt')
        other = tool(15, 'synthetic-competing-monitor', 'Monitor', command='synthetic', timeout_ms=1000)
        other.update(uuid='synthetic-competing-start', parentUuid=typed['uuid'])
        claim_row = result(15.5, 'synthetic-competing-monitor', 'Monitor started.', persistent=False, timeoutMs=1000,
                           taskId=MONITOR_TASK)
        claim_row.update(uuid='synthetic-competing-ack', parentUuid=other['uuid'],
                         sourceToolAssistantUUID=other['uuid'], promptId='synthetic-competing-prompt')
        appended = [typed, other, claim_row]
    write(record, appended, 'a')
    state, turns = claude.read(record)
    cold_state, cold_turns = claude.read(launched_copy(tmp_path / 'cold', start + rows + later + appended, (-1,)))
    assert replace(state, last_write=cold_state.last_write) == cold_state and turns == cold_turns
    assert state.queue_error == UNRESOLVED and state.pending_tools is None
    assert monitor_turn(turns).successful is None and monitor_turn(turns) not in state.completed_turns
    assert reasons(claude.inputs(record)) == [UNRESOLVED]
    assert 'monitor-callback-owner-unproved' in state.queue_holds[0]
    assert claude.inputs(record).diagnostics()['queue_holds'] == list(state.queue_holds)


def fallen_through():
    """The callback after a zero earlier duration: the Monitor's enqueue takes the ordinary queue path, and only its
    held carrier's own consumption, end and launch can prove it consumed."""
    start = monitor_start()
    start[-1]['durationMs'] = 0
    return start, callback(monitor_payload())


def test_a_consumed_monitor_enqueue_leaves_the_ordinary_queue_at_its_own_end(tmp_path):
    start, rows = fallen_through()
    payload = rows[0]['content']
    person = queue(8.5, 'enqueue', content='independent person input')
    record = seat_record(tmp_path, start + rows[:4])
    launch(record, -1)
    waiting = claude.state(record)
    assert waiting.queued == (payload,) and waiting.turn_open is True  # held until its own end
    write(record, [person, rows[4]], 'a')
    state, _, receipts = agree(tmp_path, record, start + rows[:4] + [person, rows[4]], (-1,))
    # Only this enqueue is retired: the person's later input stays queued, and no receipt is added for the event.
    assert state.queued == ('independent person input',) and state.queue_error is None
    assert [item.text for item in receipts] == ['synthetic prompt', 'independent person input']
    assert idle.check(state).dimension == 'queue-pending'
    record = seat_record(tmp_path / 'alone', start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path / 'alone', record, start + rows, (-1,))
    assert state.queued == () and state.queue_error is None and state.pending_tools == () and not receipts.skipped
    assert [item.text for item in receipts] == ['synthetic prompt']
    assert idle.check(state) is None  # the seat reads idle once its event is consumed


def test_a_consumed_callback_without_its_acknowledgement_keeps_the_owner_hold(tmp_path):
    """The adjacent callback with no Monitor acknowledgement: its enqueue is consumed, and its owner stays unproved."""
    start = monitor_start()
    start[-1]['parentUuid'] = start[1]['uuid']
    del start[2]
    rows = callback(monitor_payload())
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, turns, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert state.queued == () and monitor_turn(turns) in state.completed_turns
    assert state.queue_error == UNRESOLVED and state.pending_tools is None and reasons(receipts) == [UNRESOLVED]
    assert state.queue_holds == ('task queue: monitor-callback-owner-unproved',)
    assert receipts.diagnostics()['queue_holds'] == list(state.queue_holds)
    assert idle.check(state) is not None


def test_the_retired_entry_is_the_enqueue_itself_and_the_rest_keep_their_order(tmp_path):
    """An earlier pasted command that unwraps to the same text, and an independent input, both taken by textless
    dequeues with no carrier, stay listed in their own order when the real notice's carrier turn ends."""
    start, rows = fallen_through()
    payload = rows[0]['content']
    earlier = [queue(4, 'enqueue', content=f'<pasted_content id="synthetic-paste">\n{payload}\n</pasted_content>'),
               queue(4.01, 'dequeue'), queue(5, 'enqueue', content='independent person input'),
               queue(5.01, 'dequeue')]
    record = seat_record(tmp_path, start + earlier + rows)
    launch(record, -1)
    state, turns, _ = agree(tmp_path, record, start + earlier + rows, (-1,))
    assert monitor_turn(turns) in state.completed_turns
    assert state.queued == (payload, 'independent person input')
    assert idle.check(state).dimension == 'queue-pending'


@pytest.mark.parametrize('fault', ['wrong-end-parent', 'separate-turn'])
def test_another_turns_duration_retires_nothing(tmp_path, fault):
    start, rows = fallen_through()
    payload = rows[0]['content']
    if fault == 'wrong-end-parent':
        rows[-1]['parentUuid'] = 'synthetic-unrelated-reply'
    else:
        rows.pop()
        typed = row('user', 10, uuid='synthetic-separate-typed', parentUuid='synthetic-callback-reply',
                    message=dict(role='user', content='a separate synthetic prompt'), origin=dict(kind='human'),
                    promptSource='typed', turnOrigin='human', promptId='synthetic-separate-prompt',
                    turnPromptId='synthetic-separate-prompt')
        rows += [typed, native_end(11, 'synthetic-separate-end', typed['uuid'])]
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    state, _, receipts = agree(tmp_path, record, start + rows, (-1,))
    assert payload in state.queued and idle.check(state) is not None


def test_a_revoked_proof_brings_the_entry_back_on_a_warm_read(tmp_path):
    start, rows = fallen_through()
    payload = rows[0]['content']
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    assert claude.state(record).queued == ()
    launches = trusted_files.folder(record.parents[5], 'quill') / trusted_files.LAUNCHES
    saved = launches.read_text()
    launches.unlink()
    assert claude.state(record).queued == (payload,)  # its launch is no longer proved
    launches.write_text(saved)
    assert claude.state(record).queued == ()
    launch(record, -1, 7.5)  # a launch inside the consumption
    assert claude.state(record).queued == (payload,)
    launch(record, -1)
    assert claude.state(record).queued == ()
    duplicate = queue(20, 'enqueue', content=payload)
    write(record, [duplicate], 'a')
    state = claude.state(record)
    cold = claude.state(launched_copy(tmp_path / 'cold', start + rows + [duplicate], (-1,)))
    assert state.queued == cold.queued == (payload, payload)  # a later duplicate takes the proof back
