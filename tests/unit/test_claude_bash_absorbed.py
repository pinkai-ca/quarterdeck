"""A described Bash command finishes during the next typed turn. All values are synthetic."""
from dataclasses import replace
import json

import pytest

from quarterdeck import idle
from quarterdeck.harness import claude, claude_record
from tests.contract import test_claude_2331_background as bash
from tests.contract.test_claude_held_background_notices import completion
from tests.contract.test_claude_monitor_callback import launch, seat_record, stamp


def metadata(leaf):
    fields = [('last-prompt', dict(lastPrompt='Synthetic', leafUuid=leaf)),
              ('custom-title', dict(customTitle='Synthetic')), ('agent-name', dict(agentName='Synthetic')),
              ('mode', dict(mode='normal')), ('permission-mode', dict(permissionMode='bypassPermissions')),
              ('session-owner', dict(accountUuid='synthetic', organizationUuid='synthetic')),
              ('atis-latch', dict(atis='synthetic'))]
    return [dict(type=kind, sessionId=bash.SESSION, **values) for kind, values in fields]


def absorbed(with_metadata):
    start, [enqueue], tail = completion('A', cross_turn=True)
    _, call, _, _, later = start
    thinking, foreground, removal, result, attachment, end = tail
    call.update(madeBy='model', session_id=bash.SESSION)
    call['message']['content'][0]['caller'] = {'type': 'direct'}
    request = dict(type='api-request', sessionId=bash.SESSION, timestamp=stamp(4.8), version=bash.VERSION,
                   id=thinking['requestRef'], querySource='repl_main_thread', params={}, keep=1, base='synthetic-base',
                   cacheControl=[], tail=['a' * 64], shapeHash='b' * 64, requestDigest='c' * 64)
    flow = bash.metadata('data-flow-records', records=[])
    for row in (thinking, foreground):
        row['requestId'] = 'synthetic-wire'
        row['message']['id'] = 'synthetic-response'
    foreground['message']['content'][0]['input']['description'] = 'Synthetic foreground'
    result['toolUseResult'].update(stdout='', stderr='', interrupted=False, isImage=False, noOutputExpected=False)
    attachment['slug'] = 'synthetic'
    if with_metadata:
        environment = bash.row('attachment', 4.5, parentUuid=later['uuid'], uuid='synthetic-context',
                               attachment=dict(type='environment', changes=[], snapshot={}))
        start.append(environment)
        thinking['parentUuid'] = environment['uuid']
        attachment['timestamp'] = attachment['attachment']['timestamp'] = stamp(4.999)
    reply = bash.row('assistant', 7.5, uuid='synthetic-final', parentUuid=attachment['uuid'], madeBy='model',
                     message=dict(role='assistant', stop_reason='end_turn',
                                  content=[dict(type='text', text='Synthetic reply')]))
    end['parentUuid'] = reply['uuid']
    middle = metadata(foreground['uuid']) if with_metadata else []
    return [*start, request, flow, enqueue, thinking, foreground, *middle, removal, result, attachment, reply, end]


def read(path):
    state, turns = claude.read(path)
    reader = claude_record.parse(path).readers[claude._Reader][0]
    return state, turns, reader, claude.inputs(path)


@pytest.mark.parametrize('with_metadata', [False, True])
def test_absorption_in_the_next_turn(tmp_path, with_metadata):
    rows = absorbed(with_metadata)
    index = next(i for i, row in enumerate(rows) if row.get('operation') == 'enqueue')
    text = rows[index]['content']
    path = seat_record(tmp_path / 'incremental', rows[:index])
    launch(path, -1)
    _, _, original, _ = read(path)
    for count in range(index + 1, len(rows) + 1):
        bash.write(path, rows[count - 1:count], 'a')
        state, turns, reader, receipts = read(path)
        cold = seat_record(tmp_path / str(count), rows[:count])
        launch(cold, -1)
        full, history, other, inputs = read(cold)
        assert reader is original
        assert state == replace(full, last_write=state.last_write) and turns == history, count
        assert receipts == inputs and receipts.skipped == inputs.skipped, count
        assert receipts.queue_holds == inputs.queue_holds, count
        task = reader.background.tasks[bash.SHELL_CALL]
        assert task.evidence_errors == other.background.tasks[bash.SHELL_CALL].evidence_errors
        if count == index + 1:
            assert task.phase == 'pending' and reader.task_queue.pending.text == text
        if count < len(rows):
            assert idle.check(state) is not None
            assert any(tool.started == task.started for tool in state.active_tools)
    queue = reader.task_queue
    slot = queue.ledger.unique(text)
    assert slot.recorded_attachment == rows[-3]['uuid'] and queue.ledger.proved(slot)
    assert set(queue.holds) == {('intervening-turn', slot)} and not queue.causes
    assert state.queue_error is None and state.queued == () and state.turn_open is False
    assert not receipts.queue_holds and not any(item.text == text for item in receipts)
    assert len(turns) == len(state.completed_turns) == 2
    assert task.invalid and task.phase == 'unknown' and task.terminal is None
    assert set(task.evidence_errors) == {'held-task-notification', 'unmeasured-or-conflicting-task-notification'}

    assert reader.absorbed_bash_calls(claude.monitor_launch_scope(path)) == {bash.SHELL_CALL}
    assert state.pending_tools == state.active_tools == ()
    assert idle.check(state) is None and idle.check(state, ignore_waiting=True) is None
    assert getattr(state, 'absorbed_watch', None) is None


