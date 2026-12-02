"""Ordinary task queue reading from synthetic Claude records and saved launches."""

from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck.harness import claude


AT = datetime(2032, 4, 5, 6, 7, tzinfo=timezone.utc)
SESSION = 'synthetic-session'
VERSION = '2.1.331'
NOTICE = ('<task-notification>\n<task-id>synthetic-task</task-id>\n'
          '<tool-use-id>synthetic-background-call</tool-use-id>\n'
          '<output-file>/synthetic/task-output</output-file>\n'
          '<status>completed</status>\n<summary>Synthetic task</summary>\n</task-notification>')
HELD = 'task notification queue unresolved'


def stamp(second):
    return (AT + timedelta(seconds=second)).isoformat()


def root(kind, second, uuid, parent, **fields):
    return dict(type=kind, timestamp=stamp(second), uuid=uuid, parentUuid=parent, sessionId=SESSION,
                session_id=SESSION, version=VERSION, isSidechain=False, **fields)


def prompt(second, uuid, parent, identity):
    return root('user', second, uuid, parent, promptId=identity,
                message=dict(role='user', content='Synthetic prompt'))


def queue(operation, second, **fields):
    return dict(type='queue-operation', operation=operation, content=NOTICE, sessionId=SESSION,
                timestamp=stamp(second), **fields)


def duration(second, parent):
    return root('system', second, 'synthetic-duration', parent, subtype='turn_duration', durationMs=9000)


def record_rows():
    # The removal can precede the tool result in file order. The carrier keeps
    # the exact enqueue timestamp, in both the row and the attachment.
    attached_at = stamp(3)
    return [
        prompt(1, 'synthetic-root', None, 'synthetic-prompt'),
        root('assistant', 2, 'synthetic-assistant-tool', 'synthetic-root', message=dict(
            role='assistant', id='msg_staging_tool', model='claude-sonnet-4-6', stop_reason='tool_use',
            content=[dict(type='tool_use', id='synthetic-foreground-call', name='Read',
                          input=dict(file_path='/synthetic/input'))])),
        queue('enqueue', 3),
        queue('remove', 4.001, reason='absorbed_mid_turn',
              commandUuid='synthetic-command', deliveryId='synthetic-delivery'),
        root('user', 4, 'synthetic-result', 'synthetic-assistant-tool', promptId='synthetic-prompt',
             sourceToolAssistantUUID='synthetic-assistant-tool',
             message=dict(role='user', content=[dict(type='tool_result', tool_use_id='synthetic-foreground-call',
                                                     content='Synthetic result')])),
        root('attachment', 3, 'synthetic-attachment', 'synthetic-result', dataFlowOn=True,
             rendered=[dict(content='Synthetic notice')], renderedInHumanTurn=[dict(content='Synthetic notice')],
             renderedRole='system', userType='external', entrypoint='cli', cwd='/synthetic', gitBranch='synthetic',
             attachment=dict(type='queued_command', prompt=NOTICE, source_uuid='synthetic-command',
                             delivery_id='synthetic-delivery', commandMode='task-notification',
                             origin=dict(kind='task-notification', producer='session-task'),
                             rowSource='recorded', runId='synthetic-run', timestamp=attached_at)),
        root('assistant', 7, 'synthetic-reply', 'synthetic-attachment',
             message=dict(role='assistant', id='msg_staging_reply', model='claude-sonnet-4-6',
                          stop_reason='end_turn', content=[dict(type='text', text='Synthetic reply')])),
        duration(8, 'synthetic-reply'),
    ]


def write_rows(record, rows, mode='w'):
    with record.open(mode) as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')


def save_launch(record, trusted, *starts):
    history = [dict(record=str(record), at=stamp(second), harness='claude', pool='synthetic-pool')
               for second in starts]
    launch = dict(history[-1], version=VERSION, resume=SESSION if len(starts) > 1 else None, pane='%17', pid=1234)
    trusted.mkdir(parents=True, exist_ok=True)
    (trusted / 'record').write_text(str(record) + '\n')
    (trusted / 'launch.json').write_text(json.dumps(launch))
    write_rows(trusted / 'record-launches.jsonl', history)


