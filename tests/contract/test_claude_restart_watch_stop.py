"""Generated records, Claude Code 2.1.331: qd's own restart of a bridged seat stops the previous launch's exact
registered watch, and the reader settles it only where the evidence beside the record proves it again.

The measured shape (a retained live proof, read as structure only): the remote arm's killed pair and a tools-used of
exactly ['Bash'] in the dying launch, then, where a Remote Control resume writes its lineage row, a dated native
checkpoint stamped 1 ms after the stop's enqueue, the stop pair, the textless pair, a second checkpoint and the
transcript-only carrier 1 ms before the textless enqueue. The rows here are the recreated remote-control resume
(notice-remote-control-resume.jsonl) with its background Bash made the seat's own watch, and every row is invented.

The record alone credits nothing: each reading proves the joined same-session launches, their bracket of the kill and
the stop, the watch's one saved binding (exact acknowledgement, registration order, its process ended and never
offered) and qd's teardown record of the previous launch with the binding's pid. Anything else holds, in the state,
in the receipts and in the wall move."""

from __future__ import annotations

from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import launch_teardown, trusted_files
from quarterdeck.harness import claude, claude_background, claude_watch, json_record
from quarterdeck.harness.claude_watch import REGISTRATION_FIELDS
from quarterdeck.seat_command import qd_command

from .test_claude_2331_notice_comparisons import START, rows, saved

NAME = 'notice-remote-control-resume'
LAUNCHES = (0, 15.681044)
UNRESOLVED = 'task notification queue unresolved'
DESC = 'Wait for the inbox'
GENERATION = '0123456789abcdef' * 2
PREVIOUS_PID = 52344
WATCH_PID = 61234
CALL, TASK = 'toolu_synthetic0002', 'bsyn00001'
# Row positions in the recreated capture (test_claude_2331_remote_control_resume pins its order).
WATCH_CALL, WATCH_ACK, TURN_END, KILL, TOOLS, CHECKPOINT, STOP, CARRIER = 51, 53, 57, 60, 62, 63, 64, 69


def at(second):
    return (START + timedelta(seconds=second)).isoformat()


def measured(tmp_path, how=None):
    """The recreated resume with its background Bash made the seat's own watch, and the stop 1 ms before its
    checkpoint; or one variant HOW of it."""
    prefix = rows(NAME)
    call = prefix[WATCH_CALL]['message']['content'][0]
    old = call['input']['description']
    call['input'].update(command=qd_command(tmp_path, 'inbox', '--wait'), description=DESC)
    prefix[KILL]['content'] = prefix[KILL]['content'].replace(f'"{old}"', f'"{DESC}"')
    stop = prefix[STOP]['timestamp']
    assert stop == '2026-01-01T00:00:16.125Z'
    prefix[CHECKPOINT]['snapshot']['timestamp'] = '2026-01-01T00:00:16.126Z'
    if how == 'stop-same-ms':
        prefix[CHECKPOINT]['snapshot']['timestamp'] = stop
    elif how == 'stop-two-ms':
        prefix[CHECKPOINT]['snapshot']['timestamp'] = '2026-01-01T00:00:16.127Z'
    elif how == 'checkpoint-without-message':
        del prefix[CHECKPOINT]['messageId']
    elif how == 'checkpoint-undated':
        del prefix[CHECKPOINT]['snapshot']['timestamp']
    elif how == 'tools-two':
        prefix[TOOLS]['tools'] = ['Bash', 'Read']
    elif how == 'tools-other':
        prefix[TOOLS]['tools'] = ['Read']
    elif how == 'other-task-stop':
        prefix[STOP]['content'] = prefix[STOP]['content'].replace(TASK, 'bsyn00009')
    elif how == 'carrier-parent':
        prefix[CARRIER]['parentUuid'] = prefix[TURN_END - 1]['uuid']  # the turn's answer, not its end
    elif how == 'carrier-two-ms':
        prefix[CARRIER]['timestamp'] = '2026-01-01T00:00:16.460Z'
    elif how == 'lineage':
        session = prefix[TOOLS]['sessionId']
        prefix.insert(CHECKPOINT, dict(type='derived-from', v=1, sessionId=session,
                                       sessions=[dict(type='claude_code_session', id=session, via='resume')]))
    elif how == 'no-bridge':
        prefix = [row for row in prefix[:KILL] if row['type'] != 'bridge-session'
                  and row.get('subtype') != 'bridge_status'] + prefix[KILL:]
    elif how == 'second-stopped':
        # Another task the ended launch left, stopped by the same resume in the same measured form: its enqueue,
        # dequeue and transcript-only carrier after the turn. It is unproved, and it holds.
        text = prefix[STOP]['content'].replace(TASK, 'bsyn00009').replace(CALL, 'toolu_synthetic0009')
        enqueue = dict(json.loads(json.dumps(prefix[STOP])), content=text, timestamp='2026-01-01T00:00:20.000Z')
        dequeue = dict(json.loads(json.dumps(prefix[STOP + 1])), timestamp='2026-01-01T00:00:20.010Z')
        carrier = json.loads(json.dumps(prefix[CARRIER]))
        uuid = carrier['uuid']
        carrier.update(parentUuid=prefix[-1]['uuid'], uuid=uuid[:-3] + '9a1', promptId=uuid[:-3] + '9a2',
                       timestamp='2026-01-01T00:00:20.011Z')
        carrier['message']['content'] = text
        prefix += [enqueue, dequeue, carrier]
    elif how == 'bash-task':
        # The same form for an ordinary background Bash: the 1 ms order is measured for the watch alone.
        call['input'].update(command='sleep 120', description=old)
        prefix[KILL]['content'] = prefix[KILL]['content'].replace(f'"{DESC}"', f'"{old}"')
    return prefix


