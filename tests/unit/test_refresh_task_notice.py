"""Synthetic native turns and their post-turn suffixes at the requested-refresh gate."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, person_quiet, post, recovery, write_bound
from quarterdeck.door import Door
from quarterdeck.harness import claude, claude_background
from quarterdeck.harness.fake import FakeHarness
from tests.contract import test_claude_2331_background as background_rows
from tests.contract import test_claude_own_watch as watch_rows
from tests.unit.test_claude_task_notice_consumption import AT, HELD, NOTICE, SESSION, VERSION, prompt, root, stamp, write_rows


def refresh_close(state):
    return claude.ClaudeHarness.closed_for_refresh(state, VERSION)


def at(second):
    return AT + timedelta(seconds=second)


def answer(second, name, parent):
    return root('assistant', second, f'{name}-answer', parent, message=dict(
        role='assistant', model='synthetic-model', stop_reason='end_turn',
        content=[dict(type='text', text='Synthetic answer.')]))


def duration(second, name, parent):
    return root('system', second, f'{name}-end', parent, subtype='turn_duration', durationMs=6000)


def closed_typed_turn():
    return [prompt(0, 'typed', None, 'typed-prompt'), answer(1, 'typed', 'typed'),
            duration(6, 'typed', 'typed-answer')]


def old_task_holds():
    """Keep the unknown old attributions, with their native queue positions already removed."""
    queue = dict(type='queue-operation', sessionId=SESSION)
    earlier = NOTICE.replace('synthetic-task', 'earlier-task').replace('synthetic-background-call', 'earlier-call')
    watch = NOTICE.replace('synthetic-task', 'older-watch-task').replace('synthetic-background-call', 'older-watch-call')
    return [dict(queue, operation='enqueue', timestamp=stamp(0.1), content=earlier),
            answer(0.2, 'intervening', 'typed'),
            dict(queue, operation='enqueue', timestamp=stamp(0.4), content=watch),
            root('assistant', 0.3, 'older-thinking', 'intervening-answer', madeBy='model',
                 requestId='older-request', requestRef='older-reference', message=dict(
                     role='assistant', stop_reason='tool_use', content=[dict(type='thinking', thinking='')])),
            # The next row is not the measured same-request text block.
            answer(0.35, 'older-unbound', 'older-thinking'),
            dict(queue, operation='remove', timestamp=stamp(0.5), content=earlier),
            dict(queue, operation='remove', timestamp=stamp(0.6), content=watch)]


def carrier_turn(second, name, previous, *, tool=None):
    """An exact textless dequeue and a recorded carrier, with the queue's lineage missing an attachment link."""
    text = NOTICE.replace('synthetic-task', f'{name}-task').replace('synthetic-background-call', f'{name}-call')
    queue = dict(type='queue-operation', sessionId=SESSION)
    carrier = root('user', second, name, previous, promptId=name, turnPromptId=name, promptSource='system',
                   turnOrigin='task_notification', rowSource='recorded', queueSkipAttachments=True,
                   origin=dict(kind='task-notification', producer='session-task'),
                   message=dict(role='user', content=text))
    rows = [dict(queue, operation='enqueue', timestamp=stamp(second - 0.2), content=text),
            dict(queue, operation='dequeue', timestamp=stamp(second - 0.1)), carrier]
    if tool is not None:
        command = 'qd inbox --wait' if tool == 'watch' else 'synthetic shell'
        invocation = root('assistant', second + 1, f'{name}-invocation', name, message=dict(
            role='assistant', stop_reason='tool_use', content=[dict(type='tool_use', id=f'{name}-background',
            name='Bash', input=dict(command=command, run_in_background=True))]))
        rows.append(invocation)
        if tool != 'unanswered':
            rows.append(root('user', second + 2, f'{name}-result', invocation['uuid'], promptId=name,
                             sourceToolAssistantUUID=invocation['uuid'], message=dict(role='user', content=[dict(
                                 type='tool_result', tool_use_id=f'{name}-background', content='Synthetic result.')]),
                             toolUseResult=dict(backgroundTaskId=f'{name}-background-task', stdout='', stderr='',
                                                interrupted=False, isImage=False, noOutputExpected=False)))
    rows += [root('attachment', second + 3, f'{name}-context', None, attachment=dict(type='date')),
             answer(second + 5, name, f'{name}-context'), duration(second + 6, name, f'{name}-answer')]
    return rows