@pytest.fixture
def saved_record(tmp_path):
    runtime = tmp_path / 'runtime'
    record = runtime / 'seats' / 'synthetic-seat' / 'home' / 'projects' / 'synthetic' / f'{SESSION}.jsonl'
    record.parent.mkdir(parents=True)
    trusted = runtime / 'trusted' / 'synthetic-seat'
    save_launch(record, trusted, 0)
    return record, trusted


def assert_hold(record, expected):
    state = claude.state(record)
    inputs = claude.inputs(record)
    assert state.queue_error == (HELD if expected else None)
    assert bool(inputs.diagnostics().get('queue_holds')) is expected
    assert all(item.text != NOTICE for item in inputs)


def consumption(record):
    task_queue = claude._Reader(record).task_queue
    return task_queue, task_queue.ledger.unique(NOTICE)


def chained_rows():
    rows = record_rows()
    _, tool, enqueue, remove, result, attachment, reply, end = rows
    anchor_text = NOTICE.replace('synthetic-task', 'synthetic-first-task')
    anchor = dict(attachment, uuid='synthetic-first-attachment', timestamp=stamp(2.5), attachment=dict(
        attachment['attachment'], prompt=anchor_text, source_uuid='first-command', delivery_id='first-delivery',
        timestamp=stamp(2.5)))
    attachment['parentUuid'] = anchor['uuid']
    return [
        *rows[:2],
        dict(enqueue, content=anchor_text, timestamp=stamp(2.5)),
        root('assistant', 2.75, 'synthetic-intervening', tool['uuid'], message=dict(
            role='assistant', id='msg_staging_note', model='claude-sonnet-4-6',
            stop_reason='tool_use', content=[dict(type='text', text='Synthetic intermediate reply')])),
        enqueue,
        dict(remove, content=anchor_text, commandUuid='first-command', deliveryId='first-delivery'),
        remove, result, anchor, attachment, reply, end,
    ]


def request_rows(chain=False):
    rows = (chained_rows() if chain else record_rows())[:-1]
    attachment, reply = rows[-2:]
    context = root('attachment', 5, 'synthetic-context', attachment['uuid'],
                   attachment=dict(type='silent_turn_reminder', text='Synthetic context'))
    request = dict(type='api-request', version=VERSION, sessionId=SESSION, querySource='repl_main_thread',
                   id='synthetic-request', timestamp=stamp(6), keep=1, base='synthetic-base',
                   shapeHash='a' * 64, requestDigest='b' * 64, tail=['c' * 64], params={}, cacheControl=[])
    reply.update(parentUuid=context['uuid'], madeBy='model', requestRef=request['id'])
    rows[-1:] = [context, request, reply]
    return rows


def resume():
    return dict(type='derived-from', v=1, sessionId=SESSION,
                sessions=[dict(type='claude_code_session', id=SESSION, via='resume')])


@pytest.mark.parametrize('chain', [False, True])
def test_request_link_proves_absorption_without_completing_the_turn(saved_record, chain):
    record, _ = saved_record
    rows = request_rows(chain)
    write_rows(record, rows[:-1])
    assert_hold(record, True)

    write_rows(record, rows[-1:], 'a')
    assert_hold(record, False)
    task_queue, slot = consumption(record)
    assert slot.last is None
    assert not task_queue.ledger.proved(slot)
    assert not claude.state(record).completed_turns

    # Several blocks from the same model response can share the request.
    write_rows(record, [dict(rows[-1], uuid='synthetic-reply-final', parentUuid=rows[-1]['uuid']),
                        resume()], 'a')
    assert_hold(record, False)
    state = claude.state(record)
    assert not state.completed_turns
    assert state == claude._Reader(record).state()


