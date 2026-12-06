"""An owned Bash notice absorbed in one batch with an ordinary queued input, measured three times on 2.1.331.

The input is queued earlier in the running turn. Both are removed absorbed_mid_turn at one instant, the input's
remove written just before the notice's; the result of the call open at the enqueue follows, then the input's
queued_command attachment on that result, then the notice's on the input's. Generated rows in that shape only; the
input keeps its own settlement through the ordinary reader, and everything else stays held.
"""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck.harness import claude
from tests.contract.test_claude_2331_background import (
    AT, SHELL_CALL, fixture, native_end, notice_text, queue, remove_first_bash_transcript, write)
from tests.contract.test_claude_monitor_callback import launch, seat_record

INPUT = 'Synthetic follow-up typed while the turn worked.'


def batch(lead=-1):
    """(prefix, body, tail): the witnessed batch, the notice's attachment `lead` ms from its enqueue."""
    prefix, (enqueue, removal, result, attachment), tail = remove_first_bash_transcript(foreground_started=True)
    queued_at = AT + timedelta(seconds=4.9)
    typed = queue(4.9, 'enqueue', content=INPUT)
    input_removal = queue(7, 'remove', content=INPUT, reason='absorbed_mid_turn', commandUuid='synthetic-input-command',
                          deliveryId='synthetic-input-delivery')
    assert input_removal['timestamp'] == removal['timestamp']
    stamp = (queued_at - timedelta(milliseconds=4)).isoformat()
    input_attachment = deepcopy(attachment)
    del input_attachment['renderedInHumanTurn']
    input_attachment.update(uuid='synthetic-input-attachment', parentUuid=result['uuid'], timestamp=stamp,
                            rendered=[dict(content='Synthetic rendering of the follow-up.')],
                            attachment=dict(type='queued_command', prompt=INPUT,
                                            source_uuid='synthetic-input-command',
                                            delivery_id='synthetic-input-delivery', commandMode='prompt',
                                            humanTurn=True, origin=dict(kind='human'), timestamp=stamp))
    notice_stamp = (AT + timedelta(seconds=5, milliseconds=lead)).isoformat()
    attachment['timestamp'] = attachment['attachment']['timestamp'] = notice_stamp
    attachment['parentUuid'] = input_attachment['uuid']
    return prefix + [typed], [enqueue, input_removal, removal, result, input_attachment, attachment], tail


def readings(tmp_path, rows):
    record = fixture(tmp_path, rows)
    warm, turns = claude.read(record)
    cold, cold_turns = claude.read(fixture(tmp_path / 'cold', rows))
    assert replace(warm, last_write=cold.last_write) == cold and turns == cold_turns
    return record, warm, claude._Reader(record).background.tasks[SHELL_CALL]


@pytest.mark.parametrize('lead', [-1, 0], ids=['one-ms-lead', 'same-instant'])
def test_a_notice_absorbed_with_a_queued_input_settles_as_measured(tmp_path, lead):
    prefix, body, tail = batch(lead)
    record = fixture(tmp_path / 'warm', prefix)
    for entry in body[:-1]:
        write(record, [entry], 'a')
        assert claude.state(record).queue_error == 'task notification queue unresolved'
    write(record, [body[-1]], 'a')
    settled = claude.state(record)
    assert settled.queue_error is None and settled.pending_tools == () and settled.turn_open
    assert INPUT not in settled.queued
    write(record, tail, 'a')
    _, state, task = readings(tmp_path, prefix + body + tail)
    assert state.queue_error is None and state.turn_open is False and task.terminal == 'completed'
    assert state.pending_tools == () and INPUT not in state.queued
    assert not claude.inputs(record).skipped


def another_notice(rows):
    text = notice_text('bash', task='other-task', call='other-call')
    rows.insert(1, queue(5.5, 'enqueue', content=text))
    rows.insert(3, queue(7, 'remove', content=text, reason='absorbed_mid_turn', commandUuid='other-command',
                         deliveryId='other-delivery'))