def assert_check(tmp_path, monkeypatch, rows, reason=None, *, asked=49, working=False, hold=None,
                 harness=None, version=VERSION, human=False, delivery=None):
    """Call the actual read-only refresh gate with a generated record, post and screen."""
    record = tmp_path / f'{SESSION}.jsonl'
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    name = 'seat-orchid'
    monkeypatch.setattr(post, 'now', lambda: at(asked))
    order = store.new('order', 'operator', name, 'Synthetic request.', subject=handoff_refresh.SUBJECT)
    monkeypatch.setattr(post, 'now', lambda: at(54))
    handoff = store.new('order', name, name, 'Synthetic handoff.', re=order.id)
    monkeypatch.setattr(post, 'now', lambda: at(55))
    statement = ('\n'.join(f'{kind}: none open' for kind in handoff_refresh.OFFICE) if human else
                 'Protected work: none open\nHanded on: none')
    store.new('report', name, post.SHIP, f'Handoff: {handoff.id}\n{statement}', re=order.id)
    launch = SimpleNamespace(at=stamp(-1), pane='%synthetic', pid=123456789, version=version)
    seat = SimpleNamespace(name=name, spec=SimpleNamespace(refresh=True), session=SimpleNamespace(human=human),
                           ship=SimpleNamespace(runtime=runtime, seats={}), is_up=True, launched=lambda: launch,
                           newest_handoff=lambda *_: handoff, record=lambda: record, tmux=None,
                           harness=harness or claude.ClaudeHarness())
    service = SimpleNamespace(runtime=runtime, attempts=post.Attempts(runtime))
    if delivery is not None:
        monkeypatch.setattr(post, 'now', lambda: at(51))
        message = store.new('answer', 'operator', name, 'Synthetic incoming delivery.')
        if delivery == 'watch':
            monkeypatch.setattr(post, 'now', lambda: at(54.5))
            attempt = service.attempts.open(message, name, None, None, None)
            service.attempts.close(attempt, 'watch')
        else:
            attempt = service.attempts.open(message, name, launch.pane, launch.pid, launch.at)
            service.attempts.close(attempt, 'queued' if delivery == 'queued' else 'delivered')
        text = post.typed([message]).strip()
        if delivery in ('direct', 'direct-early'):
            # An ordinary direct acceptance opens a new root turn.
            rows.insert(-2, prompt(54.5 if delivery == 'direct' else 52, 'received', 'current', 'transport-prompt'))
            rows[-3]['message']['content'] = text
            rows[-2]['parentUuid'] = 'received'
        elif delivery != 'watch':
            queue = dict(type='queue-operation', sessionId=SESSION, content=text)
            rows.insert(-2, dict(queue, operation='enqueue', timestamp=stamp(52)))
            if delivery in ('late', 'early'):
                rows.insert(-2, dict(queue, operation='remove', timestamp=stamp(54.5 if delivery == 'late' else 53)))
    write_rows(record, rows)
    monkeypatch.setattr(Door, 'screen', lambda _: SimpleNamespace(working=working))
    if hold == 'recovery':
        monkeypatch.setattr(recovery, 'held', lambda who: 'synthetic recovery' if who is seat else None)
    elif hold == 'write-bound':
        path = write_bound.path(runtime, name)
        path.parent.mkdir(parents=True)
        path.touch()
    got, why = handoff_refresh.check(service, seat, order.id, store)
    if reason is None:
        assert (got, why) == (handoff, None)
    else:
        assert got is None and reason in why, why
    assert handoff_refresh.records(runtime) == []
    return claude.read(record)


@pytest.mark.parametrize('old', [False, True], ids=['hold-inside', 'older-hold'])
def test_refresh_accepts_a_native_close_with_an_unresolved_carrier(tmp_path, monkeypatch, old):
    rows = closed_typed_turn()
    if old:
        # The resume stop has no native queue slot. Its task belongs to a prior process.
        stop = background_rows.stopped_notice(8)[-1]
        rows += [dict(stop, sessionId=SESSION, parentUuid='typed-end', uuid='synthetic-stopped')]
        for index in range(4):
            rows += carrier_turn(10 + index * 10, f'old-{index}', rows[-1]['uuid'])
    rows += carrier_turn(50, 'handoff', rows[-1]['uuid'])
    state, turns = assert_check(tmp_path, monkeypatch, rows)
    assert state.queue_error == HELD and state.pending_tools is None
    assert state.completed_turns == (turns[0],)
    assert refresh_close(state).turn == turns[-1]
    assert refresh_close(state).input_at == at(50) and refresh_close(state).tail_clear
    if old:
        assert any(hold.startswith('stopped notice:') for hold in state.queue_holds)


