"""Synthetic result-first form of the seat's own watch notice absorbed into a running turn, on 2.1.331.

Built from the shapes of one sequence on a person's seat (row kinds, key sets, fixed values, order and equalities):
no text, id or time of any real record. The turn's foreground call is written before the enqueue; the first row after
the enqueue is that call's result; then the remove and the attachment parented to that result.
"""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import input_receipt
from quarterdeck.harness import claude, claude_background

from .test_claude_2331_watch_notice_absorption import (AT, ENQUEUED, SESSION, UNRESOLVED, WATCH_CALL, armed,
                                                       assistant, attachment, queue, record, remove, row, stamp,
                                                       tail, tool_result, watch_notice, write)


FORE = 'toolu_SyntheticFore'


def foreground(second=ENQUEUED - 2, parent='synthetic-watch-ack'):
    return assistant(second, 'synthetic-foreground', dict(type='tool_use', id=FORE, name='Bash',
                                                          input=dict(command='sleep 3')), parent=parent)


def result_first():
    """The call open at the enqueue, the enqueue, the call's result, its metadata, the remove and the attachment."""
    call = foreground()
    result = tool_result(ENQUEUED + 139, 'synthetic-fore-result', FORE, call['uuid'])
    return [call, queue(ENQUEUED, 'enqueue', content=watch_notice()), result,
            dict(type='data-flow-records', v=1, sessionId=SESSION, records=[]),
            remove(ENQUEUED + 139.1), attachment(result['uuid'])]


def after():
    """The rows the native writer files after the attachment, then the turn's answer and its timed end."""
    edited = row('attachment', ENQUEUED + 139.2, uuid='synthetic-edited', parentUuid='synthetic-queued-attachment',
                 attachment=dict(type='edited_text_file'))
    return [edited] + tail()


def held(path):
    reader = claude._Reader(path)
    state = reader.state()
    assert all(task.terminal != 'completed' for task in reader.background.task_states())
    assert state.pending_tools is None
    return state


def test_a_watch_notice_absorbed_right_after_its_calls_result_settles_its_watch(tmp_path):
    rows = armed() + result_first() + after()
    path = record(tmp_path, rows)
    reader = claude._Reader(path)
    state = reader.state()
    assert [(task.call, task.phase, task.terminal) for task in reader.background.task_states()] == [
        (WATCH_CALL, 'ended', 'completed')]
    assert state.queue_error is None and state.pending_tools == () and state.turn_open is False
    assert state.queued == state.consumed == state.active_tools == ()
    inputs = claude.inputs(path)
    assert [item.text for item in inputs] == ['Arm the watch and work.'] and not inputs.skipped
    assert input_receipt.confirmed(claude.ClaudeHarness(), path, watch_notice(), AT) is None
    cold_state, cold_turns = claude.read(record(tmp_path / 'cold', rows))
    warm_state, warm_turns = claude.read(path)
    assert replace(warm_state, last_write=cold_state.last_write) == cold_state and warm_turns == cold_turns
    assert claude.inputs(path) == claude.inputs(record(tmp_path / 'cold2', rows))


def test_the_result_first_hold_lasts_until_the_attachment_line_is_complete(tmp_path):
    rows = result_first()
    path = record(tmp_path, armed() + rows[:1])
    assert claude.state(path).queue_error is None
    for entry in rows[1:-1]:
        write(path, [entry], 'a')
        state = claude.state(path)
        assert state.queue_error == UNRESOLVED and state.pending_tools is None
        assert claude.inputs(path).skipped
    with path.open('a') as stream:
        stream.write(json.dumps(rows[-1]))
    assert claude.state(path).queue_error == UNRESOLVED
    with path.open('a') as stream:
        stream.write('\n')
    state = claude.state(path)
    assert state.queue_error is None and state.turn_open is True and state.pending_tools == ()
    assert not claude.inputs(path).skipped


