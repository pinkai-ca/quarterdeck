"""The compaction count on a later release, and the turn an unmeasured Monitor notice wakes.

On a release where the automatic compaction boundary was never measured (2.1.333 among them), the compaction history
refuses it with a fixed reason; the manual boundary measured there counts. A notice's end-of-turn callback row is no
typed turn in the history, as it is none in the state reader. And on a release where Monitor is unmeasured, its
recorded notice still holds the queue with no input and no receipt, but the turn it wakes is opened and its usage
reaches the turn, as every turn's does. Generated rows only; 2.1.331 reads as before."""

from copy import deepcopy
import json

import pytest

from quarterdeck import input_receipt
from quarterdeck.harness import claude, claude_background

from tests.compaction_shapes import Native
from tests.contract import test_claude_monitor_callback as monitor
from tests.contract.test_claude_2331_background import monitor_payload
from .test_claude_compactions_remote_start import started

PROGRAM = '2.1.333'


def versioned(path, version, *, trigger=None):
    """The record's rows, every native row of the conversation labelled VERSION, boundaries set to TRIGGER."""
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    for row in rows:
        leading = row.get('subtype') == 'bridge_status' and version not in claude_background.BRIDGE_VERSIONS
        if 'uuid' in row and not leading:  # the bridge's own row keeps a version it is measured on
            row['version'] = version
        if trigger is not None and row.get('subtype') == 'compact_boundary':
            row['compactMetadata'] = dict(row['compactMetadata'], trigger=trigger)
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return path


@pytest.mark.parametrize('version', [PROGRAM, '2.1.399', 'not-a-version'])
def test_an_unmeasured_automatic_boundary_refuses_the_history(tmp_path, version):
    reading = claude.compactions(versioned(started(tmp_path, 1), version))
    assert reading.count is None
    assert reading.reason.endswith('unknown automatic compaction boundary (program version)'), reading.reason


@pytest.mark.parametrize('compactions', [1, 2])
def test_the_measured_manual_boundary_counts_on_the_later_release(tmp_path, compactions):
    reading = claude.compactions(versioned(started(tmp_path, compactions), PROGRAM, trigger='manual'))
    assert (reading.count, reading.reason) == (compactions, None)


@pytest.mark.parametrize('version', ['2.1.325', '2.1.317'])
def test_an_earlier_releases_automatic_boundary_counts_as_before(tmp_path, version):
    reading = claude.compactions(versioned(started(tmp_path, 1), version))
    assert (reading.count, reading.reason) == (1, None)


def callback_turn(native, version):
    """A notice's end-of-turn callback row, its answer and its timed end, written after a completed typed turn."""
    native.add('user', version=version, origin=dict(kind='task-notification', producer='session-task', runId='r'),
               promptSource='system', rowSource='recorded', turnOrigin='task_notification',
               message=dict(role='user', content=monitor_payload()))
    native.add('assistant', version=version, message=dict(id='synthetic-callback-answer', model='synthetic',
               content=[dict(type='text', text='Synthetic answer')], stop_reason='end_turn'))
    native.add('system', version=version, subtype='turn_duration', durationMs=1000)


@pytest.mark.parametrize('version', [PROGRAM, claude_background.LINKED_VERSION])
def test_a_callback_row_is_no_typed_turn_in_the_history(tmp_path, version):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.finish()
    before = claude.compactions(native.path)
    callback_turn(native, version)
    after = claude.compactions(native.path)
    assert after.reason is None and after.turn == before.turn, 'the typed turn is still the last typed turn'


# -- the turn an unmeasured Monitor notice wakes ------------------------------------------------------------------

USAGE = dict(input_tokens=7, output_tokens=11, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def monitor_rows(version):
    rows = monitor.monitor_start() + monitor.callback(monitor_payload())
    reply = next(row for row in rows if row.get('uuid') == 'synthetic-callback-reply')
    reply['message'].update(id='msg_SyntheticCallbackReply', model='synthetic', usage=USAGE, stop_reason='end_turn')
    rows = deepcopy(rows)
    for row in rows:
        if row.get('version') == claude_background.LINKED_VERSION:
            row['version'] = version
    return rows


def place(tmp_path, rows):
    path = monitor.seat_record(tmp_path, rows)
    monitor.launch(path, -1)
    return path


def callback_turns(turns):
    return [turn for turn in turns if turn.input == '' and turn.tokens.written == USAGE['output_tokens']]


def test_on_an_unmeasured_release_the_woken_turn_is_accounted_and_the_hold_stands(tmp_path):
    path = place(tmp_path, monitor_rows(PROGRAM))
    state, turns = claude.read(path)
    inputs = claude.inputs(path)
    assert any(claude_background.UNMEASURED_MONITOR in hold for hold in inputs.queue_holds), 'the hold stands'
    assert state.queue_error is not None and state.pending_tools is None
    woken = callback_turns(turns)
    assert len(woken) == 1, 'the turn the notice woke is opened, with its usage'
    assert woken[0].tokens.read_uncached == USAGE['input_tokens']
    assert monitor_payload() not in [item.text for item in inputs], 'no input'
    assert input_receipt.confirmed(claude.ClaudeHarness(), path, monitor_payload(), monitor.AT) is None, 'no receipt'


def test_on_the_measured_release_the_callback_reads_as_before(tmp_path):
    path = place(tmp_path, monitor_rows(claude_background.LINKED_VERSION))
    state, turns = claude.read(path)
    inputs = claude.inputs(path)
    assert state.queue_error is None and state.pending_tools == () and not inputs.queue_holds
    assert len(callback_turns(turns)) == 1, 'its owned callback turn, as ever'


@pytest.mark.parametrize('established', ['2.1.325', '2.1.333', None])
@pytest.mark.parametrize('marker', ['', None, 7, ['2.1.325']])
def test_an_unreadable_boundary_version_never_inherits_an_earlier_one(tmp_path, established, marker):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    if established is not None:
        for row in native.rows:
            row['version'] = established
    native.compact()
    native.rows[-1]['version'] = marker
    native.flush()
    reading = claude.compactions(native.path)
    assert reading.count is None
    assert reading.reason.endswith('unknown automatic compaction boundary (program version)'), reading.reason


@pytest.mark.parametrize(('established', 'counted'), [('2.1.325', True), ('2.1.333', False)])
def test_a_boundary_with_no_version_field_takes_the_historys(tmp_path, established, counted):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    for row in native.rows:
        row['version'] = established
    native.compact()
    native.rows[-1].pop('version', None)  # the boundary with no version field of its own
    native.flush()
    reading = claude.compactions(native.path)
    assert (reading.count == 1) is counted


def unversioned(tmp_path, trigger):
    native = Native(tmp_path / 'record.jsonl', 'claude')
    native.compact()
    boundary = native.rows[-1]
    del boundary['version']
    boundary['compactMetadata'] = dict(boundary['compactMetadata'], trigger=trigger)
    native.flush()
    return claude.compactions(native.path)


def test_an_automatic_boundary_with_no_version_known_refuses(tmp_path):
    reading = unversioned(tmp_path, 'auto')
    assert reading.count is None
    assert reading.reason.endswith('unknown automatic compaction boundary (program version)'), reading.reason


def test_a_manual_boundary_with_no_version_known_still_counts(tmp_path):
    assert (unversioned(tmp_path, 'manual').count, unversioned(tmp_path, 'manual').reason) == (1, None)