def test_handoff_turn_followed_by_three_carriers_is_stale(tmp_path, monkeypatch):
    rows = closed_typed_turn()
    rows[1:1] = old_task_holds()
    rows.append(dict(background_rows.stopped_notice(8)[-1], sessionId=SESSION,
                     parentUuid='typed-end', uuid='synthetic-stopped'))
    for index in range(4):
        tool = 'ordinary' if index == 0 else 'watch'
        rows += carrier_turn(10 + index * 10, f'old-{index}', rows[-1]['uuid'], tool=tool)
    rows += carrier_turn(50, 'handoff', rows[-1]['uuid'])
    for index in range(3):
        rows += carrier_turn(60 + index * 10, f'later-{index}', rows[-1]['uuid'], tool='watch' if index == 2 else None)
    state, turns = assert_check(tmp_path, monkeypatch, rows, 'handoff is stale:')
    assert len(turns) == 9 and state.completed_turns == (turns[0],)
    assert state.pending_tools is None and len(state.active_tools) == 5
    assert refresh_close(state).turn == turns[-1] and refresh_close(state).tail_clear
    assert state.queue_holds == ('stopped notice: carrier-unsettled (1)',
                                 'task queue: early-watch-binding-unproved, intervening-turn, recorded-carrier-unmatched')


@pytest.mark.parametrize('kind', ['interim', 'finished'])
@pytest.mark.parametrize('later', [False, True], ids=['closed', 'later-row'])
def test_a_subagent_notice_can_open_the_handoff_turn(tmp_path, monkeypatch, kind, later):
    call, result = background_rows.agent_rows()
    call.update(uuid='agent-call', parentUuid='typed')
    result.update(uuid='agent-result', parentUuid='agent-call')
    notices = background_rows.agent_notice(50, kind)
    notices[-1].update(uuid='agent-notice', parentUuid='typed-end')
    rows = [prompt(0, 'typed', None, 'typed-prompt'), call, result,
            answer(5, 'typed', 'agent-result'), duration(6, 'typed', 'typed-answer'),
            *notices, answer(55, 'handoff', 'agent-notice'), duration(56, 'handoff', 'handoff-answer')]
    child = tmp_path / SESSION / 'subagents' / f'agent-{background_rows.CHILD}.jsonl'
    background_rows.write(child, background_rows.child_rows())
    reason = None
    if later:
        rows.append(root('system', 57, 'later', 'handoff-end', subtype='synthetic'))
        reason = 'later record row is not proved'

    state, turns = assert_check(tmp_path, monkeypatch, rows, reason)
    proof = refresh_close(state)
    assert proof.turn == turns[-1] and proof.input_at == at(50.02)
    assert proof.tail_clear is (not later)
    assert state.completed_turns == tuple(turns) and state.queue_error is None
    assert state.queued == state.consumed == ()
    assert state.pending_tools == (('Agent',) if kind == 'interim' else ())


def background_call(second, name, parent, prompt_id, *, watch=True):
    command = 'qd inbox --wait' if watch else 'synthetic shell'
    description = watch_rows.DESC if watch else 'Synthetic ordinary Bash'
    call_id, task = f'{name}-call', f'{name}-task'
    result = (f'Command running in background with ID: {task}. Output is being written to: /synthetic/{task}.output. '
              + claude_background.BASH_ACK_GUIDANCE)
    call = root('assistant', second, call_id, parent, message=dict(role='assistant', stop_reason='tool_use',
        content=[dict(type='tool_use', id=call_id, name='Bash',
                      input=dict(command=command, description=description, run_in_background=True))]))
    ack = root('user', second, f'{name}-ack', call_id, promptId=prompt_id, sourceToolAssistantUUID=call_id,
               message=dict(role='user', content=[dict(type='tool_result', tool_use_id=call_id,
                                                      content=result, is_error=False)]),
               toolUseResult=dict(backgroundTaskId=task, stdout='', stderr='', interrupted=False,
                                  isImage=False, noOutputExpected=False))
    return [call, ack]


def watch_shape(rows, offset):
    for original in rows:
        row = dict(original, sessionId=SESSION)
        if 'session_id' in row:
            row['session_id'] = SESSION
        if 'timestamp' in row:
            row['timestamp'] = (at(offset) + (datetime.fromisoformat(row['timestamp']) - watch_rows.AT)).isoformat()
        yield row


