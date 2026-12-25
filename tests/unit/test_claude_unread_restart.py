"""Generated records and in-memory readings for an unread grouped stop."""
from types import SimpleNamespace

import pytest

from quarterdeck import headlines, idle, watch
from quarterdeck.harness import claude, claude_background, claude_eligibility
from tests.unit import test_claude_grouped_restart as grouped

VERSION = '2.1.358'
BINDING = claude_eligibility.Binding(VERSION, '0' * 64, {'watch', 'background-stop', 'root-turn'})
forms = grouped.forms


def rows(**options):
    return grouped.sequence(version=VERSION, watch=lambda: grouped.exact_origin(VERSION), **options)


def classify(items):
    return claude.unread_stop(list(enumerate(items, 1)), forms.SESSION, len(items))


def test_specific_stop_held_in_both_readings_without_a_join(tmp_path):
    items = rows()
    record = forms.record(tmp_path, items)
    found = claude.inputs(record, BINDING)
    state, turns = claude.read_bound(record, BINDING)
    assert claude.GROUPED_UNREAD in found.queue_holds
    assert found.skip_counts['queue-operation', 'task notification queue unresolved']
    assert not found.grouped
    assert state.queue_error == 'grouped restart unread'
    assert state.pending_tools is None and idle.check(state).dimension == 'queue-unknown'
    assert state.queued == tuple(row['content'] for row in items if row.get('operation') == 'enqueue')
    assert len(turns) == 1
    assert VERSION not in claude_background.GROUPED_RESTART_VERSIONS
    seat = SimpleNamespace(pane=lambda: SimpleNamespace(dead=False), join=lambda: SimpleNamespace(record=record),
                           harness=SimpleNamespace(state=lambda _: state, waiting_for_human=lambda _: False))
    assert watch.activity(seat).state == 'unknown'
    assert claude.GROUPED_UNREAD in watch.activity(seat).detail


def test_grouped_summary_and_other_queue_errors_remain_distinct():
    facts = watch.Facts('ok', 0, 0, 0, queue_unknown=[
        'a: queue unknown: grouped restart unread', 'b: queue unknown: unknown queue operation'])
    assert 'grouped restart unread' in headlines.status_line(facts)
    assert all(item in headlines.details(facts) for item in facts.queue_unknown)


def test_aggregate_labels_are_not_membership_or_neutrality(tmp_path):
    items = rows(routes=(True, True), between=[
        dict(type='tools-used', sessionId=forms.SESSION, tools=['Bash']),
        dict(type='derived-from', sessionId=forms.SESSION, v=1,
             sessions=[dict(type='claude_code_session', id='synthetic', via='branch')])])
    stop = classify(items)
    assert len(stop.kills) == 1 and stop.kills[0][1:3] == (forms.CALL, forms.TASK)
    assert all(classify(items[:i]) is None for i in range(len(items)))
    state, _ = claude.read_bound(forms.record(tmp_path, items), BINDING)
    assert claude.GROUPED_UNREAD in state.queue_error
    assert state.pending_tools is None
    assert not hasattr(state, '_unread_restart')  # ordinary bookkeeping still holds independently


@pytest.mark.parametrize('damage', ['other version', 'parent', 'session', 'duplicate', 'missing', 'extra',
                                    'unknown metadata', 'wrong carrier', 'broken header', 'early', 'gap'])
def test_incomplete_or_other_forms_get_no_grouped_identity(damage):
    items = rows()
    if damage == 'other version':
        items[-1]['version'] = '2.1.353'
    if damage == 'parent':
        items[-1]['parentUuid'] = 'different'
    if damage == 'session':
        items[-3]['sessionId'] = 'other'
    if damage == 'duplicate':
        items.insert(-4, items[-5])
    if damage == 'missing':
        items.pop(-4)
    if damage == 'extra':
        items.insert(-3, forms.queue('dequeue', 4.2))
    if damage == 'unknown metadata':
        items.insert(-3, grouped.route() | {'other': True})
    if damage == 'wrong carrier':
        items[-1]['message']['content'] += ' '
    if damage == 'broken header':
        items[-5]['content'] = 'unknown'
    if damage == 'early':
        items[-2]['timestamp'] = forms.stamp(1)
    if damage == 'gap':
        numbered = list(enumerate(items, 1))
        numbered[-1] = len(items) + 1, items[-1]
        assert claude.unread_stop(numbered, forms.SESSION, len(items)) is None
        return
    assert classify(items) is None


def test_extra_input_survives_as_an_independent_hold(tmp_path):
    items = rows() + [forms.queue('enqueue', 5, content='another input')]
    state, _ = claude.read_bound(forms.record(tmp_path, items), BINDING)
    assert 'another input' in state.queued and state.pending_tools is None
    assert not hasattr(state, '_unread_restart')


