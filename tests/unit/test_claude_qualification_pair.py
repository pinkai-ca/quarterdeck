"""A foreground result carrying its watch completion and then the absorbed queue input."""
from copy import deepcopy

import pytest

from quarterdeck.harness import claude_qualification_evidence as native

from . import test_claude_absorbed_chain as watch
from . import test_claude_qualification_absorbed_queue as typed
from .test_claude_qualification import (end, foreground_end, foreground_start, moment, old_rows, queue_row,
                                        response, world, wrapped_root)


CASES = ('root-turn', 'busy-watch', 'bash-timed', 'queue-settlement')


def pair(*, early=True):
    call, ack = watch.watch_turn()[1:3]
    call.update(parentUuid='wrapped', timestamp=moment(11.2))
    ack.update(timestamp=moment(11.3))
    foreground = dict(foreground_start(), parentUuid=ack['uuid'])
    result = dict(foreground_end(), timestamp=moment(14 if early else 12.4))
    return [wrapped_root(), call, ack, foreground,
            queue_row(12.5, 'enqueue', content=watch.TEXT),
            queue_row(13, 'enqueue', content=native.QUEUE),
            queue_row(13.5, 'remove', content=watch.TEXT, reason='absorbed_mid_turn',
                      commandUuid=watch.COMMAND, deliveryId=watch.DELIVERY),
            typed.removal(), result, watch.attachment(12.499),
            typed.attachment(lead_ms=100, parent='absorbedattachment'),
            response(15, 'reply', 'absorbed-queue'), end(16, 'close', 'reply')]


def accepts(world, name, turn):
    data = watch.data_for(world, turn, prefix_rows=old_rows())
    if name in ('queue-settlement', 'own-watch'):
        del data['submission']
    return watch.explained(world, name, data)[0]


@pytest.mark.parametrize('early', [False, True])
@pytest.mark.parametrize('name', CASES)
def test_both_rows_are_proved_on_the_same_chain(world, early, name):
    assert accepts(world, name, pair(early=early))


@pytest.mark.parametrize('early', [False, True])
@pytest.mark.parametrize('fault', [
    'notice lead', 'typed lead', 'late notice', 'late typed', 'foreign notice', 'foreign typed',
    'wrong notice parent', 'wrong typed parent', 'duplicate notice', 'duplicate typed', 'duplicate enqueue',
    'duplicate removal', 'shared id', 'crossed id', 'borrow result', 'error result', 'wrong call', 'outside watch',
    'wrong ack', 'other watch', 'interposed', 'reverse enqueue', 'reverse removal', 'wrong literal',
    'wrong origin', 'wrong notice text', 'ack after enqueue', 'unknown result', 'wrong version', 'third attachment',
    'reverse attachments', 'extra result', 'extra notice',
])
def test_near_pairs_hold_even_if_their_timestamps_need_no_exception(world, fault, early):
    turn = pair(early=early)
    _, call, ack, foreground, put, queued, remove, taken, result, notice, user, *_ = turn
    if fault == 'notice lead':
        turn[9] = watch.attachment(12.498)
    elif fault == 'typed lead':
        turn[10] = typed.attachment(lead_ms=101, parent=notice['uuid'])
    elif fault == 'late notice':
        turn[9] = watch.attachment(12.501)
    elif fault == 'late typed':
        turn[10] = typed.attachment(lead_ms=-1, parent=notice['uuid'])
    elif fault == 'foreign notice':
        notice['sessionId'] = 'other'
    elif fault == 'foreign typed':
        user['sessionId'] = 'other'
    elif fault == 'wrong notice parent':
        notice['parentUuid'] = foreground['uuid']
    elif fault == 'wrong typed parent':
        user['parentUuid'] = result['uuid']
    elif fault == 'duplicate notice':
        turn.append(deepcopy(notice))
    elif fault == 'duplicate typed':
        turn.append(deepcopy(user))
    elif fault == 'duplicate enqueue':
        turn.append(deepcopy(put))
    elif fault == 'duplicate removal':
        turn.append(deepcopy(taken))
    elif fault == 'shared id':
        user['attachment']['delivery_id'] = taken['deliveryId'] = remove['deliveryId']
    elif fault == 'crossed id':
        user['attachment']['delivery_id'] = taken['deliveryId'] = remove['commandUuid']
    elif fault == 'borrow result':
        result['sourceToolAssistantUUID'] = call['uuid']
    elif fault == 'error result':
        result['message']['content'][0]['is_error'] = True
    elif fault == 'wrong call':
        result['message']['content'][0]['tool_use_id'] = 'unseen'
    elif fault == 'outside watch':
        turn[0:3] = [call, ack, turn[0]]
        foreground['parentUuid'] = 'wrapped'
    elif fault == 'wrong ack':
        ack['toolUseResult']['backgroundTaskId'] = 'other'
    elif fault == 'other watch':
        call['message']['content'][0]['input']['command'] = 'unrelated'
    elif fault == 'interposed':
        turn.insert(10, queue_row(14, 'dequeue'))
    elif fault == 'reverse enqueue':
        turn[4:6] = [queued, put]
    elif fault == 'reverse removal':
        turn[6:8] = [taken, remove]
    elif fault == 'wrong literal':
        user['attachment']['prompt'] = queued['content'] = taken['content'] = 'another input'
    elif fault == 'wrong origin':
        user['attachment']['origin'] = {'kind': 'system'}
    elif fault == 'wrong notice text':
        notice['attachment']['prompt'] = put['content'] = remove['content'] = 'another completion'
    elif fault == 'ack after enqueue':
        turn.insert(5, turn.pop(2))
    elif fault == 'unknown result':
        foreground['message']['content'][0]['input']['command'] = 'another command'
    elif fault == 'wrong version':
        user['version'] = '2.1.000'
    elif fault == 'third attachment':
        turn.insert(10, dict(notice, uuid='extra'))
    elif fault == 'reverse attachments':
        user['parentUuid'], notice['parentUuid'] = result['uuid'], user['uuid']
        turn[9:11] = [user, notice]
        turn[11]['parentUuid'] = notice['uuid']
    elif fault == 'extra result':
        turn.append(dict(result, uuid='another-result'))
    elif fault == 'extra notice':
        extra = watch.attachment(source_uuid='other', delivery_id='other-delivery')
        turn.append(dict(extra, uuid='another-notice'))
    else:
        raise AssertionError(fault)
    for case in CASES:
        assert not accepts(world, case, turn), case