def near_miss(fault):
    rows = armed() + result_first()
    call = next(r for r in rows if r.get('uuid') == 'synthetic-foreground')
    enqueue = next(r for r in rows if r.get('operation') == 'enqueue')
    result = next(r for r in rows if r.get('uuid') == 'synthetic-fore-result')
    removal = next(r for r in rows if r.get('operation') == 'remove')
    last = rows[-1]
    if fault == 'call-after-enqueue':  # the result's call is written after the enqueue, behind the result
        rows.remove(call)
        rows.insert(rows.index(result) + 1, dict(call, timestamp=stamp(ENQUEUED + 1)))
    elif fault == 'call-of-another-prompt':  # a typed prompt came between the call and the enqueue
        rows.insert(rows.index(enqueue), row('user', ENQUEUED - 1, uuid='synthetic-next-prompt',
                                             origin=dict(kind='human'),
                                             message=dict(role='user', content='Next request.')))
    elif fault == 'call-before-turn-end':
        rows.insert(rows.index(enqueue), row('system', ENQUEUED - 1, subtype='turn_duration',
                                             uuid='synthetic-old-end', durationMs=1000))
    elif fault == 'call-already-closed':
        rows.insert(rows.index(enqueue), tool_result(ENQUEUED - 1, 'synthetic-earlier-result', FORE, call['uuid']))
    elif fault == 'result-of-unopened-call':
        result['message']['content'][0]['tool_use_id'] = 'toolu_SyntheticUnopened'
    elif fault == 'result-unlinked':
        result['sourceToolAssistantUUID'] = 'synthetic-other-row'
    elif fault == 'result-source-not-text':
        result['sourceToolAssistantUUID'] = [call['uuid']]
    elif fault == 'sidechain-result':
        result['isSidechain'] = True
    elif fault == 'foreign-session-result':
        result['sessionId'] = 'foreign-session'
    elif fault == 'typed-prompt-first':
        rows.insert(rows.index(result), row('user', ENQUEUED + 1, uuid='synthetic-typed-first',
                                            origin=dict(kind='human'),
                                            message=dict(role='user', content='Another request.')))
    elif fault == 'result-second-after-deferred-tools':
        rows.insert(rows.index(result), row('attachment', ENQUEUED + 1, uuid='synthetic-deferred',
                                            parentUuid=call['uuid'], attachment=dict(type='deferred_tools_record')))
    elif fault == 'result-second-after-file-history':
        rows.insert(rows.index(result), dict(type='file-history-delta', sessionId=SESSION))
    elif fault == 'dequeued-notice':
        rows.insert(rows.index(result), queue(ENQUEUED + 1, 'dequeue'))
    elif fault == 'other-remove-reason':
        removal['reason'] = 'delivered_to_agent'
    elif fault == 'attachment-2ms-early':
        early = stamp(ENQUEUED - .002)
        last['timestamp'] = last['attachment']['timestamp'] = early
    elif fault == 'attachment-other-parent':
        last['parentUuid'] = 'synthetic-foreground'
    elif fault == 'no-attachment':
        rows.pop()
    elif fault == 'no-remove':
        rows.remove(removal)
    else:
        raise AssertionError(fault)
    return rows


NEAR_MISSES = ['call-after-enqueue', 'call-of-another-prompt', 'call-before-turn-end', 'call-already-closed',
               'result-of-unopened-call', 'result-unlinked', 'result-source-not-text', 'sidechain-result',
               'foreign-session-result',
               'typed-prompt-first', 'result-second-after-deferred-tools', 'result-second-after-file-history',
               'dequeued-notice', 'other-remove-reason', 'attachment-2ms-early', 'attachment-other-parent',
               'no-attachment', 'no-remove']


@pytest.mark.parametrize('fault', NEAR_MISSES)
def test_a_near_miss_of_the_result_first_form_stays_held(tmp_path, fault):
    rows = near_miss(fault) + after()
    path = record(tmp_path, rows)
    state = held(path)
    assert state.queue_error is not None or state.queued
    cold = claude.state(record(tmp_path / 'cold', rows))
    assert replace(claude.state(path), last_write=cold.last_write) == cold


OTHER = 'toolu_SyntheticOther'


