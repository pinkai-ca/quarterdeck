"""A scheduled task's prompt, measured twice on 2.1.331: enqueue, textless dequeue, scheduled_task_fire, then the meta
prompt parented on that fire naming its task and a fire, with the dequeued item's text. That prompt settles its item
and opens its turn as typed input does. Every other meta row stays the program's own reminder: a notice turn with no
input. Generated rows in the witnessed shapes only.
"""

from datetime import timedelta

import pytest

from quarterdeck.harness import claude
from quarterdeck.harness.types import Input
from tests.contract.test_claude_2331_background import AT, fixture, native_end, queue, row, tool

TEXT = 'Synthetic scheduled check: read the inbox and report.'
TASK = 'a1b2c3d4'
FIRE = '-'.join(('1a2b3c4d', 'a1b2', '12a3', 'a12b', 'a12a12345ab6'))  # a synthetic id in the native form


def ended_turn():
    """An earlier typed turn, answered and ended: the queue is idle when the schedule fires."""
    typed = row('user', 0, uuid='synthetic-typed', message=dict(role='user', content='synthetic prompt'),
                origin=dict(kind='human'), promptSource='typed', promptId='synthetic-typed-prompt')
    answer = row('assistant', 1, uuid='synthetic-answer', parentUuid=typed['uuid'], message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic reply.')]))
    return [typed, answer, native_end(2, 'synthetic-end', answer['uuid'])]


def fired(second=10, *, text=TEXT, task=TASK, uuid='synthetic-fire', parent='synthetic-end'):
    """The witnessed rows: enqueue, textless dequeue, the fire (written 4 ms before the enqueue's time), the prompt."""
    enqueue = queue(second, 'enqueue', content=text)
    dequeue = queue(second + .019, 'dequeue')
    fire = row('system', second - .004, subtype='scheduled_task_fire', uuid=uuid, parentUuid=parent, taskId=task,
               cron='*/30 * * * *', prompt='Synthetic schedule prompt.', content='Synthetic schedule fired.',
               isMeta=False, userType='external', entrypoint='cli', cwd='/synthetic', gitBranch='main',
               dataFlowOn=True)
    prompt = row('user', second + .042, uuid=f'{uuid}-prompt', parentUuid=uuid, isMeta=True,
                 message=dict(role='user', content=text), promptId=f'{uuid}-prompt-id',
                 turnPromptId=f'{uuid}-prompt-id', promptSource='system', turnOrigin='scheduled',
                 rowSource='recorded', wakeupSource='schedule_wakeup', scheduledTaskId=task, scheduledFireId=FIRE,
                 queuePriority='later', queueSkipAttachments=True, queueSkipSlashCommands=True)
    return [enqueue, dequeue, fire, prompt]


def answered(second, prompt_row, *, call=None):
    """The scheduled turn's work and end: a Bash call and its result (as 362), or a text answer (as 698)."""
    rows = []
    parent = prompt_row['uuid']
    if call is not None:
        use = tool(second, call, 'Bash', command='qd inbox', description='Read the inbox')
        use.update(uuid=f'{call}-row', parentUuid=parent)
        done = row('user', second + .5, uuid=f'{call}-result', parentUuid=use['uuid'],
                   sourceToolAssistantUUID=use['uuid'], promptId=prompt_row['promptId'],
                   message=dict(role='user', content=[dict(type='tool_result', tool_use_id=call, content='Nothing new.',
                                                           is_error=False)]),
                   toolUseResult=dict(stdout='Nothing new.', stderr='', interrupted=False, isImage=False,
                                      noOutputExpected=False))
        rows, parent = [use, done], done['uuid']
    reply = row('assistant', second + 1, uuid=f'{prompt_row["uuid"]}-reply', parentUuid=parent, message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic scheduled reply.')]))
    return rows + [reply, native_end(second + 1.5, f'{prompt_row["uuid"]}-end', reply['uuid'])]


def witnessed(tmp_path):
    """Two fires in one record, as measured: the first does Bash work (356-362), the second answers (697-698)."""
    first = fired(10)
    second = fired(30, text=TEXT + ' Again.', task='b2c3d4e5', uuid='synthetic-second-fire',
                   parent='synthetic-fire-end')
    rows = ended_turn() + first + answered(13, first[-1], call='synthetic-call') + second + answered(32, second[-1])
    return fixture(tmp_path, rows)


def test_each_scheduled_prompt_settles_its_item_and_opens_its_turn(tmp_path):
    record = witnessed(tmp_path)
    state, turns = claude.read(record)
    assert state.queue_error is None and state.queued == () and state.turn_open is False
    assert [turn.input for turn in turns[-2:]] == [TEXT, TEXT + ' Again.']
    consumed = [item for item in claude.inputs(record) if item.kind == 'consumed']
    assert consumed == [Input(TEXT, AT + timedelta(seconds=10), 'consumed', AT + timedelta(seconds=10.042)),
                        Input(TEXT + ' Again.', AT + timedelta(seconds=30), 'consumed',
                              AT + timedelta(seconds=30.042))]
    assert not any(item.kind == 'queued' for item in claude.inputs(record))


def test_the_turn_opens_at_the_scheduled_prompt(tmp_path):
    rows = ended_turn() + fired(10)
    state = claude.state(fixture(tmp_path, rows))
    assert state.turn_open and state.queued == ()


def test_a_reminder_without_scheduled_ids_stays_a_notice_turn_with_no_input(tmp_path):
    rows = ended_turn() + fired(10)
    for key in ('scheduledTaskId', 'scheduledFireId'):
        del rows[-1][key]
    record = fixture(tmp_path, rows + answered(13, rows[-1]))
    state, turns = claude.read(record)
    assert turns[-1].input == '' and state.queued == (TEXT,)
    assert not any(item.kind == 'consumed' for item in claude.inputs(record))  # the dequeued item stays pending


@pytest.mark.parametrize('case', ['other-text', 'other-task', 'no-fire-id', 'other-parent', 'row-before-prompt',
                                  'row-before-fire', 'no-dequeue', 'older-version'])
def test_a_scheduled_prompt_outside_the_measured_shape_stays_held(tmp_path, case):
    rows = fired(10)
    enqueue, dequeue, fire, prompt = rows
    if case == 'other-text':
        prompt['message']['content'] = TEXT + ' Changed.'
    elif case == 'other-task':
        prompt['scheduledTaskId'] = 'f9e8d7c6'
    elif case == 'no-fire-id':
        del prompt['scheduledFireId']
    elif case == 'other-parent':
        prompt['parentUuid'] = 'synthetic-end'
    elif case == 'row-before-prompt':
        rows.insert(3, row('system', 10.01, subtype='turn_duration', uuid='synthetic-between', parentUuid=fire['uuid']))
    elif case == 'row-before-fire':
        rows.insert(2, queue(10.02, 'enqueue', content='Synthetic other input.'))
    elif case == 'no-dequeue':
        rows.remove(dequeue)
    elif case == 'older-version':
        prompt['version'] = '2.1.317'
    record = fixture(tmp_path, ended_turn() + rows + answered(13, prompt))
    state, turns = claude.read(record)
    assert TEXT in state.queued  # the item stays queued: nothing settled it
    assert turns[-1].input == ''  # the prompt stays the program's own reminder: a notice turn with no input
    assert not any(item.kind == 'consumed' and item.text == TEXT for item in claude.inputs(record))
