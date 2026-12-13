"""The release check's turn chains meet the reader's measured absorption of a watch completion: 2.1.331 dates the
queued_command attachment at its enqueue or 1 ms before it, so it precedes the tool result it is parented to. The
chain takes that one attachment by its own enqueue time, and only where its enqueue and its absorbed_mid_turn
removal are each bound, uniquely and in order, in the same turn and session, with the same text and ids. Every
other row keeps its parent's time as its bound, and so does the row after the attachment.

The real wrapped_chain and the real case readers, end to end on generated records: no program, seat or network.
"""
from __future__ import annotations

import json
from datetime import timedelta
from hashlib import sha256

import pytest

from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_background
from quarterdeck.harness import claude_qualification_evidence as native
from tests.unit.test_claude_qualification import (  # noqa: F401  (world is a fixture)
    SESSION, foreground_end, foreground_start, jsonl, launch, moment, old_rows, queue_row, response, root, row, end,
    world, wrapped_root)

TASK, CALL, OUTPUT, DESCRIPTION = 'synthwatch', 'toolu_SynthWatch', '/synthetic/synthwatch.output', 'Synthetic watch'
TEXT = native._completion_text(TASK, CALL, OUTPUT, DESCRIPTION)
COMMAND, DELIVERY = 'synthcommand', 'synthdelivery'


def watch_turn():
    """A candidate turn before the wrapped input that arms the inbox watch, acknowledged at its start."""
    call = response(10.3, 'watch-call', 'arm', stop_reason='tool_use', content=[
        {'type': 'tool_use', 'id': CALL, 'name': 'Bash',
         'input': {'command': native.WATCH_COMMAND, 'description': DESCRIPTION, 'run_in_background': True}}])
    ack = row('user', 10.4, 'watch-ack', 'watch-call', promptId='arm-prompt', sourceToolAssistantUUID='watch-call',
              message={'role': 'user', 'content': [
                  {'type': 'tool_result', 'tool_use_id': CALL, 'is_error': False,
                   'content': f'Command running in background with ID: {TASK}. Output is being written to: '
                              f'{OUTPUT}. {claude_background.BASH_ACK_GUIDANCE}'}]},
              toolUseResult={'backgroundTaskId': TASK, 'stdout': '', 'stderr': '', 'interrupted': False,
                             'isImage': False, 'noOutputExpected': False})
    return [root(10.2, 'arm', 'Arm the watch.', 'old-end'), call, ack, response(10.5, 'arm-reply', 'watch-ack'),
            end(10.6, 'arm-end', 'arm-reply')]


def attachment(second=12.5, **changes):
    value = dict(type='queued_command', prompt=TEXT, source_uuid=COMMAND, delivery_id=DELIVERY,
                 commandMode='task-notification', origin={'kind': 'task-notification', 'producer': 'session-task'},
                 rowSource='recorded', runId='synthrun', timestamp=moment(second))
    return row('attachment', second, 'absorbedattachment', 'foreground-result', dataFlowOn=True,
               attachment=value | changes)


def wrapped_turn(*, enqueue=12.5, removal=14.1, attached=None, reply=15):
    """The wrapped input's turn as 2.1.331 writes the absorption: the completion enqueued while the foreground Bash
    runs, removed absorbed_mid_turn after its result, and attached under that result at the enqueue's time."""
    return [wrapped_root(), foreground_start(), queue_row(enqueue, 'enqueue', content=TEXT), foreground_end(),
            queue_row(removal, 'remove', content=TEXT, reason='absorbed_mid_turn', commandUuid=COMMAND,
                      deliveryId=DELIVERY),
            attached if attached is not None else attachment(enqueue),
            response(reply, 'wrapped-reply', 'absorbedattachment'), end(16, 'wrapped-end', 'wrapped-reply')]


def data_for(world, turn, *, prefix_rows=None):
    prefix = (old_rows() + watch_turn()) if prefix_rows is None else prefix_rows
    raw = jsonl(prefix).encode()
    return dict(launch=launch(world, False), session=SESSION, record=jsonl(prefix + turn),
                submission=dict(length=len(raw), sha256=sha256(raw).hexdigest()))


def chain_of(world, turn, **options):
    data = data_for(world, turn, **options)
    return native.wrapped_chain(native.decode_record(data['record']), data, data['launch'])


def explained(world, name, data):
    case = forms.BY_NAME[name]
    artifact = forms.Artifact(world.candidate.version, world.candidate.sha256)
    raw = forms.canonical(data)
    return native.matches(case, artifact, raw), native.explain(case, artifact, raw)[0]