@pytest.mark.parametrize('difference', [
    'no-request', 'no-ref', 'wrong-ref', 'invalid-ref', 'duplicate-request', 'duplicate-reply',
    'other-assistant-branch', 'other-session-request', 'other-query-source', 'unmeasured-request',
    'unmeasured-assistant', 'late-request', 'backdated-request', 'backdated-assistant',
    'new-prompt', 'resume', 'compaction', 'wrong-prompt', 'timestamp-skew', 'other-attachment-envelope',
])
def test_request_link_requires_its_own_unambiguous_ordered_branch(saved_record, difference):
    record, _ = saved_record
    rows = request_rows()
    request, reply = rows[-2:]
    if difference == 'no-request':
        del rows[-2]
    elif difference == 'no-ref':
        del reply['requestRef']
    elif difference == 'wrong-ref':
        reply['requestRef'] = 'other-request'
    elif difference == 'invalid-ref':
        request['id'] = reply['requestRef'] = 'invalid request'
    elif difference == 'duplicate-request':
        rows.append(dict(request))
    elif difference == 'duplicate-reply':
        rows.append(dict(reply))
    elif difference == 'other-assistant-branch':
        reply['parentUuid'] = 'synthetic-assistant-tool'
    elif difference == 'other-session-request':
        request['sessionId'] = 'other-session'
    elif difference == 'other-query-source':
        request['querySource'] = 'subagent'
    elif difference == 'unmeasured-request':
        del request['requestDigest']
    elif difference == 'unmeasured-assistant':
        reply['madeBy'] = 'system'
    elif difference == 'late-request':
        rows[-2:] = reply, request
    elif difference == 'backdated-request':
        request['timestamp'] = stamp(4)
    elif difference == 'backdated-assistant':
        reply['timestamp'] = stamp(5.5)
    elif difference == 'new-prompt':
        rows.insert(-1, prompt(6.5, 'synthetic-next-root', reply['parentUuid'], 'synthetic-next-prompt'))
    elif difference == 'resume':
        rows.insert(-1, resume())
    elif difference == 'compaction':
        rows.insert(-1, root('system', 6.5, 'synthetic-compaction', reply['parentUuid'],
                             subtype='compact_boundary'))
    elif difference == 'wrong-prompt':
        rows[4]['promptId'] = 'synthetic-next-prompt'
    elif difference == 'timestamp-skew':
        rows[5]['timestamp'] = rows[5]['attachment']['timestamp'] = stamp(2.998)  # beyond the measured 1 ms lead
    elif difference == 'other-attachment-envelope':
        attachment = rows[5]
        del attachment['renderedInHumanTurn'], attachment['attachment']['rowSource'], attachment['attachment']['runId']
        attachment['attachment']['humanTurn'] = True
    write_rows(record, rows)

    assert_hold(record, True)
    assert not claude.state(record).completed_turns


@pytest.mark.parametrize('difference', ['duplicate-request', 'other-assistant-branch', 'duplicate-reply-id',
                                        'different-response'])
def test_later_ambiguity_withdraws_the_request_link_in_both_walks(saved_record, difference):
    record, _ = saved_record
    rows = request_rows()
    write_rows(record, rows)
    assert_hold(record, False)

    request, reply = rows[-2:]
    later = {
        'duplicate-request': dict(request, querySource='subagent'),
        'other-assistant-branch': dict(reply, uuid='synthetic-other-reply', parentUuid='synthetic-result'),
        'duplicate-reply-id': {key: value for key, value in reply.items() if key != 'requestRef'},
        'different-response': dict(reply, uuid='synthetic-other-reply', parentUuid=reply['uuid'],
                                   message=dict(reply['message'], id='msg_other_response')),
    }[difference]
    write_rows(record, [later], 'a')
    assert_hold(record, True)
    assert claude.state(record) == claude._Reader(record).state()


