"""A described Bash command finishes during the next typed turn. All values are synthetic."""
from dataclasses import replace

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
    assert state.pending_tools is None and [tool.name for tool in state.active_tools] == ['Bash']
    assert idle.check(state).dimension == 'tools-unknown'