def watch_handoff(resume_rows=4):
    """An old remote watch exit, a distinct callback and the 18 rows of that callback turn.

    The measured resume records the killed watch's notice and then its own dequeue; resume_rows=3 cuts that pair,
    leaving the notice queued beside the later callback, a record the program does not write."""
    rows = list(watch_shape(watch_rows.started_watch(), 0))
    prompt_id = rows[0]['promptId']
    rows[-2]['uuid'] = 'old-watch-ack'
    calls = []
    parent = rows[-2]['uuid']
    for second, name, watch in [(2.1, 'older-watch-two', True), (2.2, 'older-watch-three', True),
                                (2.3, 'ordinary-bash', False)]:
        calls.extend(background_call(second, name, parent, prompt_id, watch=watch))
        parent = calls[-1]['uuid']
    rows[-1:-1] = calls
    rows += list(watch_shape([watch_rows.bridge_pointer(), *watch_rows.remote_resume(VERSION)[:resume_rows]], 0))
    rows.append(root('system', 4.5, 'ordinary-info', watch_rows.END, subtype='info'))

    # A distinct watch finishes and provides the callback. Old tasks stay active.
    armed = list(watch_shape(watch_rows.started_watch(), 40))
    callback = list(watch_shape(watch_rows.standalone_watch_callback(), 45.9))
    armed[2]['uuid'] = 'new-watch-ack'
    for row in [*armed, *callback]:
        for key, value in tuple(row.items()):
            if isinstance(value, str) and value in (watch_rows.END, 'watch-call', 'prompt-first'):
                row[key] = 'new-' + value
        if isinstance(row.get('content'), str):
            row['content'] = row['content'].replace(watch_rows.CALL, 'new-watch-call').replace(watch_rows.TASK, 'newtask')
        if 'message' in row:
            blocks = row['message']['content']
            if isinstance(blocks, str):
                row['message']['content'] = blocks.replace(watch_rows.CALL, 'new-watch-call').replace(
                    watch_rows.TASK, 'newtask')
            else:
                for block in blocks:
                    for key in ('id', 'tool_use_id', 'content'):
                        if isinstance(block.get(key), str):
                            block[key] = block[key].replace(watch_rows.CALL, 'new-watch-call').replace(
                                watch_rows.TASK, 'newtask')
        if 'toolUseResult' in row:
            row['toolUseResult']['backgroundTaskId'] = 'newtask'

    callback_open = callback[2]
    rows.extend(armed + callback[:3])
    parent, prompt_id = callback_open['uuid'], callback_open['promptId']

    def request(second):
        return dict(type='api-request', timestamp=stamp(second), sessionId=SESSION)

    def thinking(second, name, parent):
        return root('assistant', second, name, parent, message=dict(role='assistant', stop_reason='tool_use',
                    content=[dict(type='thinking', thinking='')]))

    def command(second, finish, name, parent):
        return [
            root('assistant', second, name, parent, message=dict(id=f'{name}-message', role='assistant',
                 stop_reason='tool_use', content=[dict(type='tool_use', id=f'{name}-call', name='Bash',
                 input=dict(command='synthetic command'))])),
            root('user', finish, f'{name}-result', name, promptId=prompt_id, sourceToolAssistantUUID=name,
                 message=dict(role='user', content=[dict(type='tool_result', tool_use_id=f'{name}-call',
                                                        content='Synthetic result.', is_error=False)])),
        ]

    foreground = command(53, 53, 'foreground-one', parent)
    foreground[1].pop('promptId')  # the tool result does not complete the watch lineage
    rows += [request(50), request(53), *foreground,
             thinking(58, 'thinking-one', 'foreground-one-result'),
             *command(59, 72, 'foreground-two', 'thinking-one'), request(72),
             root('attachment', 78, 'context', 'foreground-two-result', attachment=dict(type='session_context')),
             thinking(78, 'thinking-two', 'context'), *command(81, 81, 'foreground-three', 'thinking-two'),
             *background_call(82, 'rearm', 'foreground-three-result', prompt_id), request(82),
             answer(84, 'handoff', 'rearm-ack')]
    end = duration(84, 'handoff', 'handoff-answer')
    end.pop('session_id')
    rows.append(dict(end, isMeta=False, cwd='/synthetic', entrypoint='cli', gitBranch='HEAD',
                     dataFlowOn=True, messageCount=18, slug='synthetic', userType='external'))
    return rows


