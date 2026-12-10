"""A Remote Control seat's background Bash task stopped by a restart, read as the native record reads.

notice-remote-control-resume.jsonl recreates a private 2.1.331 capture on a throwaway seat with Remote Control on (see
fixtures/claude/2.1.331/README.md). The dying launch and the resumed one write the measured crew-resume order, with
the bridge's rows before the turn's end and after the carrier, never inside it. Any other variant stays held,
including resume lineage and history suppression inside the order, which another seat's resume carries.
"""
import json

import pytest

from tests.contract.test_claude_2331_notice_comparisons import reading, rows

NAME = 'notice-remote-control-resume'
LAUNCHES = (0, 15.681044)
HELD = 'the stopped notice of a task the previous process left running'
OTHER_SESSION = '-'.join(('0' * 8, '0' * 4, '4000', '8000', format(0x9ff, '012x')))  # a generated other session


@pytest.mark.parametrize('end', [70, 84])
def test_the_bridged_resume_reads_known_in_both_readers(tmp_path, end):
    state, holds = reading(tmp_path, rows(NAME, end), LAUNCHES)
    assert state.turn_open is False and state.queue_error is None, holds


def test_the_direct_arm_without_a_bridge_still_settles(tmp_path):
    """The control: the same shorter arm with the bridge's rows taken out reads as the measured crew resume does."""
    prefix = [row for row in variant('direct-arm')
              if row['type'] != 'bridge-session' and row.get('subtype') != 'bridge_status']
    state, holds = reading(tmp_path, prefix, LAUNCHES)
    assert state.queue_error is None, holds


def test_the_bridge_was_written_before_the_order_and_none_inside_it():
    prefix = rows(NAME, 70)
    order = [row['type'] for row in prefix[58:70]]
    assert order == ['last-prompt', 'cost-state', 'queue-operation', 'queue-operation', 'tools-used',
                     'file-history-snapshot', 'queue-operation', 'queue-operation', 'queue-operation',
                     'queue-operation', 'file-history-snapshot', 'user']
    assert any(row['type'] == 'bridge-session' for row in prefix[:58])
    assert prefix[69]['queueTranscriptOnly'] is True


def variant(how):
    prefix = rows(NAME, 70)
    session = prefix[60]['sessionId']
    if how == 'lineage':
        prefix[63:63] = [dict(type='derived-from', v=1, sessionId=session, sessions=[OTHER_SESSION]),
                         dict(type='history-suppression', sessionId=session, cause='synthetic',
                              ts=prefix[61]['timestamp'])]
    elif how == 'bridge-inside':
        prefix.insert(64, json.loads(json.dumps(next(row for row in prefix if row['type'] == 'bridge-session'))))
    elif how == 'notice-two-ms':
        prefix[69]['timestamp'] = prefix[69]['timestamp'].replace('16.461Z', '16.460Z')
    elif how == 'no-textless-pair':
        del prefix[66:68]
    elif how == 'direct-arm':
        # The shorter arm, measured only without a bridge: no checkpoint before the stop, no textless pair, and its
        # carrier straight after the stop's dequeue.
        del prefix[68]
        del prefix[66:68]
        del prefix[63]
    return prefix


@pytest.mark.parametrize('how', ['lineage', 'bridge-inside', 'notice-two-ms', 'no-textless-pair', 'direct-arm'])
def test_every_other_bridged_variant_stays_held(tmp_path, how):
    state, holds = reading(tmp_path, variant(how), LAUNCHES)
    assert state.queue_error is not None and holds, how


@pytest.mark.parametrize('how', ['history-before-checkpoint', 'direct-arm', 'lineage'])
def test_a_bridged_resume_that_does_not_settle_keeps_its_stopped_notice_named(tmp_path, how):
    """Media's shape, from its kinds and times: after the killed pair and tools-used, history-suppression comes
    before the checkpoint. The checkpointed arm does not settle; the seat stays held under its stopped notice's own
    name, as it did before that arm was measured on a bridged seat, with the attempt among its hold details."""
    prefix = variant(how) if how != 'history-before-checkpoint' else history_before_checkpoint()
    state, holds = reading(tmp_path, prefix, LAUNCHES)
    assert state.queue_error == HELD and 'carrier-unsettled' in holds, holds
    assert state.pending_tools is None and 'Bash relaunch: ' in holds, 'the hold and its attempt stand'


def history_before_checkpoint():
    prefix = rows(NAME, 70)
    session = prefix[60]['sessionId']
    prefix.insert(63, dict(type='history-suppression', sessionId=session, cause='synthetic', ts=prefix[61]['timestamp']))
    return prefix


def test_another_queue_cause_beside_a_bridged_attempt_still_names_the_queue(tmp_path):
    """An independent cause keeps the generic name: a second, unrelated notice enqueue left waiting."""
    prefix = history_before_checkpoint()
    killed = next(row for row in prefix if row['type'] == 'queue-operation' and row.get('operation') == 'enqueue'
                  and '<status>killed</status>' in row.get('content', ''))
    extra = dict(killed, content=killed['content'].replace('<status>killed</status>', '<status>completed</status>'))
    prefix.append(extra)
    state, holds = reading(tmp_path, prefix, LAUNCHES)
    assert state.queue_error not in (None, HELD), holds


def test_the_same_unsettled_attempt_without_a_bridge_keeps_the_generic_name(tmp_path):
    """Without a bridge the exit was always read through the relaunch queue: its unsettled attempt named the queue
    before the checkpointed arm was measured on bridged seats, and still does."""
    prefix = [row for row in variant('lineage') if row['type'] != 'bridge-session' and row.get('subtype') != 'bridge_status']
    state, holds = reading(tmp_path, prefix, LAUNCHES)
    assert state.queue_error not in (None, HELD), holds