def test_the_real_wrapped_chain_takes_the_measured_absorbed_attachment(world):
    chain = chain_of(world, wrapped_turn())
    assert [item.get('uuid') for item in chain] == [
        'wrapped', 'foreground', 'foreground-result', 'absorbedattachment', 'wrapped-reply', 'wrapped-end']


@pytest.mark.parametrize('name', ['root-turn', 'bash-timed', 'busy-watch'])
def test_each_wrapped_case_passes_end_to_end_on_the_measured_absorption(world, name):
    assert explained(world, name, data_for(world, wrapped_turn())) == (True, None)


def test_the_attachment_may_be_dated_one_ms_before_its_enqueue_and_no_more(world):
    early = attachment(12.499)
    assert len(chain_of(world, wrapped_turn(attached=early))) == 6
    earlier = attachment(12.498)
    assert chain_of(world, wrapped_turn(attached=earlier)) == []


@pytest.mark.parametrize('broken', [
    'no-removal', 'no-enqueue', 'two-enqueues', 'two-removals', 'removal-before-enqueue', 'removal-same-time',
    'enqueue-before-turn', 'other-session-enqueue', 'other-session-removal', 'command-mismatch', 'delivery-mismatch',
    'text-mismatch', 'removal-text-mismatch', 'after-enqueue', 'unmeasured-keys', 'top-row-source', 'not-data-flow',
    'other-mode', 'other-origin', 'inner-time-differs', 'duplicate-attachment', 'reason-differs',
])
def test_every_other_binding_keeps_the_parents_time_and_refuses(world, broken):
    turn = wrapped_turn()
    enqueue, removal, attached = 2, 4, 5
    if broken == 'no-removal':
        del turn[removal]
    elif broken == 'no-enqueue':
        del turn[enqueue]
    elif broken == 'two-enqueues':
        turn.insert(enqueue + 1, queue_row(12.6, 'enqueue', content=TEXT))
    elif broken == 'two-removals':
        turn.insert(removal + 1, dict(turn[removal], timestamp=moment(14.2)))
    elif broken == 'removal-before-enqueue':
        turn[enqueue], turn[removal] = (dict(turn[removal], timestamp=moment(12.4)),
                                        dict(turn[enqueue], timestamp=moment(12.5)))
    elif broken == 'removal-same-time':
        turn[removal] = dict(turn[removal], timestamp=moment(12.5))
    elif broken == 'enqueue-before-turn':
        moved = turn.pop(enqueue)
        turn.insert(0, dict(moved, timestamp=moment(10.9)))
        turn[attached] = attachment(10.9)
    elif broken == 'other-session-enqueue':
        turn[enqueue] = dict(turn[enqueue], sessionId='another-session')
    elif broken == 'other-session-removal':
        turn[removal] = dict(turn[removal], sessionId='another-session')
    elif broken == 'command-mismatch':
        turn[attached] = attachment(source_uuid='othercommand')
    elif broken == 'delivery-mismatch':
        turn[attached] = attachment(delivery_id='otherdelivery')
    elif broken == 'text-mismatch':
        turn[attached] = attachment(prompt=TEXT + ' ')
    elif broken == 'removal-text-mismatch':
        turn[removal] = dict(turn[removal], content=TEXT + ' ')
    elif broken == 'after-enqueue':
        turn[attached] = attachment(12.6)  # after the enqueue: not the measured time, and still before its parent
    elif broken == 'unmeasured-keys':
        value = dict(attachment()['attachment'], isMeta=False)
        del value['runId']
        turn[attached] = dict(attachment(), attachment=value)
    elif broken == 'top-row-source':
        turn[attached] = dict(attachment(), rowSource='recorded')
    elif broken == 'not-data-flow':
        turn[attached] = dict(attachment(), dataFlowOn=False)
    elif broken == 'other-mode':
        turn[attached] = attachment(commandMode='prompt')
    elif broken == 'other-origin':
        turn[attached] = attachment(origin={'kind': 'human'})
    elif broken == 'inner-time-differs':
        turn[attached] = dict(attachment(), attachment=dict(attachment()['attachment'], timestamp=moment(12.4)))
    elif broken == 'duplicate-attachment':
        turn.insert(len(turn), dict(attachment(), uuid='secondattachment', parentUuid='wrapped-end'))
    elif broken == 'reason-differs':
        turn[removal] = dict(turn[removal], reason='cancelled')
    assert chain_of(world, turn) == []
    # A row of another session is refused before any chain, by the record's own identity check.
    expected = 'record identity' if broken.startswith('other-session') else 'wrapped chain'
    assert explained(world, 'root-turn', data_for(world, turn)) == (False, expected)