def another_input(rows):
    rows.insert(1, queue(4.95, 'enqueue', content='Another follow-up.'))
    rows.insert(2, queue(7, 'remove', content='Another follow-up.', reason='absorbed_mid_turn',
                         commandUuid='another-input-command', deliveryId='another-input-delivery'))


@pytest.mark.parametrize('case', [
    'notice-remove-first', 'other-instant', 'row-between-removes', 'notice-attachment-first', 'input-other-parent',
    'notice-on-result', 'second-notice', 'second-input', 'input-never-queued', 'input-not-human',
    'input-other-ids', 'input-queued-after-notice',
])
def test_a_batch_outside_the_measured_shape_stays_held(tmp_path, case):
    prefix, body, tail = batch()
    enqueue, input_removal, removal, result, input_attachment, attachment = body
    if case == 'notice-remove-first':
        body[1:3] = [removal, input_removal]
    elif case == 'other-instant':
        input_removal['timestamp'] = (AT + timedelta(seconds=6.9)).isoformat()
    elif case == 'row-between-removes':
        body.insert(2, json.loads(json.dumps(prefix[-2])) | {'uuid': 'synthetic-between'})
    elif case == 'notice-attachment-first':
        body[4:6] = [attachment, input_attachment]
    elif case == 'input-other-parent':
        input_attachment['parentUuid'] = prefix[-2]['uuid']
    elif case == 'notice-on-result':
        attachment['parentUuid'] = result['uuid']
    elif case == 'second-notice':
        another_notice(body)
    elif case == 'second-input':
        another_input(body)
    elif case == 'input-never-queued':
        prefix.pop()
    elif case == 'input-not-human':
        del input_attachment['attachment']['humanTurn']
    elif case == 'input-other-ids':
        input_attachment['attachment']['delivery_id'] = 'another-delivery'
    elif case == 'input-queued-after-notice':
        typed = prefix.pop()
        typed['timestamp'] = (AT + timedelta(seconds=5.5)).isoformat()
        body.insert(1, typed)
    record = fixture(tmp_path, prefix + body + tail)
    state = claude.state(record)
    assert state.queue_error == 'task notification queue unresolved'
    assert claude._Reader(record).background.tasks[SHELL_CALL].terminal is None


def test_the_single_notice_remove_first_form_is_unchanged(tmp_path):
    prefix, body, tail = remove_first_bash_transcript(foreground_started=True)
    _, state, task = readings(tmp_path, prefix + body + tail)
    assert state.queue_error is None and task.terminal == 'completed'


def unowned(prefix):
    """The notice's acknowledgement names another output: the queue cannot own it and holds it by name."""
    tool_result = prefix[2]['message']['content'][0]
    tool_result['content'] = tool_result['content'].replace('/synthetic/shell.output', '/synthetic/other.output')


@pytest.mark.parametrize('instant', ['same', 'other'])
def test_the_ledger_discharges_an_unowned_notice_through_the_inputs_attachment(tmp_path, instant):
    # The per-enqueue ledger proves the notice's own consumption, its attachment parented on the input's, while
    # the task it names stays unknown. Removed at another instant, the chain proves nothing and the hold stays.
    prefix, body, tail = batch()
    unowned(prefix)
    if instant == 'other':
        body[1]['timestamp'] = (AT + timedelta(seconds=6.9)).isoformat()
    # The turn goes on from the notice's attachment to its own linked, dated end, as a real turn does.
    reply = deepcopy(prefix[-3]) | dict(uuid='synthetic-reply', parentUuid=body[-1]['uuid'],
                                         timestamp=(AT + timedelta(seconds=7.5)).isoformat())
    tail = [reply, native_end(8, 'synthetic-end', reply['uuid'])]
    record = seat_record(tmp_path, prefix + body + tail)
    launch(record, -1)  # the saved launch the ledger's proof must lie within
    state = claude.state(record)
    assert claude._Reader(record).background.tasks[SHELL_CALL].terminal is None
    assert state.pending_tools is None  # the task it names stays unknown either way
    if instant == 'same':
        assert state.queue_error is None and INPUT not in state.queued
    else:
        assert state.queue_error == 'task notification queue unresolved'