def test_sole_observation_keeps_doubt_and_needs_the_joined_launch(tmp_path):
    import json
    from quarterdeck import trusted_files
    from quarterdeck.seat import Launched

    record = forms.record(tmp_path, rows())
    folder = grouped.trusted(tmp_path, version=VERSION)
    filename = folder / trusted_files.LAUNCH
    saved = json.loads(filename.read_text()) | {'start': '4243'}
    filename.write_text(json.dumps(saved))
    harness = claude.ClaudeHarness(binder=lambda _: BINDING)
    state = harness.state(record)
    launch = Launched(**saved)
    assert harness.unread_restart(record, state, launch) == classify(rows())
    assert idle.check(state).dimension == 'queue-unknown'
    assert idle.check(state, explicit=True).dimension == 'queue-pending'
    assert harness.unread_restart(record, state, Launched(**(saved | {'start': '4244'}))) is None


def test_later_work_keeps_the_label_but_cannot_prove_a_sole_stop(tmp_path):
    items = rows() + [forms.typed(6, 'next', 'New turn') | {'version': VERSION}]
    state, _ = claude.read_bound(forms.record(tmp_path, items), BINDING)
    assert claude.GROUPED_UNREAD in state.queue_error
    assert not hasattr(state, '_unread_restart')


def finished_job(session, stamp):
    """Another job reports natural completion on a carrier this reader cannot settle.
    It predates the probe, shares neither identifier and contributes no queue item.
    """
    call, task = 'earlier-call', 'earlier-task'
    source = SimpleNamespace(description='Earlier work', output=f'/synthetic/{task}.output')
    finished = claude_background.shell_notice_text(SimpleNamespace(call=call, task=task), 'completed', source)
    entries = [
        forms.typed(0, 'earlier-prompt', 'Earlier work'),
        forms.tool(1, VERSION, call, 'Bash', command='synthetic', description=source.description,
                   run_in_background=True),
        forms.row('user', 2, VERSION, promptId='earlier-prompt', sourceToolAssistantUUID='earlier-use',
                  message=dict(role='user', content=[dict(type='tool_result', tool_use_id=call, is_error=False,
                      content=f'Command running in background with ID: {task}. Output is being written to: '
                              f'{source.output}. {claude_background.BASH_ACK_GUIDANCE}')]),
                  toolUseResult=dict(backgroundTaskId=task, stdout='', stderr='', interrupted=False,
                                     isImage=False, noOutputExpected=False)),
        forms.row('system', 3, VERSION, subtype='turn_duration', durationMs=1000),
        forms.row('attachment', 4, VERSION, attachment=dict(type='queued_command', commandMode='task-notification',
                  origin=dict(kind='task-notification'), prompt=finished)),
    ]
    parent = None
    for i, (entry, uid) in enumerate(zip(entries, ('start', 'use', 'ack', 'end', 'notice'), strict=True)):
        entry.update(uuid='earlier-' + uid, parentUuid=parent, version=VERSION, sessionId=session, timestamp=stamp(i))
        parent = entry['uuid']
    return entries


def later_handoff():
    return [
        forms.typed(6, 'next', 'Write a handoff') | dict(version=VERSION, uuid='later-input',
                                                        parentUuid='grouped-carrier'),
        forms.row('assistant', 7, VERSION, uuid='later-answer', parentUuid='later-input',
                  message=dict(role='assistant', stop_reason='end_turn',
                               content=[dict(type='text', text='Synthetic reply')])),
        forms.row('system', 8, VERSION, uuid='later-end', parentUuid='later-answer',
                  subtype='turn_duration', durationMs=2000),
    ]