def evidence(tmp_path, record, *, binding='exact', teardown='previous', offer='unoffered'):
    """The evidence beside the record, as qd writes it: the watch's saved binding and its unoffered marker, and qd's
    teardown record of the previous launch; or one of them missing or of something else."""
    runtime = tmp_path / 'runtime'
    trusted = runtime / 'trusted' / 'synthetic-seat'
    folder = claude_watch.bindings_path(record)
    folder.mkdir(parents=True, exist_ok=True)
    data = dict(format=1, call=CALL, task=TASK, called_at='2026-01-01T00:00:09.455000+00:00',
                acknowledged_at='2026-01-01T00:00:09.490000+00:00', seat='synthetic-seat', generation=GENERATION,
                launch='a' * 64, watch=f'{WATCH_PID} 2026-01-01T00:00:09.470000+00:00', process_start='4343',
                launch_at=at(LAUNCHES[0]), launch_pid=PREVIOUS_PID, launch_pane='%16', launch_pool='synthetic-pool',
                launch_harness='claude', previous=None)
    if binding == 'registered-late':
        data['watch'] = f'{WATCH_PID} 2026-01-01T00:00:09.500000+00:00'  # after its acknowledgement, no previous
    elif binding == 'other-launch':
        data['launch_at'] = at(LAUNCHES[-1])
    if binding != 'missing':
        (folder / f'{GENERATION}.json').write_text(json.dumps(data))
    if binding == 'twice':
        second = dict(data, generation='f' * 32)
        (folder / f"{'f' * 32}.json").write_text(json.dumps(second))
    attempts = runtime / 'post' / 'attempts'
    attempts.mkdir(parents=True, exist_ok=True)
    marker = {key: data[key] for key in REGISTRATION_FIELDS}
    (attempts / f'.watch-{GENERATION}-unoffered').write_text(json.dumps(marker))
    if offer == 'offered':
        (attempts / f'.watch-{GENERATION}-offered').write_text(json.dumps(marker))
    ended = {'previous': (LAUNCHES[0], PREVIOUS_PID), 'current': (LAUNCHES[-1], PREVIOUS_PID),
             'other-pid': (LAUNCHES[0], PREVIOUS_PID + 1)}.get(teardown)
    if ended is not None:
        second, pid = ended
        assert launch_teardown.record(trusted, SimpleNamespace(at=at(second), pid=pid, start='4242'))
    elif teardown == 'garbled':
        (trusted / trusted_files.ENDED_LAUNCH).write_text('{"format": 1')
    return trusted


@pytest.fixture
def ended(monkeypatch):
    """The watch's own process is gone, as qd reads it from its pid and start; 'alive' keeps it running."""
    state = {'alive': False}
    monkeypatch.setattr(claude_watch, '_watch_ended',
                        lambda pid, start: not (state['alive'] and (pid, start) == (WATCH_PID, '4343')))
    return state