def test_request_link_covers_only_its_notice_and_keeps_ownership_separate(saved_record):
    record, _ = saved_record
    rows = request_rows(chain=True)
    rows[-4]['parentUuid'] = rows[-5]['parentUuid']  # separate attachments of the same tool result
    write_rows(record, rows)
    task_queue, slot = consumption(record)
    assert task_queue.ledger.proved(slot) is False
    other_holds = [hold for hold in task_queue.holds.values() if hold.slot is not slot]
    own_holds = [hold for hold in task_queue.holds.values() if hold.slot is slot]
    assert own_holds and all(task_queue.discharged(hold) for hold in own_holds)
    assert other_holds and all(not task_queue.discharged(hold) for hold in other_holds)
    task_queue.hold('early-watch-binding-unproved', text=NOTICE)
    assert not task_queue.discharged(task_queue.holds['early-watch-binding-unproved', slot])
    assert_hold(record, True)


@pytest.mark.parametrize('boundary', [2.875, 6.5])
def test_request_link_fits_the_same_saved_launch_as_every_attachment(saved_record, boundary):
    record, trusted = saved_record
    rows = request_rows(chain=True)
    for row in rows[:2]:
        del row['version']  # the ancestor enters only the ledger
    write_rows(record, rows)
    assert_hold(record, False)

    record_bytes = record.read_bytes()
    save_launch(record, trusted, 0, boundary)
    assert record.read_bytes() == record_bytes
    assert_hold(record, True)
    assert 'consumption-launch-unproved' in ' '.join(claude.state(record).queue_holds)
    assert 'consumption-launch-unproved' in ' '.join(claude.inputs(record).diagnostics()['queue_holds'])


@pytest.mark.parametrize('chain', [False, True])
def test_absorbed_notice_clears_after_its_linked_turn_ends(saved_record, chain):
    record, trusted = saved_record
    rows = chained_rows() if chain else record_rows()
    write_rows(record, rows[:-1])
    assert_hold(record, True)

    write_rows(record, rows[-1:], 'a')
    assert_hold(record, False)
    assert claude.state(record) == claude._Reader(record).state()

    # A later read uses the current saved launch, even with the record bytes unchanged.
    save_launch(record, trusted, 0, 6)
    assert_hold(record, True)
    assert 'consumption-launch-unproved' in ' '.join(claude.state(record).queue_holds)
    assert 'consumption-launch-unproved' in ' '.join(claude.inputs(record).diagnostics()['queue_holds'])


@pytest.mark.parametrize('difference', ['missing-id', 'invalid-id', 'sidechain', 'other-session'])
def test_incomplete_prompt_identity_only_breaks_absorption_at_its_own_root(saved_record, difference):
    record, _ = saved_record
    rows = record_rows()
    other_prompt = prompt(5, 'synthetic-other-root', 'synthetic-result', '')
    if difference == 'missing-id':
        del other_prompt['promptId']
    elif difference == 'sidechain':
        other_prompt['isSidechain'] = True
    elif difference == 'other-session':
        other_prompt['sessionId'] = other_prompt['session_id'] = 'other-session'
    rows.insert(5, other_prompt)
    write_rows(record, rows)

    task_queue, slot = consumption(record)
    blocked = difference in ('missing-id', 'invalid-id')
    assert (slot.opened, task_queue.ledger.proved(slot), claude.state(record).queue_error,
            bool(claude.inputs(record).diagnostics().get('queue_holds'))) == (
                int(not blocked), not blocked, HELD if blocked else None, blocked)


def test_saved_launch_covers_ancestor_without_its_own_hold(saved_record):
    record, trusted = saved_record
    rows = chained_rows()
    # The first enqueue precedes the first versioned row. Both enqueues are
    # tracked by the ledger, but only the later one enters the task notice queue.
    for row in rows[:2]:
        del row['version']
    write_rows(record, rows)

    task_queue, slot = consumption(record)
    assert slot.through is not None and task_queue.ledger.proved(slot)
    assert {hold.slot for hold in task_queue.holds.values()} == {slot}
    assert not task_queue.provisional_owners
    assert_hold(record, False)

    # The new launch starts strictly between the ancestor and final enqueues.
    record_bytes = record.read_bytes()
    save_launch(record, trusted, 0, 2.875)
    assert record.read_bytes() == record_bytes
    state = claude.state(record)
    inputs = claude.inputs(record)
    assert (state.queue_error, getattr(state, 'queue_holds', ()), inputs.diagnostics().get('queue_holds')) == (
        HELD, ('task queue: consumption-launch-unproved',), ['task queue: consumption-launch-unproved'])
    assert state == claude._Reader(record).state()

    # A launch after the entire proof leaves all its evidence in one window.
    save_launch(record, trusted, 0, 9)
    assert record.read_bytes() == record_bytes
    assert_hold(record, False)


