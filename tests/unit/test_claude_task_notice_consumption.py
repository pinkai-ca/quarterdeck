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
        attachment['timestamp'] = attachment['attachment']['timestamp'] = stamp(2.999)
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