def read(tmp_path, prefix, launches=LAUNCHES, **evidence_changes):
    record = saved(tmp_path, prefix, launches)
    evidence(tmp_path, record, **evidence_changes)
    return record


def both(record):
    """The state and the receipts, which must agree, and a second reading of the same bytes that must agree too."""
    state = claude.state(record)
    holds = tuple(getattr(state, 'queue_holds', None) or ())
    receipts = claude.inputs(record).diagnostics().get('queue_holds') or []
    assert bool(receipts) is bool(holds), (holds, receipts)
    assert claude.state(record) == state, 'a cached reading agrees with the first'
    return state, holds, receipts


def settled(state, holds):
    """Nothing of the queue holds and no tool is active. The recreated capture's tools stay unknown from its first
    rows (its invented data-flow names), before and after the restart and with or without this change, so its pending
    tools say nothing either way."""
    return state.queue_error is None and holds == () and state.active_tools == ()


def unproved(state, holds, receipts):
    return (state.queue_error == UNRESOLVED and state.pending_tools is None
            and any(line.startswith('Bash relaunch: ') and 'restart-watch unproved' in line for line in holds)
            and any('restart-watch unproved' in line for line in receipts))


# -- the measured shape ---------------------------------------------------------------------------------------------

def test_the_measured_restart_settles_the_previous_launchs_registered_watch(tmp_path, ended):
    record = read(tmp_path, measured(tmp_path))
    state, holds, _ = both(record)
    assert settled(state, holds), holds
    json_record.release(record)
    cold, cold_holds, _ = both(record)
    assert cold == state and cold_holds == holds, 'a cold reading agrees'


def test_the_watch_is_the_ships_own_and_exactly_acknowledged(tmp_path, ended):
    record = read(tmp_path, measured(tmp_path))
    reader = claude._Reader(record, claude.claude_record.parse(record))
    reader.state()
    task = reader.background.tasks[CALL]
    assert task.watch is not None and task.watch.exact_acknowledgement is True
    assert task.phase == 'ended-by-relaunch' and not task.invalid
    assert [fact.call for fact in reader.bash_relaunch.restart_facts()] == [CALL]


def test_the_ordinal_shape_is_the_measured_one():
    prefix = rows(NAME)
    order = [row['type'] for row in prefix[KILL:CARRIER + 1]]
    assert order == ['queue-operation', 'queue-operation', 'tools-used', 'file-history-snapshot', 'queue-operation',
                     'queue-operation', 'queue-operation', 'queue-operation', 'file-history-snapshot', 'user']
    assert prefix[TOOLS]['tools'] == ['Bash'] and prefix[CARRIER]['queueTranscriptOnly'] is True


# -- every other record form holds ------------------------------------------------------------------------------------

@pytest.mark.parametrize('how', ['stop-same-ms', 'stop-two-ms', 'checkpoint-without-message', 'checkpoint-undated',
                                 'tools-two', 'tools-other', 'other-task-stop', 'carrier-parent', 'carrier-two-ms',
                                 'lineage', 'no-bridge', 'second-stopped', 'bash-task'])
def test_every_other_record_form_holds(tmp_path, ended, how):
    state, holds, _ = both(read(tmp_path, measured(tmp_path, how)))
    assert state.queue_error is not None and state.pending_tools is None and holds, how


def test_the_original_remote_arm_is_unchanged(tmp_path):
    """The recreated Bash capture, unchanged, reads as test_claude_2331_remote_control_resume pins it."""
    record = saved(tmp_path, rows(NAME, 84), LAUNCHES)
    state = claude.state(record)
    assert state.turn_open is False and state.queue_error is None


# -- every missing or mismatched external evidence holds -----------------------------------------------------------

@pytest.mark.parametrize(('change', 'value'), [
    ('teardown', None), ('teardown', 'current'), ('teardown', 'other-pid'), ('teardown', 'garbled'),
    ('binding', 'missing'), ('binding', 'twice'), ('binding', 'registered-late'), ('binding', 'other-launch'),
    ('offer', 'offered'),
], ids=lambda value: str(value))
def test_every_missing_or_mismatched_evidence_holds(tmp_path, ended, change, value):
    state, holds, receipts = both(read(tmp_path, measured(tmp_path), **{change: value}))
    assert unproved(state, holds, receipts), holds


