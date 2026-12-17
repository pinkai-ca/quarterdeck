"""Generated records, Claude Code 2.1.331: the session's metadata run between a bridged seat's last-prompt and its
cost-state, right before qd's restart kills its watch, as a sixth live proof measured it (structure only).

There, seven rows stood between the dying launch's last-prompt and cost-state: custom-title, agent-name, mode,
permission-mode, session-owner, atis-latch and the bridge pointer again, each of the session, in that order, each on
the next physical line, the pointer repeating the last one whole and naming the session-owner's pair. Read as the
metadata they are, the restart arm opens and the previous launch's exact watch settles as in the fifth run, on every
proof the restart change requires (test_claude_restart_watch_stop). Any other row in that span, any part missing,
out of order or out of form, and any gap of a line, keeps the checkpoint unmade, and the watch holds. Every row is
invented: the recreated remote-control resume, its background Bash made the ship's own watch."""

from __future__ import annotations

import json

import pytest

from .test_claude_restart_watch_stop import ended, measured, read, both, settled, unproved, UNRESOLVED  # noqa: F401

LAST_PROMPT, COST = 58, 59  # in the recreated capture, the dying launch's checkpoint pair
RUN_ROWS = (28, 29, 30, 31, 32, 33)  # the capture's own custom-title .. atis-latch, of this session
POINTER = 49  # the capture's last bridge pointer before the turn


def sixth(tmp_path, how=None):
    """The fifth run's measured form with the seven-row run between last-prompt and cost-state; or variant HOW."""
    prefix = measured(tmp_path)
    run = [json.loads(json.dumps(prefix[index])) for index in RUN_ROWS] + [json.loads(json.dumps(prefix[POINTER]))]
    assert [row['type'] for row in run] == ['custom-title', 'agent-name', 'mode', 'permission-mode', 'session-owner',
                                            'atis-latch', 'bridge-session']
    session = prefix[LAST_PROMPT]['sessionId']
    if how and how.startswith('without-'):
        del run[int(how.removeprefix('without-'))]
    elif how == 'swapped':
        run[1], run[2] = run[2], run[1]
    elif how == 'extra-tools-used':
        run.insert(3, dict(type='tools-used', tools=['Bash'], sessionId=session))
    elif how == 'extra-data-flow':
        run.insert(3, dict(type='data-flow-records', v=1, sessionId=session, records=[]))
    elif how == 'repeated-title':
        run.insert(1, json.loads(json.dumps(run[0])))
    elif how == 'empty-title':
        run[0]['customTitle'] = ''
    elif how == 'extra-field':
        run[2]['timestamp'] = '2026-01-01T00:00:13.000Z'
    elif how == 'latch-not-empty':
        run[5]['atis'] = 'x'
    elif how == 'other-session':
        run[3]['sessionId'] = session[:-1] + ('2' if session[-1] != '2' else '3')
    elif how == 'owner-not-the-pointers':
        run[4]['accountUuid'] = run[4]['accountUuid'][:-1] + ('9' if run[4]['accountUuid'][-1] != '9' else '8')
    elif how == 'other-bridge':
        run[6]['bridgeSessionId'] = 'Synthetic other bridge'
    elif how == 'pointer-not-whole':
        # The run's own owner pair and its pointer agree with each other, but not with the last pointer.
        account = run[4]['accountUuid'][:-1] + ('9' if run[4]['accountUuid'][-1] != '9' else '8')
        run[4]['accountUuid'] = run[6]['ownerAccountUuid'] = account
    prefix[COST:COST] = run
    return prefix


def write_gap(record, after, line):
    """Put LINE (a blank or an unreadable line) right after the record's AFTER-th row, before anything reads it."""
    lines = record.read_text().splitlines(keepends=True)
    lines.insert(after + 1, line)
    record.write_text(''.join(lines))


def test_the_sixth_runs_structure_settles_the_previous_launchs_watch(tmp_path, ended):
    state, holds, _ = both(read(tmp_path, sixth(tmp_path)))
    assert settled(state, holds), holds


def test_the_fifth_runs_form_still_settles(tmp_path, ended):
    state, holds, _ = both(read(tmp_path, measured(tmp_path)))
    assert settled(state, holds), holds


@pytest.mark.parametrize('how', [f'without-{place}' for place in range(7)] + [
    'swapped', 'extra-tools-used', 'extra-data-flow', 'repeated-title', 'empty-title', 'extra-field',
    'latch-not-empty', 'other-session', 'owner-not-the-pointers', 'other-bridge', 'pointer-not-whole'])
def test_any_other_row_or_form_in_the_span_holds(tmp_path, ended, how):
    state, holds, _ = both(read(tmp_path, sixth(tmp_path, how)))
    assert state.queue_error is not None and state.pending_tools is None and holds, how


@pytest.mark.parametrize('gap', ['', '{"type": "unfinished\n'], ids=['blank', 'unreadable'])
@pytest.mark.parametrize('after', [LAST_PROMPT, LAST_PROMPT + 3, LAST_PROMPT + 7],
                         ids=['before-the-run', 'inside-the-run', 'before-cost-state'])
def test_a_gap_of_a_line_anywhere_in_the_span_holds(tmp_path, ended, gap, after):
    """A line no reader hands to the queue still breaks the run's physical adjacency, in both walks."""
    record = read(tmp_path, sixth(tmp_path))
    write_gap(record, after, gap + ('' if gap.endswith('\n') else '\n'))
    state, holds, _ = both(record)
    assert state.queue_error is not None and state.pending_tools is None and holds, (gap, after)


def test_the_run_never_opens_an_ordinary_bash_exit(tmp_path, ended):
    """The same span before an ordinary background Bash's kill: the crew arm reads only its own checkpoint."""
    prefix = measured(tmp_path, 'bash-task')
    reference = sixth(tmp_path)
    prefix[COST:COST] = reference[COST:COST + 7]
    state, holds, _ = both(read(tmp_path, prefix))
    assert state.queue_error is not None and state.pending_tools is None and holds


def test_past_the_run_the_remote_lineage_arm_never_continues(tmp_path, ended):
    """The remote resume's lineage row where the restart wrote its checkpoint: only the restart fork continues."""
    prefix = sixth(tmp_path)
    tools = next(index for index, row in enumerate(prefix) if row['type'] == 'tools-used' and index > COST + 7)
    session = prefix[tools]['sessionId']
    prefix.insert(tools + 1, dict(type='derived-from', v=1, sessionId=session,
                                  sessions=[dict(type='claude_code_session', id=session, via='resume')]))
    state, holds, _ = both(read(tmp_path, prefix))
    assert state.queue_error is not None and state.pending_tools is None and holds


@pytest.mark.parametrize(('change', 'value'), [('teardown', None), ('binding', 'missing'), ('offer', 'offered')],
                         ids=lambda value: str(value))
def test_the_run_keeps_every_restart_proof(tmp_path, ended, change, value):
    state, holds, receipts = both(read(tmp_path, sixth(tmp_path), **{change: value}))
    assert unproved(state, holds, receipts), holds
