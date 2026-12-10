"""The 2.1.331 background notice comparisons, read as the native records read (see fixtures/claude/2.1.331/README.md).

Each arm is a record prefix with the launch that was current when it ended. Every arm reads known in the state and
receipt readers. Each piece of evidence that settles one of the three newly measured forms is then undone, one at a
time, and the form is held again by the cause it had before it was measured.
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
HELD = 'task notification queue unresolved'
QUEUED, MOVED, RESUMED = 'notice-queued-input-ahead', 'notice-interrupt-moved', 'notice-forms-and-resume'

ARMS = [
    (QUEUED, 71, (0,)), (QUEUED, 120, (0,)),
    (MOVED, 96, (0,)), (MOVED, 132, (0,)),
    *[(RESUMED, end, (0,)) for end in (128, 168, 203, 241, 276, 310, 340, 381)],
    (RESUMED, 460, (0, FIRST)), (RESUMED, 494, (0, FIRST, SECOND)),
]


def rows(name, end=None):
    return [json.loads(line) for line in (FIXTURES / f'{name}.jsonl').read_text().splitlines()[:end]]


def saved(tmp_path, prefix, launches):
    """The record prefix beside its launch: the newest of LAUNCHES, with every earlier one in its history."""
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


def reading(tmp_path, prefix, launches):
    record = saved(tmp_path, prefix, launches)
    assert claude.monitor_launch_scope(record) is not None, 'each arm is read with its own joined launch'
    state = claude.state(record)
    holds = '; '.join(getattr(state, 'queue_holds', None) or ())
    assert bool(claude.inputs(record).diagnostics().get('queue_holds')) is bool(holds), 'the receipt reader agrees'
    assert claude.state(record) == state, 'a cached reading agrees with the first'
    return state, holds


@pytest.mark.parametrize(('name', 'end', 'launches'), ARMS, ids=[f'{name}-{end}' for name, end, _ in ARMS])
def test_each_native_arm_reads_known_in_both_readers(tmp_path, name, end, launches):
    state, holds = reading(tmp_path, rows(name, end), launches)
    assert state.turn_open is False and state.queue_error is None, holds


def at(row, milliseconds):
    stamp = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')) + timedelta(milliseconds=milliseconds)
    return stamp.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def undo_queued(prefix, how):
    """Rows 88-102 of notice-queued-input-ahead: the ordinary and notice enqueues, the one dequeue, the open call's
    result, the queued prompt, then the notice's own absorbed remove and attachment."""
    prompt = next(row for row in prefix[92:] if row.get('promptSource') == 'queued')
    if how == 'other-text':
        prompt['message']['content'] = 'Another queued input.'
    elif how == 'typed':
        prompt['promptSource'] = 'typed'
    elif how == 'transcript-only':
        prompt['queueTranscriptOnly'] = True
    elif how == 'operation-between':
        prefix.insert(prefix.index(prompt), dict(prefix[87], content='A third input.', timestamp=at(prefix[89], 1)))
    elif how == 'other-parent':
        prompt['parentUuid'] = prefix[86]['uuid']  # the foreground call itself, not the result that came back
    return prefix


@pytest.mark.parametrize('how', ['other-text', 'typed', 'transcript-only', 'operation-between', 'other-parent'])
def test_a_contested_dequeue_names_the_queued_input_only_on_its_own_prompt(tmp_path, how):
    state, holds = reading(tmp_path, undo_queued(rows(QUEUED, 120), how), (0,))
    assert state.queue_error == HELD and holds, how


def undo_moved(prefix, how):
    """Rows 107-109 of notice-interrupt-moved: the input's and the notice's absorbed removes 1 ms apart, then the
    result of the foreground call the program moved to the background to deliver them."""
    result = prefix[108]
    if how == 'gap':
        prefix[107]['timestamp'] = at(prefix[106], 2)
    elif how == 'not-for-delivery':
        result['toolUseResult']['backgroundedToDeliverMessage'] = False
    elif how == 'other-wording':
        block = result['message']['content'][0]
        block['content'] = block['content'].replace('it was not interrupted', 'it was paused')
    return prefix


@pytest.mark.parametrize('how', ['gap', 'not-for-delivery', 'other-wording'])
def test_a_delivery_move_and_its_companion_need_every_measured_equality(tmp_path, how):
    state, holds = reading(tmp_path, undo_moved(rows(MOVED, 132), how), (0,))
    assert state.queue_error == HELD and holds, how


def undo_resumed(prefix, how):
    """Rows 489-494 of notice-forms-and-resume: the dying launch's killed enqueue and dequeue, tools-used, then the
    resumed launch's stopped enqueue and dequeue and its transcript-only carrier."""
    if how == 'carrier-before-dequeue':
        prefix[493]['timestamp'] = at(prefix[492], -1)
    elif how == 'other-stop':
        prefix[491]['content'] = prefix[491]['content'].replace('<status>stopped</status>', '<status>killed</status>')
    elif how == 'stop-before-kill':
        prefix[491]['timestamp'] = at(prefix[489], -1)
    elif how == 'queried':
        del prefix[493]['queueTranscriptOnly']
    return prefix


@pytest.mark.parametrize('how', ['carrier-before-dequeue', 'other-stop', 'stop-before-kill', 'queried'])
def test_the_shorter_resume_settles_only_on_its_measured_order(tmp_path, how):
    state, holds = reading(tmp_path, undo_resumed(rows(RESUMED, 494), how), (0, FIRST, SECOND))
    assert state.queue_error is not None and holds, how


def test_the_queued_input_ahead_was_taken_by_the_one_dequeue_and_the_notice_by_its_own_remove():
    arm = rows(QUEUED)[71:120]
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
    arm = rows(RESUMED)[340:381]
    first = next(index for index, row in enumerate(arm) if row['type'] == 'queue-operation')
    task = arm[first]['content'].split('<task-id>')[1].split('<')[0]
    ack = next(index for index, row in enumerate(arm)
               if row.get('toolUseResult', {}).get('backgroundTaskId') == task)
    assert first < ack and arm[first]['timestamp'] > arm[ack]['timestamp']


def test_the_dying_launch_writes_its_killed_notice_and_the_resumed_one_a_transcript_only_stop():
    arm = rows(RESUMED)[460:494]
    queue = [row for row in arm if row['type'] == 'queue-operation']
    assert [row['operation'] for row in queue] == ['enqueue', 'dequeue', 'enqueue', 'dequeue']
    assert '<status>killed</status>' in queue[0]['content'] and '<status>stopped</status>' in queue[2]['content']
    stopped = arm[-1]
    assert stopped['queueTranscriptOnly'] is True and stopped['message']['content'] == queue[2]['content']
    assert (stopped['promptSource'], stopped['rowSource']) == ('system', 'harness')