def test_a_watch_opened_turn_proves_its_own_close_despite_old_tools_and_queue(tmp_path, monkeypatch):
    rows = watch_handoff() + MEASURED_SUFFIX[:8]
    state, turns = assert_check(tmp_path, monkeypatch, rows, human=True)
    close = refresh_close(state)
    assert state.turn_open is False and close.turn == turns[-1]
    assert close.input_at == at(50) and close.tail_clear
    assert state.queue_error == HELD and state.pending_tools is None and len(state.active_tools) == 4
    assert any(hold.startswith('Bash relaunch:') for hold in state.queue_holds)
    assert state.completed_turns[-1].index < turns[-1].index
    rows.append(root('system', 3500, 'later-compaction', None, subtype='compact_boundary'))
    assert_check(tmp_path, monkeypatch, rows, 'later record row is not proved', human=True)


def test_a_callback_dequeued_beside_another_queued_notice_never_proves_the_close(tmp_path, monkeypatch):
    # A textless dequeue names no item: with the killed notice still queued it may have taken either.
    rows = watch_handoff(resume_rows=3) + MEASURED_SUFFIX[:8]
    state, _ = assert_check(tmp_path, monkeypatch, rows, 'its last turn is not proved complete', human=True)
    assert state.queue_error == HELD and any('dequeued-bash-owner-unproved' in hold for hold in state.queue_holds)


@pytest.mark.parametrize('source', ['typed', 'queued'])
def test_typed_and_delivered_turns_use_their_own_dated_input(tmp_path, monkeypatch, source):
    opener = prompt(50, 'current', None, 'current-prompt')
    opener.update(promptSource=source, turnPromptId='current-prompt', turnOrigin='human', origin=dict(kind='human'))
    if source == 'queued':
        opener['message']['content'] = 'qd > Synthetic delivered request'
    state, turns = assert_check(tmp_path, monkeypatch,
        [opener, answer(55, 'handoff', 'current'), duration(56, 'handoff', 'handoff-answer')])
    assert state.completed_turns == (turns[-1],)
    assert refresh_close(state).input_at == at(50)


def test_an_older_writer_keeps_its_ordinary_completion(tmp_path, monkeypatch):
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]
    rows[-1]['parentUuid'] = None  # accepted as ordinary completion, insufficient for the current native proof
    state, turns = assert_check(tmp_path, monkeypatch, rows, version='2.1.317')
    assert state.completed_turns == (turns[-1],) and refresh_close(state) is None


@pytest.mark.parametrize('hold', ['later-input', 'later-turn', 'nonterminal', 'missing-end', 'unparented',
                                  'untimed-end', 'untimed-input', 'row-after', 'duplicate-end',
                                  'working-screen', 'request-in-turn', 'recovery', 'write-bound'])
def test_the_refresh_close_keeps_other_holds(tmp_path, monkeypatch, hold):
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]
    if hold == 'later-input':
        rows.append(prompt(57, 'later', rows[-1]['uuid'], 'later-prompt'))
    elif hold == 'later-turn':
        rows.extend([prompt(57, 'later', rows[-1]['uuid'], 'later-prompt'), answer(58, 'later', 'later'),
                     duration(59, 'later', 'later-answer')])
    elif hold == 'nonterminal':
        newer = answer(55.5, 'newer', 'handoff-answer')
        newer['message']['stop_reason'] = 'max_tokens'
        rows.insert(-1, newer)
    elif hold == 'missing-end':
        rows.pop()
    elif hold == 'unparented':
        del rows[-1]['parentUuid']
    elif hold == 'untimed-end':
        del rows[-1]['timestamp']
    elif hold == 'untimed-input':
        del rows[0]['timestamp']
    elif hold == 'row-after':
        rows.append(root('system', 57, 'synthetic-later-row', rows[-1]['uuid'], subtype='synthetic'))
    elif hold == 'duplicate-end':
        rows.append(dict(rows[-1]))
    reason = {'later-input': 'turn is open', 'later-turn': 'handoff is stale:', 'nonterminal': 'not proved complete',
              'missing-end': 'turn is open', 'unparented': 'not proved complete', 'untimed-end': 'not proved complete',
              'untimed-input': 'not proved complete', 'row-after': 'later record row is not proved',
              'duplicate-end': 'later record row is not proved', 'working-screen': 'shows a turn',
              'request-in-turn': 'handoff is stale:', 'recovery': 'held: synthetic recovery',
              'write-bound': 'held: its write bound'}[hold]
    state, _ = assert_check(tmp_path, monkeypatch, rows, reason, asked=51 if hold == 'request-in-turn' else 49,
                            working=hold == 'working-screen', hold=hold)
    if hold in ('nonterminal', 'unparented'):
        assert state.completed_turns and refresh_close(state) is None


