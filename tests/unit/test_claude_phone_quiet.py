"""Quiet time alone: a phone input recorded inside its turn is dated at its bound, and its later restatements add nothing.

Measured by structure on one desk record (Claude Code 2.1.331, 27 Dec 2026). The mixed row (one Remote Control input,
then one response) sits inside a root turn opened by a typed prompt, right after that turn's root bridge_status, and its
next timed row is the turn's root assistant row parented on that bridge_status. Three later compaction snapshots of the
same session each restate that one input alone. The quiet reading dates the input at the bound and reads those
restatements as no new input. The reader's state, its holds and receipts are unchanged: the mixed row stays held under
MIXED_REMOTE_INPUT there. Every other place, release, order or id leaves the quiet time unknown, as before. Rows are
synthetic and recreate only measured structure.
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


def turn(start=0, name='phone', parent=None, flow=None):
    root = typed(start, f'{name}-root', parent)
    bridge = row('system', start + 1, f'{name}-bridge', root['uuid'], subtype='bridge_status')
    answer = row('assistant', start + 2, f'{name}-answer', bridge['uuid'], message=dict(
        role='assistant', stop_reason='end_turn', content=[dict(type='text', text='Synthetic answer.')]))
    end = row('system', start + 3, f'{name}-end', answer['uuid'], subtype='turn_duration', durationMs=1000)
    return [root, bridge, flow if flow is not None else mixed(), answer, end]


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


def test_the_input_is_dated_at_its_bound_and_its_restatements_add_nothing(tmp_path):
    times = quiet(tmp_path, restated())
    assert set(times) == {stamp(0), stamp(2), stamp(10), stamp(20), stamp(30)}
    assert max(times) == stamp(30)


def test_without_restatements_the_bound_is_the_latest(tmp_path):
    assert max(quiet(tmp_path, turn())) == stamp(2)


def test_the_reader_state_and_receipts_are_unchanged(tmp_path):
    path = write(tmp_path, restated())
    assert claude.state(path).input_hold == claude.MIXED_REMOTE_INPUT
    found = claude.inputs(path)
    assert dict(line=3, kind='data-flow-records', reason=claude.MIXED_REMOTE_INPUT) in found.skipped


def near_miss(fault):
    rows = restated()
    root, bridge, flow, answer = rows[:4]
    if fault == 'snapshot-other-id':
        rows[-1] = snapshot(OTHER_EVENT)
    elif fault == 'snapshot-before-input':
        rows.insert(0, snapshot())
    elif fault == 'snapshot-other-session':
        rows[-1] = snapshot(session='other-session')
    elif fault == 'plain-repeat-of-the-event':
        rows.append(dict(type='data-flow-records', v=1, sessionId=SESSION, records=[REMOTE_INPUT]))
    elif fault == 'three-items':
        rows[2] = mixed([REMOTE_INPUT, RESPONSE, RESPONSE])
    elif fault == 'response-first':
        rows[2] = mixed([RESPONSE, REMOTE_INPUT])
    elif fault == 'answer-release':
        answer['version'] = '2.1.333'
    elif fault == 'answer-parent':
        answer['parentUuid'] = root['uuid']
    elif fault == 'no-bridge':
        rows.remove(bridge)
        answer['parentUuid'] = root['uuid']
    elif fault == 'bridge-release':
        bridge['version'] = '2.1.333'
    elif fault == 'root-after-bridge':
        root['timestamp'] = stamp(1.5)
    elif fault == 'bound-before-bridge':
        answer['timestamp'] = stamp(0.5)
    elif fault == 'notice-root':
        root.update(origin={'kind': 'task-notification', 'producer': 'session-task', 'runId': 'run'},
                    promptSource='system', turnOrigin='task_notification', rowSource='recorded')
    elif fault == 'resume-before-input':
        rows.insert(2, dict(type='derived-from', v=1, sessionId=SESSION,
                            sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'resume-before-bound':
        rows.insert(3, dict(type='derived-from', v=1, sessionId=SESSION,
                            sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'no-timed-row-after':
        rows = rows[:3]
    elif fault == 'projected-release':
        for entry in rows:
            if 'version' in entry:
                entry['version'] = '2.1.333'
    return rows


FAULTS = ['snapshot-other-id', 'snapshot-before-input', 'snapshot-other-session', 'plain-repeat-of-the-event',
          'three-items', 'response-first', 'answer-release', 'answer-parent', 'no-bridge', 'bridge-release',
          'root-after-bridge', 'bound-before-bridge', 'notice-root', 'resume-before-input', 'resume-before-bound',
          'no-timed-row-after', 'projected-release']


@pytest.mark.parametrize('fault', FAULTS)
def test_any_other_place_order_release_or_id_leaves_quiet_time_unknown(tmp_path, fault):
    path = write(tmp_path, near_miss(fault))
    with pytest.raises(ValueError):
        claude.person_inputs(path, ())
    assert claude.state(path).input_hold == claude.MIXED_REMOTE_INPUT  # the reader's own hold, unchanged