def test_launch_controls_the_projection_even_without_a_record_edit(tmp_path):
    path = seat_record(tmp_path, absorbed(False))
    for starts, held, active in [((), True, True), ((-1,), False, False), ((-1, 3.5), False, True),
                                 ((-1, 6), True, True), ((-1,), False, False)]:
        if starts:
            launch(path, *starts)
        state, _, _, receipts = read(path)
        assert bool(state.active_tools) == active
        assert (state.pending_tools is None) == active
        assert (state.queue_error is not None) == held
        expected = ('task queue: consumption-launch-unproved',) if held else ()
        assert getattr(state, 'queue_holds', ()) == receipts.queue_holds == expected
        assert (idle.check(state) is not None) == active


def test_real_input_survives_the_terminal_proof(tmp_path):
    path = seat_record(tmp_path, absorbed(True))
    launch(path, -1)
    assert idle.check(claude.state(path)) is None
    bash.write(path, [bash.queue(9, 'enqueue', content='Another command')], 'a')
    state, _, _, receipts = read(path)
    assert state.active_tools == () and state.queued == ('Another command',)
    assert idle.check(state).dimension == 'queue-pending'
    assert [(item.text, item.kind) for item in receipts if item.kind == 'queued'] == [('Another command', 'queued')]


@pytest.mark.parametrize('fault', [
    'call', 'task', 'output', 'ack', 'ack-error', 'request', 'foreign', 'release', 'sidechain', 'prior-end',
    'background-parent', 'wrong-message', 'wrong-reply', 'wrong-ack-prompt',
    'typed', 'parent', 'foreground', 'command-id', 'delivery-id', 'same-id', 'remove-text', 'attachment-text',
    'attachment-time', 'result-error', 'result-call', 'other-end', 'interposed', 'reverse', 'metadata', 'incomplete',
])
def test_only_the_two_measured_sequences_end_the_tool(tmp_path, fault):
    rows = absorbed(True)
    enqueue = next(row for row in rows if row.get('operation') == 'enqueue')
    index = rows.index(enqueue)
    thinking, foreground = rows[index + 1:index + 3]
    removal, result, attachment, _, end = rows[-5:]
    value = attachment['attachment']
    if fault in ('call', 'task', 'output'):
        old = {'call': bash.SHELL_CALL, 'task': f'<task-id>{bash.SHELL}</task-id>',
               'output': '/synthetic/shell.output'}[fault]
        new = '<task-id>other</task-id>' if fault == 'task' else 'other'
        changed = enqueue['content'].replace(old, new)
        assert changed != enqueue['content']
        enqueue['content'] = removal['content'] = value['prompt'] = changed
    elif fault == 'background-parent':
        rows[1]['parentUuid'] = 'other'
    elif fault == 'wrong-message':
        foreground['message']['id'] = 'other'
    elif fault == 'wrong-reply':
        rows[-2]['message']['stop_reason'] = 'max_tokens'
    elif fault == 'wrong-ack-prompt':
        rows[2]['promptId'] = 'other'
    elif fault == 'ack':
        rows[2]['message']['content'][0]['content'] += ' extra'
    elif fault == 'ack-error':
        rows[2]['message']['content'][0]['is_error'] = True
    elif fault == 'request':
        foreground['requestRef'] = 'another'
    elif fault == 'foreign':
        thinking['sessionId'] = 'another'
    elif fault == 'release':
        attachment['version'] = '2.1.333'
    elif fault == 'sidechain':
        thinking['isSidechain'] = True
    elif fault == 'prior-end':
        rows[3]['durationMs'] = 0
    elif fault == 'typed':
        rows[4]['promptSource'] = 'system'
    elif fault == 'parent':
        attachment['parentUuid'] = thinking['uuid']
    elif fault == 'foreground':
        foreground['message']['content'][0]['name'] = 'Read'
    elif fault == 'command-id':
        value['source_uuid'] = 'other'
    elif fault == 'delivery-id':
        value['delivery_id'] = 'other'
    elif fault == 'same-id':
        value['delivery_id'] = removal['deliveryId'] = removal['commandUuid']
    elif fault == 'remove-text':
        removal['content'] += ' '
    elif fault == 'attachment-text':
        value['prompt'] += ' '
    elif fault == 'attachment-time':
        attachment['timestamp'] = value['timestamp'] = stamp(4.998)
    elif fault == 'result-error':
        result['message']['content'][0]['is_error'] = True
    elif fault == 'result-call':
        result['message']['content'][0]['tool_use_id'] = 'other'
    elif fault == 'other-end':
        end['parentUuid'] = result['uuid']
    elif fault == 'interposed':
        rows.insert(-4, bash.metadata('data-flow-records', records=[]))
    elif fault == 'reverse':
        rows[-5:-3] = [result, removal]
    elif fault == 'metadata':
        del rows[-6]
    elif fault == 'incomplete':
        rows.pop()
    else:
        raise AssertionError(fault)
    path = seat_record(tmp_path, rows)
    launch(path, -1)
    state, _, reader, _ = read(path)
    assert not reader.absorbed_bash_calls(claude.monitor_launch_scope(path))
    assert idle.check(state) is not None