def test_an_append_removes_the_last_row_proof_even_with_a_warm_reader(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    rows = closed_typed_turn() + carrier_turn(50, 'handoff', 'typed-end')
    write_rows(record, rows)
    assert refresh_close(claude.state(record)).tail_clear
    write_rows(record, [dict(rows[-1])], mode='a')
    state = claude.state(record)
    assert not refresh_close(state).tail_clear


def metadata(kind, **fields):
    return dict(type=kind, sessionId=SESSION, **fields)


MEASURED_SUFFIX = [
    metadata('last-prompt', leafUuid='handoff-end', lastPrompt='Synthetic earlier text.'),
    metadata('custom-title', customTitle='Synthetic title'),
    metadata('agent-name', agentName='Synthetic name'),
    metadata('mode', mode='normal'),
    metadata('permission-mode', permissionMode='bypassPermissions'),
    metadata('session-owner', accountUuid='synthetic-account', organizationUuid='synthetic-organization'),
    metadata('atis-latch', atis='synthetic latch'),
    metadata('bridge-session', bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
             ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization'),
    metadata('bridge-session', bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
             ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization',
             noHistoryBackfill=True),
    metadata('data-flow-records', v=1, records=[dict(listed=[], response_id='msg_staging_synthetic')]),
    metadata('data-flow-records', v=1,
             records=[dict(listed=[], mark_sent_by='synthetic', response_id='msg_staging_synthetic')]),
]


@pytest.mark.parametrize('row', MEASURED_SUFFIX, ids=[row['type'] for row in MEASURED_SUFFIX])
def test_only_the_measured_metadata_shape_can_follow_the_duration(tmp_path, monkeypatch, row):
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer'), row]
    state, _ = assert_check(tmp_path, monkeypatch, rows)
    assert refresh_close(state).tail_clear
    for extra in (dict(timestamp=stamp(56)), dict(unexpected=True), dict(uuid='unexpected')):
        assert_check(tmp_path, monkeypatch, [*rows[:-1], dict(row, **extra)], 'later record row is not proved')


@pytest.mark.parametrize('change', [
    dict(leafUuid='earlier-end'), dict(sessionId='another-session'), dict(uuid='unexpected'),
    dict(parentUuid='handoff-end'), dict(lastPrompt=17), dict(lastPrompt=None),
])
def test_the_prompt_checkpoint_requires_its_own_leaf_and_exact_shape(tmp_path, monkeypatch, change):
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]
    row = dict(MEASURED_SUFFIX[0], **change)
    if change == dict(lastPrompt=None):
        del row['lastPrompt']
    assert_check(tmp_path, monkeypatch, rows + [row], 'later record row is not proved')


@pytest.mark.parametrize('row', [
    root('system', 58, 'compacted', None, subtype='compact_boundary'),
    metadata('data-flow-records', v=1, records=[
        dict(tool_name='RemoteControlInput', event_id='event_00000000-0000-4000-8000-000000000031')]),
    metadata('data-flow-records', v=1, records=[dict(tool_name='Bash', tool_use_id='toolu_Synthetic')]),
    metadata('history-suppression', cause='unmeasured', ts=stamp(58)),  # the measured causes follow (below)
    metadata('cost-state', startTime=1),
    metadata('derived-from', v=1, sessions=[dict(id=SESSION, type='claude_code_session', via='resume')]),
    metadata('queue-operation', timestamp=stamp(58), operation='enqueue', content='Synthetic input'),
    dict(type='file-history-snapshot', snapshot=dict(timestamp=stamp(58))),
], ids=['compaction', 'remote-input', 'tool-call', 'history-time', 'accounting-time', 'resume',
        'enqueue', 'file-snapshot'])
def test_a_later_work_or_time_row_refuses_even_after_bookkeeping(tmp_path, monkeypatch, row):
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]
    assert_check(tmp_path, monkeypatch, rows + [*MEASURED_SUFFIX, row], 'later record row is not proved')