def test_the_row_after_the_attachment_keeps_its_parents_bound(world):
    """The reply under the early attachment may not be dated back to the attachment's time: its bound is still the
    foreground result's."""
    assert chain_of(world, wrapped_turn(reply=13)) == []
    assert len(chain_of(world, wrapped_turn(reply=14))) == 6


def test_an_ordinary_row_before_its_parent_is_still_refused(world):
    turn = [wrapped_root(), foreground_start(), dict(foreground_end(), timestamp=moment(11.5)),
            response(15, 'wrapped-reply', 'foreground-result'), end(16, 'wrapped-end', 'wrapped-reply')]
    assert chain_of(world, turn) == []
    turn[2] = foreground_end()
    assert len(chain_of(world, turn)) == 5


def test_the_absorption_before_the_boundary_is_not_this_turns(world):
    """An enqueue and removal in the saved prefix bind nothing in the wrapped turn."""
    prefix = old_rows() + watch_turn() + [queue_row(10.7, 'enqueue', content=TEXT),
                                          queue_row(10.8, 'remove', content=TEXT, reason='absorbed_mid_turn',
                                                    commandUuid=COMMAND, deliveryId=DELIVERY)]
    turn = [row for row in wrapped_turn() if row.get('type') != 'queue-operation']
    turn[3] = attachment(10.7)
    assert chain_of(world, turn, prefix_rows=prefix) == []


# The scope of the exception: only an attachment that would otherwise fail its bound, only in the wrapped chain,
# and only for the completion of a watch this launch armed and acknowledged before its enqueue.

def test_a_later_attachment_is_ordinary_and_its_reply_keeps_both_times(world):
    """Parent 14, enqueue and attachment 14.1, removal 14.2: the attachment is not early, so it takes no exception,
    and a reply dated 14.05 precedes its own parent."""
    turn = [wrapped_root(), foreground_start(), foreground_end(), queue_row(14.1, 'enqueue', content=TEXT),
            queue_row(14.2, 'remove', content=TEXT, reason='absorbed_mid_turn', commandUuid=COMMAND,
                      deliveryId=DELIVERY),
            attachment(14.1), response(14.05, 'wrapped-reply', 'absorbedattachment'),
            end(16, 'wrapped-end', 'wrapped-reply')]
    assert chain_of(world, turn) == []
    turn[6] = response(14.1, 'wrapped-reply', 'absorbedattachment')
    assert len(chain_of(world, turn)) == 6, 'the same later attachment with a reply at its own time is ordinary'


def test_the_reply_after_an_early_attachment_respects_both_times(world):
    assert chain_of(world, wrapped_turn(reply=13.9)) == []  # after the attachment, before its parent
    assert len(chain_of(world, wrapped_turn(reply=14))) == 6


def test_a_chain_that_is_not_the_wrapped_input_takes_no_exception(world):
    rows = native.decode_record(data_for(world, [root(11, 'wrapped', native.QUEUE, 'old-end'),
                                                 *wrapped_turn()[1:]])['record'])
    assert native._chain(rows, launch(world, False), SESSION, native.QUEUE) == []


def test_a_completion_of_no_watch_this_launch_armed_takes_no_exception(world):
    other = native._completion_text('othertask', 'toolu_Other', '/synthetic/other.output', DESCRIPTION)
    turn = wrapped_turn()
    turn[2] = dict(turn[2], content=other)
    turn[4] = dict(turn[4], content=other)
    turn[5] = attachment(prompt=other)
    assert chain_of(world, turn) == []


def test_without_the_watchs_acknowledgement_no_exception_is_taken(world):
    assert chain_of(world, wrapped_turn(), prefix_rows=old_rows()) == []
    unacknowledged = [item for item in watch_turn() if item.get('uuid') != 'watch-ack']
    assert chain_of(world, wrapped_turn(), prefix_rows=old_rows() + unacknowledged) == []


def test_an_attachment_naming_the_same_ids_in_the_saved_prefix_conflicts(world):
    earlier = dict(attachment(10.7), uuid='prefixattachment', parentUuid='arm-end')
    assert chain_of(world, wrapped_turn(), prefix_rows=old_rows() + watch_turn() + [earlier]) == []