@pytest.mark.parametrize('duplicate', ['call', 'ack', 'enqueue', 'remove', 'attachment', 'reused-id', 'output', 'stop'])
def test_later_ambiguity_withdraws_credit(tmp_path, duplicate):
    rows = absorbed(False)
    path = seat_record(tmp_path, rows)
    launch(path, -1)
    assert idle.check(claude.state(path)) is None
    if duplicate == 'stop':
        tail = [bash.tool(9, 'stop', 'TaskStop', task_id=bash.SHELL)]
    elif duplicate == 'reused-id':
        attachment = dict(rows[-3]['attachment'], prompt='Another command')
        tail = [dict(rows[-3], uuid='other-attachment', attachment=attachment)]
    elif duplicate == 'output':
        # A second acknowledged task claiming the same output makes ownership ambiguous.
        tail = json.loads(json.dumps(rows[:3]).replace('synthetic-', 'other-'))
        for row in tail:
            row.update(sessionId=bash.SESSION, session_id=bash.SESSION)
    else:
        index = dict(call=1, ack=2, enqueue=7, remove=-5, attachment=-3)[duplicate]
        tail = [rows[index]]
    bash.write(path, tail, 'a')
    warm, _, reader, _ = read(path)
    cold = seat_record(tmp_path / 'cold', rows + tail)
    launch(cold, -1)
    assert warm == replace(claude.state(cold), last_write=warm.last_write)
    assert not reader.absorbed_bash_calls(claude.monitor_launch_scope(path))
    assert warm.active_tools and idle.check(warm) is not None
    if duplicate == 'output':
        assert reader.background.tasks['other-shell-call'].bash_ack.output == '/synthetic/shell.output'


def test_unmeasured_bound_release_keeps_its_reading(tmp_path):
    from .test_claude_paired_watch import VERSION, binding, journal
    rows = absorbed(False)
    for row in rows:
        if 'version' in row:
            row['version'] = VERSION
    path = seat_record(tmp_path, rows)
    journal(path, VERSION)
    state, _ = claude.read_bound(path, binding(VERSION))
    assert state.pending_tools is None and idle.check(state) is not None


def test_an_independent_notice_still_holds_both_walks(tmp_path):
    rows = absorbed(False)
    notice = bash.notice_text('bash', task='other-task', call='other-call', output='/synthetic/another.output')
    path = seat_record(tmp_path, rows + [bash.queue(9, 'enqueue', content=notice)])
    launch(path, -1)
    state, _, _, receipts = read(path)
    assert state.active_tools == () and state.pending_tools is None
    assert state.queue_error
    assert state.queue_holds == receipts.queue_holds == ('task queue: enqueue-disposition-pending',)
    assert idle.check(state).dimension == 'queue-unknown'


def test_incomplete_duration_never_proves_rest(tmp_path):
    path = seat_record(tmp_path, absorbed(False))
    launch(path, -1)
    path.write_text(path.read_text().removesuffix('\n'))
    state = claude.state(path)
    assert state.active_tools and idle.check(state) is not None
    with path.open('a') as stream:
        stream.write('\n')
    assert idle.check(claude.state(path)) is None