def test_both_attachments_preserve_the_original_time_floor(world):
    rows = pair()
    rows[-2]['timestamp'] = moment(13.999)
    for case in CASES:
        assert not accepts(world, case, rows)


def rearm(number, parent, second):
    import json
    raw = json.dumps(watch.watch_turn()[1:3])
    for token in (watch.TASK, watch.CALL, 'watch-call', 'watch-ack'):
        raw = raw.replace(token, token + number)
    call, ack = json.loads(raw)
    call.update(parentUuid=parent, timestamp=moment(second))
    ack.update(timestamp=moment(second + 0.1))
    return call, ack


def callback():
    from .test_claude_qualification import row
    call, ack = rearm('2', 'absorbed-queue', 14.5)
    text = native._completion_text(watch.TASK + '2', watch.CALL + '2',
                                   watch.OUTPUT.replace(watch.TASK, watch.TASK + '2'), watch.DESCRIPTION)
    carrier = row('user', 18, 'carrier', 'close', promptId='notice', turnPromptId='notice',
                  promptSource='system', rowSource='recorded', turnOrigin='task_notification',
                  queueSkipAttachments=True, origin=dict(kind='task-notification', producer='session-task', runId='n'),
                  message=dict(role='user', content=text))
    restored = dict(type='task_status', taskId=watch.TASK + '3', taskType='local_bash', description=watch.DESCRIPTION,
                    status='running', deltaSummary=None, outputFilePath=watch.OUTPUT.replace(watch.TASK, watch.TASK+'3'),
                    shell=dict(kind='bash', command=native.WATCH_COMMAND, toolUseId=watch.CALL + '3'))
    return [*pair()[:-2], call, ack, response(15, 'reply', ack['uuid']), end(16, 'close', 'reply'),
            queue_row(17, 'enqueue', content=text), queue_row(17.5, 'dequeue'), carrier,
            *rearm('3', 'carrier', 19), response(20, 'answer', 'watch-ack3'), end(21, 'callback-end', 'answer'),
            row('system', 22, 'boundary', subtype='compact_boundary', compactMetadata=dict(trigger='manual')),
            row('attachment', 23, 'restoration', attachment=restored)]


def test_the_first_completion_cannot_claim_the_second_watches_dequeue(world):
    rows = callback()
    assert accepts(world, 'own-watch', rows)
    assert accepts(world, 'busy-watch', rows)
    assert accepts(world, 'queue-settlement', rows)


@pytest.mark.parametrize('fault', ['first', 'wrong arm', 'duplicate', 'intervening', 'borrowed', 'carrier',
                                   'duplicate notice', 'other turn', 'bad callback', 'no close', 'no restoration', 'wrong session'])
def test_one_unambiguous_callback_and_its_own_restoration(world, fault):
    rows = callback()
    if fault == 'first':
        rows[6]['commandUuid'] = 'wrong'
    elif fault == 'wrong arm':
        rows[11]['parentUuid'] = 'foreground'
    elif fault == 'duplicate':
        rows.insert(16, deepcopy(rows[15]))
    elif fault == 'intervening':
        rows.insert(16, queue_row(17.2, 'enqueue', content='other'))
    elif fault == 'borrowed':
        rows[16]['sessionId'] = 'other'
    elif fault == 'carrier':
        rows[17]['message']['content'] = watch.TEXT
    elif fault == 'duplicate notice':
        rows.append(dict(rows[17], uuid='extra'))
    elif fault == 'other turn':
        rows.insert(18, dict(rows[17], uuid='different', message=dict(role='user', content='another prompt')))
    elif fault == 'bad callback':
        rows[18]['parentUuid'] = 'close'
    elif fault == 'no close':
        del rows[21]
    elif fault == 'no restoration':
        rows[-1]['attachment']['status'] = 'killed'
    elif fault == 'wrong session':
        rows[-1]['sessionId'] = 'other'
    assert not accepts(world, 'own-watch', rows)


def test_the_rearm_instruction_fits_the_existing_held_composer(world):
    from .test_claude_qualification import fields
    data = fields(world, native.forms.BY_NAME['composer'])
    assert len(native.QUEUE) <= native.ClaudeHarness().box_columns(native.GEOMETRY[0])
    assert native.WATCH_COMMAND in native.QUEUE and 'once on its callback' in native.QUEUE
    assert watch.explained(world, 'composer', data) == (True, None)