@pytest.mark.parametrize('difference', [
    'missing-attachment', 'wrong-source', 'wrong-delivery', 'duplicate-attachment', 'duplicate-removal-id',
    'missing-result-link', 'wrong-prompt', 'request-only', 'unrelated-end', 'new-prompt',
    'new-prompt-before-attachment', 'early-end', 'timestamp-mismatch', 'timestamp-skew',
])
def test_absorbed_notice_stays_held_without_its_own_unique_consumption(saved_record, difference):
    record, _ = saved_record
    rows = record_rows()
    attachment = rows[5]
    if difference == 'missing-attachment':
        del rows[5]
    elif difference in ('wrong-source', 'wrong-delivery'):
        attachment['attachment']['source_uuid' if difference == 'wrong-source' else 'delivery_id'] = 'other-id'
    elif difference == 'duplicate-attachment':
        rows.append(dict(attachment, uuid='synthetic-duplicate'))
    elif difference == 'duplicate-removal-id':
        rows.append(dict(rows[3], content='Synthetic unrelated queue text', deliveryId='other-id'))
    elif difference == 'missing-result-link':
        rows[4]['sourceToolAssistantUUID'] = 'synthetic-other-call-row'
    elif difference == 'wrong-prompt':
        rows[4]['promptId'] = 'synthetic-other-prompt'
    elif difference == 'request-only':
        rows[6:] = [dict(type='api-request', sessionId=SESSION, version=VERSION,
                         querySource='repl_main_thread', id='synthetic-request', timestamp=stamp(5))]
    elif difference == 'unrelated-end':
        rows[-1]['parentUuid'] = 'synthetic-assistant-tool'
    elif difference == 'new-prompt':
        rows[6:] = [
            prompt(6, 'synthetic-other-root', 'synthetic-attachment', 'synthetic-other-prompt'),
            dict(rows[6], parentUuid='synthetic-other-root'), rows[-1],
        ]
    elif difference == 'new-prompt-before-attachment':
        rows.insert(5, prompt(5, 'synthetic-other-root', 'synthetic-result', 'synthetic-other-prompt'))
    elif difference == 'early-end':
        rows[-1]['timestamp'] = stamp(4)
    elif difference == 'timestamp-mismatch':
        attachment['attachment']['timestamp'] = stamp(2.999)
    elif difference == 'timestamp-skew':
        attachment['timestamp'] = attachment['attachment']['timestamp'] = stamp(2.998)  # beyond the measured 1 ms lead
    write_rows(record, rows)
    assert_hold(record, True)


@pytest.mark.parametrize('difference', ['unbound-parent', 'wrong-parent-turn', 'request-only'])
def test_chained_notice_requires_bound_parent_and_linked_end(saved_record, difference):
    record, _ = saved_record
    rows = chained_rows()
    if difference == 'unbound-parent':
        rows[-4]['attachment']['source_uuid'] = 'other-command'
    elif difference == 'wrong-parent-turn':
        rows.insert(-3, prompt(6, 'other-root', rows[-4]['uuid'], 'other-prompt'))
    elif difference == 'request-only':
        rows[-2:] = [dict(type='api-request', sessionId=SESSION, version=VERSION,
                          querySource='repl_main_thread', id='synthetic-request', timestamp=stamp(5))]
    write_rows(record, rows)
    assert_hold(record, True)