def test_a_warm_read_checks_the_suffix_across_appends(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]
    write_rows(record, rows)
    assert refresh_close(claude.state(record)).tail_clear
    write_rows(record, MEASURED_SUFFIX[:4], mode='a')
    assert refresh_close(claude.state(record)).tail_clear
    write_rows(record, MEASURED_SUFFIX[4:], mode='a')
    assert refresh_close(claude.state(record)).tail_clear
    with record.open('a') as stream:
        stream.write('{truncated')
    assert not refresh_close(claude.state(record)).tail_clear
    with record.open('a') as stream:
        stream.write('\n')
    write_rows(record, MEASURED_SUFFIX[1:2], mode='a')
    assert not refresh_close(claude.state(record)).tail_clear


def test_fake_does_not_adopt_the_proof_carried_by_its_delegated_read(tmp_path, monkeypatch):
    rows = [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]
    state, _ = assert_check(tmp_path, monkeypatch, rows, 'no after-turn check is known for fake', asked=51, harness=FakeHarness())
    assert refresh_close(state).tail_clear



def typed_close():
    return [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]


@pytest.mark.parametrize(('delivery', 'reason'), [
    ('early', None), ('queued', None), ('late', 'the record shows a ship delivery after it'),
    ('direct-early', None), ('direct', 'its handoff is stale'),
    ('unknown', 'its ship delivery time cannot be proved'),
])
def test_a_ship_attempt_is_judged_by_consumption_not_opened_time(tmp_path, monkeypatch, delivery, reason):
    assert_check(tmp_path, monkeypatch, typed_close(), reason, delivery=delivery)


@pytest.mark.parametrize(('input_kind', 'reason'), [
    ('person', 'the record shows the person typed after it'),
    ('notice', None),
    ('unknown', 'its person-input evidence cannot be read'),
])
def test_absorbed_input_after_the_handoff_uses_the_person_classifier(tmp_path, monkeypatch, input_kind, reason):
    rows = typed_close()
    carrier = dict(type='queued_command', prompt='Synthetic later typed input', timestamp=stamp(54.5))
    added_at = 54.5
    if input_kind == 'notice':
        carrier.update(commandMode='task-notification', origin=dict(kind='task-notification'), prompt=NOTICE)
    elif input_kind == 'unknown':
        del carrier['timestamp']
        added_at = None
    absorbed = root('attachment', added_at or 54.5, 'absorbed', 'current', attachment=carrier)
    if added_at is None:
        del absorbed['timestamp']
    rows.insert(-2, absorbed)
    rows[-2]['parentUuid'] = 'absorbed'
    assert_check(tmp_path, monkeypatch, rows, reason, delivery='watch' if input_kind == 'notice' else None)


def test_an_unreadable_attempt_inventory_holds_the_proved_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(post.Attempts, 'inventory_complete', lambda _: False)
    assert_check(tmp_path, monkeypatch, typed_close(), 'its delivery attempts cannot all be read')



@pytest.mark.parametrize(('second', 'reason'), [(53, None), (54.5, 'the record shows the person typed after it')])
def test_a_phone_input_is_dated_by_its_own_queued_row_even_for_waking_text(tmp_path, monkeypatch, second, reason):
    rows = typed_close()
    rows[-2:-2] = [
        metadata('data-flow-records', v=1, records=[
            dict(tool_name='RemoteControlInput', event_id='event_00000000-0000-4000-8000-000000000031')]),
        metadata('queue-operation', operation='enqueue', timestamp=stamp(second),
                 content=person_quiet.waking_lines()[0]),
    ]
    state, _ = assert_check(tmp_path, monkeypatch, rows, reason)
    assert refresh_close(state).tail_clear


# -- a seat carrying the two marks a move leaves: a stopped notice and a Bash relaunch cut at its tools-used row ------

MOVE_MARKS = ('stopped notice: carrier-unsettled (1)', 'Bash relaunch: tools-used unproved')


def moved(handoff_turn):
    """An acknowledged ordinary background Bash call, its kill recorded and dequeued with no tools-used row after it,
    then the resume's stopped notice: the seat's own unfinished background work, its queue unknown. Then the turn
    that holds its handoff."""
    from tests.contract import test_claude_331_bash_resume as bash_rows
    rows = list(watch_shape(bash_rows.before_restart() + bash_rows.resume_rows()[:2], 0))
    rows.append(dict(background_rows.stopped_notice(20)[-1], sessionId=SESSION, uuid='synthetic-stopped'))
    return rows + (typed_close() if handoff_turn == 'typed' else carrier_turn(50, 'handoff', 'synthetic-stopped'))


def carries_the_marks(state):
    assert state.queue_error == HELD and state.pending_tools is None, 'its queue reads unknown'
    assert [hold for hold in state.queue_holds if hold.startswith(MOVE_MARKS)] == [
        MOVE_MARKS[0], next(hold for hold in state.queue_holds if hold.startswith(MOVE_MARKS[1]))]


