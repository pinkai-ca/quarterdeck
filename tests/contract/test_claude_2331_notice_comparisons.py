"""The 2.1.331 background notice comparisons, read as the native records read (see fixtures/claude/2.1.331/README.md).

Each arm is a record prefix with the launch that was current when it ended. The controls and the settled comparisons
read known. The three forms no reader yet proves stay held, by the same fixed causes, in the state and receipt readers.
"""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from quarterdeck import trusted_files
from quarterdeck.harness import claude

FIXTURES = Path(__file__).parents[1] / 'fixtures' / 'claude' / '2.1.331'
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FIRST, SECOND = 290.570915, 324.026196  # the resumed launches of notice-forms-and-resume.jsonl, in seconds

ARMS = [
    ('notice-queued-input-ahead', 71, (0,), ()),
    ('notice-queued-input-ahead', 120, (0,), ('intervening-turn',)),
    ('notice-interrupt-moved', 96, (0,), ()),
    ('notice-interrupt-moved', 132, (0,), ('dequeued-bash-owner-unproved', 'queue-disposition-unproved')),
    *[('notice-forms-and-resume', end, (0,), ()) for end in (128, 168, 203, 241, 276, 310, 340, 381)],
    ('notice-forms-and-resume', 460, (0, FIRST), ()),
    ('notice-forms-and-resume', 494, (0, FIRST, SECOND), ('carrier-unsettled',)),
]


def rows(name, end=None):
    return [json.loads(line) for line in (FIXTURES / f'{name}.jsonl').read_text().splitlines()[:end]]


def saved(tmp_path, name, end, launches):
    """The record prefix beside its launch: the newest of LAUNCHES, with every earlier one in its history."""
    prefix = rows(name, end)
    session = next(row['sessionId'] for row in prefix if 'sessionId' in row)
    runtime = tmp_path / 'runtime'
    record = runtime / 'seats' / 'synthetic-seat' / 'home' / 'projects' / 'synthetic' / f'{session}.jsonl'
    record.parent.mkdir(parents=True)
    record.write_text(''.join(json.dumps(row) + '\n' for row in prefix))
    trusted = runtime / 'trusted' / 'synthetic-seat'
    trusted.mkdir(parents=True)
    history = [dict(record=str(record), at=(START + timedelta(seconds=second)).isoformat(), harness='claude',
                    pool='synthetic-pool') for second in launches]
    launch = dict(history[-1], version='2.1.331', resume=session if len(launches) > 1 else None, pane='%17', pid=1234)
    (trusted / trusted_files.RECORD).write_text(str(record) + '\n')
    (trusted / trusted_files.LAUNCH).write_text(json.dumps(launch))
    (trusted / trusted_files.LAUNCHES).write_text(''.join(json.dumps(entry) + '\n' for entry in history))
    return record


@pytest.mark.parametrize(('name', 'end', 'launches', 'held'), ARMS,
                         ids=[f'{name}-{end}' for name, end, _, _ in ARMS])
def test_each_native_arm_reads_as_measured_in_both_readers(tmp_path, name, end, launches, held):
    record = saved(tmp_path, name, end, launches)
    assert claude.monitor_launch_scope(record) is not None, 'each arm is read with its own joined launch'
    state = claude.state(record)
    assert state.turn_open is False
    holds = '; '.join(getattr(state, 'queue_holds', None) or ())
    assert state.queue_error == ('task notification queue unresolved' if held else None), holds
    assert all(cause in holds for cause in held), holds
    inputs = claude.inputs(record)
    assert bool(inputs.diagnostics().get('queue_holds')) is bool(held), 'the receipt reader agrees'
    assert claude.state(record) == state, 'a cached reading agrees with the first'


def test_the_queued_input_ahead_was_taken_by_the_one_dequeue_and_the_notice_by_its_own_remove():
    arm = rows('notice-queued-input-ahead')[71:120]
    queue = [row for row in arm if row['type'] == 'queue-operation']
    assert [row['operation'] for row in queue] == ['enqueue', 'enqueue', 'dequeue', 'remove']
    ordinary, notice, _, remove = queue
    assert notice['content'].startswith('<task-notification>') and not ordinary['content'].startswith('<')
    prompt = next(row for row in arm if row['type'] == 'user' and row.get('promptSource') == 'queued')
    assert prompt['message']['content'] == ordinary['content'] and prompt['origin'] == {'kind': 'human'}
    attachment = next(row['attachment'] for row in arm if row['type'] == 'attachment'
                      and row['attachment'].get('type') == 'queued_command')
    assert remove['reason'] == 'absorbed_mid_turn' and remove['content'] == notice['content']
    assert (attachment['source_uuid'], attachment['delivery_id']) == (remove['commandUuid'], remove['deliveryId'])


def test_a_notice_can_be_written_before_its_own_call_and_acknowledgement():
    arm = rows('notice-forms-and-resume')[340:381]
    first = next(index for index, row in enumerate(arm) if row['type'] == 'queue-operation')
    task = arm[first]['content'].split('<task-id>')[1].split('<')[0]
    ack = next(index for index, row in enumerate(arm)
               if row.get('toolUseResult', {}).get('backgroundTaskId') == task)
    assert first < ack and arm[first]['timestamp'] > arm[ack]['timestamp']


def test_the_dying_launch_writes_its_killed_notice_and_the_resumed_one_a_transcript_only_stop():
    arm = rows('notice-forms-and-resume')[460:494]
    queue = [row for row in arm if row['type'] == 'queue-operation']
    assert [row['operation'] for row in queue] == ['enqueue', 'dequeue', 'enqueue', 'dequeue']
    assert '<status>killed</status>' in queue[0]['content'] and '<status>stopped</status>' in queue[2]['content']
    stopped = arm[-1]
    assert stopped['queueTranscriptOnly'] is True and stopped['message']['content'] == queue[2]['content']
    assert (stopped['promptSource'], stopped['rowSource']) == ('system', 'harness')