def test_a_watch_process_still_running_holds(tmp_path, ended):
    ended['alive'] = True
    state, holds, receipts = both(read(tmp_path, measured(tmp_path)))
    assert unproved(state, holds, receipts), holds


@pytest.mark.parametrize('launches', [(0,), (0, 15.681044, 30)], ids=['one-launch', 'a-later-restart'])
def test_a_history_that_does_not_bracket_the_restart_holds(tmp_path, ended, launches):
    """With one launch there is no restart; after a later restart the previous launch is no longer the binding's
    (and qd's one teardown record names only the latest ended launch): the earlier restart's watch holds, by design."""
    state, holds, receipts = both(read(tmp_path, measured(tmp_path), launches=launches))
    assert state.queue_error is not None and state.pending_tools is None and holds, holds


def test_a_launch_that_does_not_resume_the_session_holds(tmp_path, ended):
    record = read(tmp_path, measured(tmp_path))
    trusted = record.parents[5] / 'trusted' / 'synthetic-seat'
    launch = json.loads((trusted / trusted_files.LAUNCH).read_text())
    (trusted / trusted_files.LAUNCH).write_text(json.dumps(dict(launch, resume=None)))
    state, holds, receipts = both(record)
    assert state.queue_error is not None and state.pending_tools is None and holds, holds


# -- no credit outlives its evidence ---------------------------------------------------------------------------------

@pytest.mark.parametrize('lost', ['teardown', 'binding'])
def test_a_cached_reading_holds_when_its_evidence_is_lost_and_credits_it_again(tmp_path, ended, lost):
    record = read(tmp_path, measured(tmp_path))
    state, holds, _ = both(record)
    assert settled(state, holds)
    trusted = record.parents[5] / 'trusted' / 'synthetic-seat'
    path = (trusted / trusted_files.ENDED_LAUNCH if lost == 'teardown'
            else claude_watch.bindings_path(record) / f'{GENERATION}.json')
    kept = path.read_bytes()
    path.unlink()
    before = record.read_bytes()
    state, holds, receipts = both(record)
    assert record.read_bytes() == before and unproved(state, holds, receipts), holds
    path.write_bytes(kept)
    state, holds, _ = both(record)
    assert settled(state, holds), holds


# -- an unproved restart: unknown tools, the queue held and an open wall item ----------------------------------------

def test_an_unproved_restart_holds_its_tools_its_queue_and_the_wall_move(tmp_path, ended):
    """The previous launch's watch is absent from the active tools on an unproved restart: what holds it is the
    unknown pending tools, the queue's hold and an open relaunch item in the wall move."""
    state, holds, receipts = both(read(tmp_path, measured(tmp_path), teardown=None))
    assert unproved(state, holds, receipts) and state.active_tools == ()
    notices = getattr(state, '_background_notices', None)
    blocker = getattr(state, '_background_blocker', None)
    assert notices is not None or blocker is not None, 'the wall move reads it as held'
    if notices is not None:
        assert any(item.kind == 'relaunch' and item.open for item in notices.items), notices.items


# -- the restart's proof and the Monitor and expiry checks stand independently --------------------------------------

def crossing(monkeypatch):
    """A discharged hold whose consumption crosses the restart: its span runs from before the current launch to
    after it, and the reader's own launch-window check judges it."""
    span = claude_background.ConsumptionSpan(START + timedelta(seconds=10), START + timedelta(seconds=17))
    monkeypatch.setattr(claude_background.TaskNoticeQueue, 'expiry_spans', lambda self: [span])


def test_a_discharged_span_crossing_a_launch_holds_beside_a_proved_restart(tmp_path, ended, monkeypatch):
    crossing(monkeypatch)
    state, holds, receipts = both(read(tmp_path, measured(tmp_path)))
    assert state.queue_error is not None and state.pending_tools is None
    assert any('consumption-launch-unproved' in line for line in holds), holds
    assert any('consumption-launch-unproved' in line for line in receipts), receipts
    assert not any('restart-watch' in line for line in (*holds, *receipts)), 'the restart itself is proved'


def test_both_holds_stand_when_both_checks_fail(tmp_path, ended, monkeypatch):
    crossing(monkeypatch)
    state, holds, receipts = both(read(tmp_path, measured(tmp_path), teardown=None))
    for lines in (holds, receipts):
        assert any('consumption-launch-unproved' in line for line in lines), lines
        assert any('restart-watch unproved' in line for line in lines), lines
