"""Quiet time alone: a phone input recorded in its measured stretch is dated at its bound, and its later restatements
add nothing.

Measured by structure on one desk record (Claude Code 2.1.331, 27 Dec 2026). The mixed row (one Remote Control input,
then one response) closes one unbroken stretch: a typed root prompt; its four root attachments, environment,
deferred_tools_delta, mcp_instructions_delta and remote_session_change, each parented on the row before it and dated
before the root; the untimed bookkeeping rows in their measured order and number; the turn's root bridge_status,
parented on the last attachment; the mixed row; and right after it the turn's root assistant row, parented on that
bridge_status. Three later compaction snapshots of the same session each restate that one input alone. The quiet
reading dates the input at the bound and reads those restatements as no new input; a snapshot with that input twice,
or beside another id, stays unknown. The reader's state, its holds and receipts are unchanged:
the mixed row stays held under MIXED_REMOTE_INPUT there. Any other row, order, parent, release, session, time or id
leaves the quiet time unknown, as before, as a ValueError and never another exception. Rows are synthetic and recreate
only measured structure.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from quarterdeck.harness import claude
from tests.unit.test_claude_data_flow_metadata import REMOTE_INPUT, RESPONSE

SESSION, VERSION = 'synthetic-session', '2.1.331'
AT = datetime(2032, 6, 7, 8, 9, tzinfo=timezone.utc)
OTHER_EVENT = dict(REMOTE_INPUT, event_id='event_00000000-0000-4000-8000-000000000099')


# The bookkeeping rows written between the attachments and the bridge_status, in their measured order and number, each
# in a form the reader already knows (the field values are synthetic: the measurement read kinds and order, not them).
def bookkeeping():
    def meta(kind, **fields):
        return dict(type=kind, sessionId=SESSION, **fields)

    pointer = meta('bridge-session', bridgeSessionId='synthetic-bridge', lastSequenceNum=0,
                   ownerAccountUuid='synthetic-account', ownerOrganizationUuid='synthetic-organization')
    return [dict(type='data-flow-incomplete', v=1, sessionId=SESSION, codes=[1]),
            meta('last-prompt', lastPrompt='Synthetic', leafUuid='phone-root'),
            meta('custom-title', customTitle='Synthetic'), meta('agent-name', agentName='Synthetic'),
            meta('mode', mode='normal'), meta('permission-mode', permissionMode='bypassPermissions'),
            meta('session-owner', accountUuid='synthetic', organizationUuid='synthetic'),
            meta('atis-latch', atis='synthetic'),
            meta('history-suppression', ts=stamp(-1), cause='migration'),
            pointer, dict(pointer)]


def stamp(second):
    return (AT + timedelta(seconds=second)).isoformat()


def row(kind, second, uuid, parent, **fields):
    return dict(type=kind, timestamp=stamp(second), sessionId=SESSION, isSidechain=False, version=VERSION,
                uuid=uuid, parentUuid=parent, **fields)


def typed(second, uuid, parent=None):
    return row('user', second, uuid, parent, origin={'kind': 'human'}, promptSource='typed', turnOrigin='human',
               promptId=f'prompt-{uuid}', turnPromptId=f'prompt-{uuid}',
               message=dict(role='user', content='Synthetic prompt.'))


def mixed(records=None):
    return dict(type='data-flow-records', v=1, sessionId=SESSION,
                records=records if records is not None else [REMOTE_INPUT, RESPONSE])


def snapshot(item=REMOTE_INPUT, session=SESSION):
    return dict(type='data-flow-records', v=1, sessionId=session, records=[item], snapshot=True)


def turn(start=0, name='phone', parent=None):
    """The measured stretch, then the turn's end. The attachments are dated before the root, as 2.1.331 writes them."""
    rows = [typed(start, f'{name}-root', parent)]
    for kind in claude.PHONE_ATTACHMENTS:
        rows.append(row('attachment', start - 0.5, f'{name}-{kind}', rows[-1]['uuid'], attachment={'type': kind}))
    rows += bookkeeping()
    bridge = row('system', start + 1, f'{name}-bridge', rows[len(claude.PHONE_ATTACHMENTS)]['uuid'],
                 subtype='bridge_status')
    answer = row('assistant', start + 2, f'{name}-answer', bridge['uuid'], message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic answer.')]))
    end = row('system', start + 3, f'{name}-end', answer['uuid'], subtype='turn_duration', durationMs=1000)
    return rows + [bridge, mixed(), answer, end]


def later(start, name, parent):
    root = typed(start, f'{name}-root', parent)
    answer = row('assistant', start + 1, f'{name}-answer', root['uuid'], message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic answer.')]))
    end = row('system', start + 2, f'{name}-end', answer['uuid'], subtype='turn_duration', durationMs=1000)
    return [root, answer, end]


def restated():
    """The measured order: the turn, then three later turns, a restating snapshot after each."""
    rows = turn()
    parent = 'phone-end'
    for n, start in enumerate((10, 20, 30)):
        rows += later(start, f'later{n}', parent) + [snapshot()]
        parent = f'later{n}-end'
    return rows


def write(tmp_path, rows):
    path = tmp_path / f'{SESSION}.jsonl'
    path.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
    return path


def quiet(tmp_path, rows):
    return [at.isoformat() for at in claude.person_inputs(write(tmp_path, rows), ())]


def bounds(rows):
    return claude._phone_bounds([(line, entry) for line, entry in enumerate(rows, 1)], SESSION)


def place(rows, kind, uuid=None):
    """The index of the first row of this kind (and uuid)."""
    return next(i for i, entry in enumerate(rows) if isinstance(entry, dict) and entry.get('type') == kind
                and (uuid is None or entry.get('uuid') == uuid))


def test_the_input_is_dated_at_its_bound_and_its_restatements_add_nothing(tmp_path):
    times = quiet(tmp_path, restated())
    assert set(times) == {stamp(0), stamp(2), stamp(10), stamp(20), stamp(30)}
    assert max(times) == stamp(30)
    rows = restated()
    assert bounds(rows) == {place(rows, 'data-flow-records') + 1: (AT + timedelta(seconds=2), REMOTE_INPUT['event_id'])}


def test_without_restatements_the_bound_is_the_latest(tmp_path):
    assert max(quiet(tmp_path, turn())) == stamp(2)


def test_the_reader_state_and_receipts_are_unchanged(tmp_path):
    rows = restated()
    path = write(tmp_path, rows)
    assert claude.state(path).input_hold == claude.MIXED_REMOTE_INPUT
    found = claude.inputs(path)
    line = place(rows, 'data-flow-records') + 1
    assert dict(line=line, kind='data-flow-records', reason=claude.MIXED_REMOTE_INPUT) in found.skipped


def test_the_walk_is_one_pass(monkeypatch):
    """Each row is judged a bounded number of times however many rows there are: no lookahead, no rescan."""
    calls = []
    real = claude._phone_row
    monkeypatch.setattr(claude, '_phone_row', lambda *args: calls.append(1) or real(*args))
    rows, parent = [], None
    for n in range(200):
        rows += turn(10 * n, f'turn{n}', parent)
        parent = rows[-1]['uuid']  # each turn follows the last one's end, as the measured chain does
        rows += [mixed()] * 3  # unbounded mixed rows, which carry no uuid: none of them extends a stretch
    assert len(bounds(rows)) == 200
    assert len(calls) <= 3 * len(rows)


def near_miss(fault):
    rows = restated()
    root = rows[0]
    attachments = rows[1:1 + len(claude.PHONE_ATTACHMENTS)]
    bridge_at = place(rows, 'system', 'phone-bridge')
    bridge, flow, answer = rows[bridge_at:bridge_at + 3]
    if fault == 'snapshot-other-id':
        rows[-1] = snapshot(OTHER_EVENT)
    elif fault == 'snapshot-before-input':
        rows.insert(0, snapshot())
    elif fault == 'snapshot-other-session':
        rows[-1] = snapshot(session='other-session')
    elif fault == 'plain-repeat-of-the-event':
        rows.append(dict(type='data-flow-records', v=1, sessionId=SESSION, records=[REMOTE_INPUT]))
    elif fault == 'three-items':
        rows[bridge_at + 1] = mixed([REMOTE_INPUT, RESPONSE, RESPONSE])
    elif fault == 'response-first':
        rows[bridge_at + 1] = mixed([RESPONSE, REMOTE_INPUT])
    elif fault == 'answer-release':
        answer['version'] = '2.1.333'
    elif fault == 'answer-parent':
        answer['parentUuid'] = root['uuid']
    elif fault == 'answer-message':
        answer['message'] = 'Synthetic answer.'
    elif fault == 'answer-unzoned':
        answer['timestamp'] = stamp(2).split('+')[0]
    elif fault == 'answer-repeats-an-id':
        answer['uuid'] = bridge['uuid']
    elif fault == 'answer-not-adjacent':
        rows.insert(bridge_at + 2, dict(type='last-prompt', sessionId=SESSION, lastPrompt='x', leafUuid='phone-root'))
    elif fault == 'second-mixed':
        rows.insert(bridge_at + 2, mixed())
    elif fault == 'no-bridge':
        rows.remove(bridge)
        answer['parentUuid'] = attachments[-1]['uuid']
    elif fault == 'bridge-release':
        bridge['version'] = '2.1.333'
    elif fault == 'bridge-parent-is-the-root':
        bridge['parentUuid'] = root['uuid']
    elif fault == 'bridge-parent-unrelated':
        bridge['parentUuid'] = 'synthetic-elsewhere'
    elif fault == 'bridge-unzoned':
        bridge['timestamp'] = stamp(1).split('+')[0]
    elif fault == 'root-after-bridge':
        root['timestamp'] = stamp(1.5)
    elif fault == 'root-unzoned':
        root['timestamp'] = stamp(0).split('+')[0]
    elif fault == 'root-message-not-a-dict':
        root['message'] = ['Synthetic prompt.']
    elif fault == 'bound-before-bridge':
        answer['timestamp'] = stamp(0.5)
    elif fault == 'attachment-after-bound':
        attachments[1]['timestamp'] = stamp(2.5)
    elif fault == 'attachment-unzoned':
        attachments[2]['timestamp'] = stamp(-0.5).split('+')[0]
    elif fault == 'attachment-missing':
        rows.remove(attachments[2])
        attachments[3]['parentUuid'] = attachments[1]['uuid']
    elif fault == 'attachment-duplicated':
        rows.insert(3, dict(attachments[1], uuid='phone-copy', parentUuid=attachments[1]['uuid']))
    elif fault == 'attachments-reordered':
        rows[2], rows[3] = rows[3], rows[2]
    elif fault == 'attachment-parent':
        attachments[2]['parentUuid'] = root['uuid']
    elif fault == 'attachment-session':
        attachments[0]['sessionId'] = 'other-session'
    elif fault == 'attachment-release':
        attachments[3]['version'] = '2.1.333'
    elif fault == 'attachment-repeats-an-id':
        attachments[1]['uuid'] = root['uuid']
        attachments[2]['parentUuid'] = root['uuid']
    elif fault == 'unmeasured-untimed-row':
        rows.insert(bridge_at, dict(type='summary', sessionId=SESSION, summary='Synthetic'))
    elif fault == 'timed-bookkeeping':
        rows[bridge_at - 1] = dict(rows[bridge_at - 1], timestamp=stamp(0.8))
    elif fault in ('bookkeeping-missing', 'bookkeeping-reordered', 'bookkeeping-extra', 'bridge-session-other-session',
                   'suppression-malformed', 'suppression-unzoned', 'suppression-after-bound',
                   'bookkeeping-unhashable-kind',
                   'bookkeeping-with-version', 'bookkeeping-extra-field', 'bookkeeping-other-session'):
        first = 1 + len(claude.PHONE_ATTACHMENTS)  # the first bookkeeping row
        kept = rows[first:bridge_at]
        if fault == 'bookkeeping-missing':
            rows.remove(kept[3])
        elif fault == 'bookkeeping-reordered':
            rows[first + 2], rows[first + 3] = rows[first + 3], rows[first + 2]
        elif fault == 'bookkeeping-extra':
            rows.insert(bridge_at, dict(kept[-1]))  # a third bridge pointer
        elif fault == 'bridge-session-other-session':
            kept[-1]['sessionId'] = 'other-session'
        elif fault == 'suppression-malformed':
            kept[8]['cause'] = 'synthetic-other-cause'
        elif fault == 'suppression-unzoned':
            kept[8]['ts'] = stamp(-1).split('+')[0]
        elif fault == 'suppression-after-bound':
            kept[8]['ts'] = stamp(2.5)
        elif fault == 'bookkeeping-unhashable-kind':
            kept[4]['type'] = ['mode']
        elif fault == 'bookkeeping-with-version':
            kept[2]['version'] = VERSION
        elif fault == 'bookkeeping-extra-field':
            kept[5]['synthetic'] = 'field'
        else:
            kept[0]['sessionId'] = 'other-session'
    elif fault == 'snapshot-duplicate-input':
        rows[-1] = dict(snapshot(), records=[REMOTE_INPUT, REMOTE_INPUT])
    elif fault == 'snapshot-input-and-another-id':
        rows[-1] = dict(snapshot(), records=[REMOTE_INPUT, OTHER_EVENT])
    elif fault == 'notice-root':
        root.update(origin={'kind': 'task-notification', 'producer': 'session-task', 'runId': 'run'},
                    promptSource='system', turnOrigin='task_notification', rowSource='recorded')
    elif fault == 'resume-in-the-stretch':
        rows.insert(bridge_at, dict(type='derived-from', v=1, sessionId=SESSION,
                                    sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'resume-before-bound':
        rows.insert(bridge_at + 2, dict(type='derived-from', v=1, sessionId=SESSION,
                                        sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'new-prompt-in-the-stretch':
        rows.insert(bridge_at, typed(0.9, 'other-root', root['uuid']))
    elif fault == 'no-row-after':
        rows = rows[:bridge_at + 2]
    elif fault == 'projected-release':
        for entry in rows:
            if 'version' in entry:
                entry['version'] = '2.1.333'
    return rows


FAULTS = ['snapshot-other-id', 'snapshot-before-input', 'snapshot-other-session', 'plain-repeat-of-the-event',
          'three-items', 'response-first', 'answer-release', 'answer-parent', 'answer-message', 'answer-unzoned',
          'answer-repeats-an-id', 'answer-not-adjacent', 'second-mixed', 'no-bridge', 'bridge-release',
          'bridge-parent-is-the-root', 'bridge-parent-unrelated', 'bridge-unzoned', 'root-after-bridge', 'root-unzoned',
          'root-message-not-a-dict', 'bound-before-bridge', 'attachment-after-bound', 'attachment-unzoned',
          'attachment-missing', 'attachment-duplicated', 'attachments-reordered', 'attachment-parent',
          'attachment-session', 'attachment-release', 'attachment-repeats-an-id', 'unmeasured-untimed-row',
          'timed-bookkeeping', 'notice-root', 'resume-in-the-stretch', 'resume-before-bound',
          'new-prompt-in-the-stretch', 'no-row-after', 'projected-release', 'bookkeeping-missing',
          'bookkeeping-reordered',
          'bookkeeping-extra', 'bridge-session-other-session', 'suppression-malformed', 'suppression-unzoned',
          'suppression-after-bound', 'bookkeeping-with-version',
          'bookkeeping-extra-field', 'bookkeeping-other-session', 'snapshot-duplicate-input',
          'snapshot-input-and-another-id']
# Faults in the snapshots alone: the input keeps its bound, and a restatement that is not its own is unknown.
SNAPSHOT_FAULTS = {'snapshot-other-id', 'snapshot-before-input', 'snapshot-other-session', 'plain-repeat-of-the-event',
                   'snapshot-duplicate-input', 'snapshot-input-and-another-id'}


@pytest.mark.parametrize('fault', FAULTS)
def test_any_other_row_order_release_time_or_id_leaves_quiet_time_unknown(tmp_path, fault):
    rows = near_miss(fault)
    assert bool(bounds(rows)) is (fault in SNAPSHOT_FAULTS)  # the walk itself never raises
    with pytest.raises(ValueError):  # unknown, and never another exception
        claude.person_inputs(write(tmp_path, rows), ())


@pytest.mark.parametrize('message', ['Synthetic prompt.', ['Synthetic prompt.'], None, 7])
def test_a_malformed_user_message_anywhere_is_passed_over_by_the_walk(message):
    """The walk reads a user row's message only once it is a dict: no exception leaks from it."""
    rows = turn()
    rows.append(dict(typed(5, 'odd-root', 'phone-end'), message=message))
    rows.append(dict(type='user', timestamp=stamp(6), message=message))
    assert len(bounds(rows)) == 1
    assert len(bounds([None, 'not a row', *rows])) == 1  # rows that are not objects are passed over
    assert bounds([7, 'not a row', None]) == {}


def test_a_bookkeeping_row_of_an_unhashable_kind_ends_the_stretch_without_raising():
    """The walk compares a kind by equality alone; what the other readers make of such a row is theirs."""
    assert bounds(near_miss('bookkeeping-unhashable-kind')) == {}