@pytest.mark.parametrize('outer, embedded, settles', [
    (0, 0, True), (-0.001, -0.001, True), (-0.002, -0.002, False), (0.001, 0.001, False), (-0.001, 0, False),
    (0, -0.001, False)])
def test_a_recorded_attachment_may_lead_its_enqueue_by_one_millisecond(saved_record, outer, embedded, settles):
    """Real records date the absorbed attachment at its enqueue, or 1 ms before it (the same instant rounded twice),
    and its own two times always agree. Nothing earlier, later or disagreeing takes the recorded form."""
    record, _ = saved_record
    rows = record_rows()
    attachment = rows[5]
    assert attachment['type'] == 'attachment'
    attachment['timestamp'] = stamp(3 + outer)
    attachment['attachment']['timestamp'] = stamp(3 + embedded)
    write_rows(record, rows)
    assert_hold(record, not settles)


POSITION = dict(turnIndex=4, promptIndex=7)


@pytest.mark.parametrize('second_input, settles', [
    ('summary of the same turn', True),
    ('summary of another turn index', False),
    ('summary of another prompt index', False),
    ('summary naming another turn prompt', False),
    ('summary without its turn position', False),
    ('a second ordinary input of the prompt', False),
    ('a typed input after the summary', False),
    ('the compaction after the attachment', False),
])
def test_a_compaction_summary_that_continues_the_turn_is_not_a_second_input(saved_record, second_input, settles):
    """A turn compacted before the enqueue: its summary row (isCompactSummary) carries the same turnPromptId, turnIndex
    and promptIndex as the turn's first input row, so it continues that turn and is not a second input of it. If any
    one differs, or the row is no summary, it is a new input and the notice stays held; a typed input after the summary
    still counts, and a compaction that the proof would span still crosses it."""
    record, _ = saved_record
    rows = record_rows()
    turn = dict(turnPromptId='synthetic-prompt', turnPosition=dict(POSITION), turnOrigin='human')
    rows[0].update(turn)
    second = 1.4 if second_input != 'the compaction after the attachment' else 5.5
    boundary = root('system', second, 'synthetic-boundary', None, subtype='compact_boundary')
    summary = root('user', second + 0.2, 'synthetic-summary', 'synthetic-boundary', promptId='synthetic-prompt',
                   message=dict(role='user', content='Synthetic summary'), isCompactSummary=True,
                   isVisibleInTranscriptOnly=True, **turn)
    if second_input == 'summary of another turn index':
        summary['turnPosition'] = dict(POSITION, turnIndex=5)
    elif second_input == 'summary of another prompt index':
        summary['turnPosition'] = dict(POSITION, promptIndex=8)
    elif second_input == 'summary naming another turn prompt':
        summary['turnPromptId'] = 'synthetic-other-prompt'
    elif second_input == 'summary without its turn position':
        del summary['turnPosition']
    elif second_input == 'a second ordinary input of the prompt':
        del summary['isCompactSummary'], summary['isVisibleInTranscriptOnly']
    if second_input == 'the compaction after the attachment':
        # The summary itself continues the turn, but the proof from the attachment to the turn's end spans the
        # compaction, which crosses it.
        boundary['parentUuid'] = 'synthetic-attachment'
        rows[6]['parentUuid'] = 'synthetic-summary'
        write_rows(record, [*rows[:6], boundary, summary, *rows[6:]])
    else:
        boundary['parentUuid'] = 'synthetic-root'
        rows[1]['parentUuid'] = 'synthetic-summary'
        extra = []
        if second_input == 'a typed input after the summary':
            extra = [root('user', 1.7, 'synthetic-typed', 'synthetic-summary', promptId='synthetic-prompt',
                          message=dict(role='user', content='Synthetic typed input'), **turn)]
            rows[1]['parentUuid'] = 'synthetic-typed'
        write_rows(record, [rows[0], boundary, summary, *extra, *rows[1:]])
    assert_hold(record, not settles)
