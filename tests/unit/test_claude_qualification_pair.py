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
    if name == 'queue-settlement':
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