@pytest.mark.parametrize('handoff_turn', ['typed', 'carrier'])
def test_a_seat_carrying_the_moves_marks_starts_fresh_on_a_valid_handoff(tmp_path, monkeypatch, handoff_turn):
    state, turns = assert_check(tmp_path, monkeypatch, moved(handoff_turn))
    carries_the_marks(state)
    assert refresh_close(state).turn == turns[-1] and refresh_close(state).input_at == at(50)


def test_the_same_seat_is_refused_when_the_person_typed_after_its_handoff(tmp_path, monkeypatch):
    rows = moved('typed')
    absorbed = root('attachment', 54.5, 'absorbed', 'current', attachment=dict(
        type='queued_command', prompt='Synthetic later typed input', timestamp=stamp(54.5)))
    rows.insert(-2, absorbed)
    rows[-2]['parentUuid'] = 'absorbed'
    state, _ = assert_check(tmp_path, monkeypatch, rows, 'the record shows the person typed after it')
    carries_the_marks(state)


# -- the program's history note after a refresh's last turn (the measured forms of claude._history_suppression) -------

HISTORY_NOTE = metadata('history-suppression', ts=stamp(58), cause='migration')
ACCOUNT = '-'.join(('00000000', '0000', '4000', '8000', '0' * 10 + '42'))  # a synthetic account id, composed
OWNER_NOTE = metadata('history-suppression', ts=stamp(58), cause='restored_owner_mismatch',
                      vetoedAgainstAccountUuid=ACCOUNT)
# As a requested refresh's record ended, read for kinds and keys alone: the session block, the program's history note,
# then a bridge pointer with noHistoryBackfill.
OBSERVED_TAIL = [*MEASURED_SUFFIX[:7], HISTORY_NOTE, MEASURED_SUFFIX[8]]


def closed_turn():
    return [prompt(50, 'current', None, 'current-prompt'), answer(55, 'handoff', 'current'),
            duration(56, 'handoff', 'handoff-answer')]


def test_the_observed_tail_with_its_history_note_passes_the_requested_refresh(tmp_path, monkeypatch):
    assert [row['type'] for row in OBSERVED_TAIL] == [
        'last-prompt', 'custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner', 'atis-latch',
        'history-suppression', 'bridge-session']
    assert OBSERVED_TAIL[-1]['noHistoryBackfill'] is True
    assert HISTORY_NOTE.keys() == {'type', 'sessionId', 'ts', 'cause'}
    state, _ = assert_check(tmp_path, monkeypatch, closed_turn() + OBSERVED_TAIL)
    assert refresh_close(state).tail_clear


def test_both_measured_history_notes_follow_the_duration(tmp_path, monkeypatch):
    for note in (HISTORY_NOTE, OWNER_NOTE):
        state, _ = assert_check(tmp_path, monkeypatch, closed_turn() + [note])
        assert refresh_close(state).tail_clear


@pytest.mark.parametrize('change', [
    dict(cause='restored'), dict(cause='migration-other'), dict(cause=None), dict(extra='synthetic'),
    dict(uuid='synthetic'), dict(timestamp=stamp(58)), dict(ts='not a time'), dict(sessionId='another-session'),
    dict(vetoedAgainstAccountUuid=ACCOUNT),
], ids=['cause-prefix', 'cause-longer', 'cause-missing', 'added-key', 'uuid', 'timestamp', 'bad-ts', 'other-session',
        'migration-with-account'])
def test_an_unmeasured_history_note_still_refuses(tmp_path, monkeypatch, change):
    note = dict(HISTORY_NOTE, **change)
    tail = [*MEASURED_SUFFIX[:7], note, MEASURED_SUFFIX[8]]
    assert_check(tmp_path, monkeypatch, closed_turn() + tail, 'later record row is not proved')


def test_a_history_note_before_the_turns_end_changes_nothing(tmp_path, monkeypatch):
    plain, _ = assert_check(tmp_path, monkeypatch, closed_turn())
    rows = closed_turn()
    rows.insert(2, dict(HISTORY_NOTE))  # between the answer and the duration
    noted, _ = assert_check(tmp_path, monkeypatch, rows)
    assert (refresh_close(noted).turn, refresh_close(noted).input_at, refresh_close(noted).tail_clear) == (
        refresh_close(plain).turn, refresh_close(plain).input_at, refresh_close(plain).tail_clear)