def two_calls(layout, first, *, other_closed=False):
    """Two calls of the turn, in one calling row or across two; either result first after the enqueue. With
    other_closed, the other call's result is written before the enqueue, so one call alone is open at it."""
    rows = armed() + result_first()
    call = next(r for r in rows if r.get('uuid') == 'synthetic-foreground')
    block = dict(type='tool_use', id=OTHER, name='Read', input=dict(file_path='/synthetic/file'))
    if layout == 'one-row':
        call['message']['content'].append(block)
        source = call['uuid']
    else:  # the program writes a turn's parallel calls one row each, each row parented to the one before
        second = assistant(ENQUEUED - 1.5, 'synthetic-second-call', block, parent=call['uuid'])
        rows.insert(rows.index(call) + 1, second)
        source = second['uuid']
    enqueue = next(r for r in rows if r.get('operation') == 'enqueue')
    if other_closed:
        rows.insert(rows.index(enqueue), tool_result(ENQUEUED - 1, 'synthetic-other-result', OTHER, source))
    if first == 'other':  # the other call's result is the first row after the enqueue, and the attachment's parent
        index = next(i for i, r in enumerate(rows) if r.get('uuid') == 'synthetic-fore-result')
        rows[index] = tool_result(ENQUEUED + 139, 'synthetic-fore-result', OTHER, source)
    return rows


@pytest.mark.parametrize('layout', ['one-row', 'across-rows'])
@pytest.mark.parametrize('first', ['fore', 'other'])
def test_with_two_calls_open_at_the_enqueue_either_result_first_stays_held(tmp_path, layout, first):
    rows = two_calls(layout, first) + after()
    path = record(tmp_path, rows)
    state = held(path)
    assert state.queue_error is not None or state.queued
    cold = claude.state(record(tmp_path / 'cold', rows))
    assert replace(claude.state(path), last_write=cold.last_write) == cold


def test_one_call_left_open_in_its_row_after_the_other_closed_still_opens(tmp_path):
    rows = two_calls('one-row', 'fore', other_closed=True) + after()
    path = record(tmp_path, rows)
    reader = claude._Reader(path)
    state = reader.state()
    assert [(task.call, task.phase, task.terminal) for task in reader.background.task_states()] == [
        (WATCH_CALL, 'ended', 'completed')]
    assert state.queue_error is None and state.pending_tools == () and state.turn_open is False
    cold_state, _ = claude.read(record(tmp_path / 'cold', rows))
    assert replace(state, last_write=cold_state.last_write) == cold_state


def test_one_call_left_open_in_an_earlier_calling_row_stays_held(tmp_path):
    # One call alone is open at the enqueue, but not in the last calling row before it: the absorption's own rule,
    # that the result closes a call of that row or of the turn since, is unchanged and holds it.
    rows = two_calls('across-rows', 'fore', other_closed=True) + after()
    path = record(tmp_path, rows)
    state = held(path)
    assert state.queue_error is not None or state.queued


def test_a_two_millisecond_lead_is_beyond_the_measured_one(tmp_path):
    rows = armed() + result_first() + after()
    last = next(r for r in rows if r.get('uuid') == 'synthetic-queued-attachment')
    last['timestamp'] = last['attachment']['timestamp'] = stamp(ENQUEUED - .001)
    assert claude.state(record(tmp_path, rows)).queue_error is None
    assert claude_background.LATE_ATTACHMENT_LEAD == timedelta(milliseconds=1)


def test_a_monitor_notice_never_opens_the_result_first_form(tmp_path):
    # A Monitor event is pending only after a timed end, so no call is open; even with a result first, it never opens.
    from .test_claude_2331_background import monitor_payload, queue as monitor_queue
    from .test_claude_monitor_callback import launch, monitor_start, seat_record, stamp as monitor_stamp
    start = monitor_start()
    text = monitor_payload()
    ack = next(r for r in start if r.get('uuid') == 'synthetic-monitor-ack')
    rows = start + [monitor_queue(7, 'enqueue', content=text),
                    dict(ack, uuid='synthetic-late-result', timestamp=monitor_stamp(8)),
                    monitor_queue(8.1, 'remove', content=text, reason='absorbed_mid_turn',
                                  commandUuid='synthetic-command', deliveryId='synthetic-delivery')]
    path = seat_record(tmp_path, rows)
    launch(path, -1)
    reader = claude._Reader(path)
    state = reader.state()
    assert state.queue_error is not None and state.pending_tools is None
    assert all(task.terminal != 'completed' for task in reader.background.task_states())