@pytest.mark.parametrize('change', [
    'none', 'automatic', 'approval', 'self', 'other role', 'office', 'office session', 'office role',
    'human', 'desk', 'temporary',
    'other attempt', 'other launch', 'other record', 'old turn', 'wrong pane', 'dead process',
    'unknown box', 'draft', 'screen queue', 'working', 'metadata', 'finished job', 'other input',
])
def test_counted_systems_fresh_needs_a_later_turn_and_only_one_doubt(tmp_path, monkeypatch, change):
    import json
    from quarterdeck import handoff_refresh, request_queue, seat as seats, trusted_files
    from quarterdeck.harness.types import Screen

    items = rows(routes=(True, False) if change == 'metadata' else (False, False))
    if change == 'finished job':
        items = finished_job(forms.SESSION, lambda n: forms.stamp(n - 8)) + items
    if change != 'old turn':
        items += later_handoff()
    if change == 'other input':
        items.append(forms.queue('enqueue', 9, content='another prompt'))
    record = forms.record(tmp_path, items)
    launch_file = grouped.trusted(tmp_path, version=VERSION) / trusted_files.LAUNCH
    saved = json.loads(launch_file.read_text()) | {'start': '4243'}
    launch_file.write_text(json.dumps(saved))
    launch = seats.Launched(**saved)
    harness = claude.ClaudeHarness(binder=lambda _: BINDING)
    state, turns = harness.read(record)
    assert claude.GROUPED_UNREAD in state.queue_error and state.pending_tools is None
    assert idle.check(state).dimension == 'queue-unknown'
    if change == 'finished job':
        assert len(state.active_tools) == 2
    if change in ('metadata', 'finished job', 'other input'):
        assert not hasattr(state, '_unread_restart')
    if change == 'none':
        assert turns[-1].timed and turns[-1].started > classify(rows()).written
        assert harness.unread_restart(record, harness.state_for_relaunch(record, grouped.LAUNCH_AT), launch)
    pane = SimpleNamespace(id=launch.pane, pid=launch.pid + (change == 'wrong pane'), dead=False)
    role = {'desk': 'desk', 'office role': 'office'}.get(change, 'worker')
    spec = SimpleNamespace(role=role, temporary=change == 'temporary')
    ship = SimpleNamespace(kind='office' if change == 'office' else 'crew',
                           seats={'helper': SimpleNamespace(role='worker' if change == 'other role' else 'systems')})
    session = SimpleNamespace(name='office' if change == 'office session' else 'crew', human=change == 'human')
    seat = SimpleNamespace(name='quill', harness=harness, launched=lambda: launch, pane=lambda: pane, ship=ship,
                           spec=spec, session=session)
    monkeypatch.setattr(seats, 'process_alive', lambda pid, start: change != 'dead process'
                        and (pid, start) == (launch.pid, launch.start))
    meta = dict(attempt='trial', attempt_seat=seat.name, counted_request='ask', expected_handoff='note',
                origin=request_queue.launch_binding(seat), counted_record=[str(record), 1, 2],
                caller=seat.name if change == 'self' else 'helper')
    acting = SimpleNamespace(explicit_fresh=change != 'automatic', request=tmp_path / 'trial.json', handoff='note',
                             counted_record=meta['counted_record'], metadata=meta)
    if change == 'approval':
        acting.approval = 'elsewhere'
    elif change == 'other attempt':
        meta['attempt'] = 'different'
    elif change == 'other launch':
        meta['origin']['pid'] += 1
    elif change == 'other record':
        meta['counted_record'] = [str(record), 1, 3]
    screen = Screen('', {'unknown box': None, 'draft': 'draft'}.get(change, ''), working=change == 'working',
                    queued=int(change == 'screen queue'))
    stop = handoff_refresh._grouped_fresh(seat, acting, 'ask', launch, record, state, screen)
    assert stop == (classify(rows()) if change == 'none' else None)
    assert idle.check(state).dimension == 'queue-unknown'


@pytest.mark.parametrize('change', ['clear', 'waiting', 'in flight', 'queued', 'consumed', 'posts', 'attempts'])
def test_independent_delivery_needs_complete_negative_evidence(change):
    from quarterdeck import handoff_refresh

    seat = SimpleNamespace(name='quill', _queued_unread=lambda store, attempts: ['post'] if change == 'queued' else [])
    store = SimpleNamespace(reply_inventory_complete=lambda: change != 'posts')
    result = {'in flight': None, 'queued': 'queued', 'consumed': 'queued'}.get(change, 'delivered')
    attempts = SimpleNamespace(latest=lambda name, attempts: {'post': result},
                               undelivered=lambda store, name, results: ['another'] if change == 'waiting' else [],
                               inventory_complete=lambda: change != 'attempts')
    assert handoff_refresh._grouped_delivery_clear(seat, store, attempts, []) is (change in ('clear', 'consumed'))


@pytest.mark.parametrize('second', ['same', 'record', 'screen', 'delivery'])
def test_recovery_rechecks_under_final_admission(tmp_path, monkeypatch, second):
    from quarterdeck import end_proof, handoff_refresh, seat as seats, write_bound

    seat = SimpleNamespace(name='quill', ship=SimpleNamespace(runtime=tmp_path))
    actor = SimpleNamespace(grouped_stop=classify(rows()))
    seen = []

    def check(service, target, order, store, *, own, acting):
        assert target is seat and acting is actor and own == order == 'request'
        seen.append(order)
        delta = second if len(seen) == 2 else 'same'
        acting.grouped_reading = (int(delta == 'record'), 'launch', acting.grouped_stop,
                                  'changed' if delta == 'screen' else 'empty')
        return None, 'pending delivery' if delta == 'delivery' else None

    monkeypatch.setattr(write_bound, 'require_clear', lambda target: None)
    monkeypatch.setattr(handoff_refresh, 'check', check)
    proof = dict(order='request', acting=actor)
    if second == 'same':
        seats.Seat._require_counted_handoff(seat, proof)
    else:
        with pytest.raises(end_proof.Held, match='pending delivery|reading changed'):
            seats.Seat._require_counted_handoff(seat, proof)
    assert seen == ['request', 'request']
