"""A measured successful TaskStop of one acknowledged linked Monitor on 2.1.331 settles that Monitor; generated rows.

The shape of the rows is test_claude_monitor_callback.monitor_start (a linked Monitor call and its measured
acknowledgement) and test_claude_2331_background.stop_rows (a TaskStop and its local_bash success). Before this, the
stop's task was looked up only among Bash tasks and 2.1.317 Monitors, so the record's tools read unknown for good.
The owner must already stand, acknowledged, at the stop's own call in file order, and stay the unique one at its
result; both stop rows carry an explicit offset.
"""

from datetime import datetime, timedelta
import copy
import json
from pathlib import Path

import pytest

from quarterdeck.harness import claude, claude_background

from .test_claude_2331_background import (AT, MONITOR_CALL, MONITOR_TASK, SESSION, SHELL, STOP_CALL, duration,
                                          fixture, monitor_payload, prompt, result, shell_rows, stop_rows, tool)
from .test_claude_monitor_callback import callback, launch, monitor_start, seat_record

# The measured 2.1.317 Monitor and its TaskStop, as tests/unit/test_claude_record_forms.py reads them: the older
# Monitor path (monitor_tasks), from the measured form itself, never generated rows.
MEASURED_LEGACY = Path(__file__).parents[1] / 'fixtures/claude/2.1.317/record-forms.json'


def stop(second, task=MONITOR_TASK, *, call=STOP_CALL, message=None, task_type='local_bash', error=False):
    mirror = dict(message=message or f'Successfully stopped task: {task} (synthetic)', task_id=task,
                  task_type=task_type, command='synthetic')
    stopped = result(second + 2, call, json.dumps(mirror), **mirror)
    if error:
        stopped['message']['content'][0]['is_error'] = True
    return [prompt(second, 'Stop the monitor.'), tool(second + 1, call, 'TaskStop', task_id=task), stopped,
            duration(second + 3)]


def quiet(second):
    """The same turn with no stop in it."""
    return [prompt(second, 'Stop the monitor.'), duration(second + 3)]


def lineage():
    return dict(type='derived-from', v=1, sessionId=SESSION,
                sessions=[dict(type='claude_code_session', id=SESSION, via='resume')])


def measured_legacy():
    """The measured 2.1.317 monitor-stop form, as loaded: a prompt, the Monitor call, its acknowledgement, the
    TaskStop, its local_bash success and the turn's duration."""
    return copy.deepcopy(json.loads(MEASURED_LEGACY.read_text())['monitor-stop'])


def legacy_claim(task, *, turn=True, seconds=(3.1, 3.2, 3.7)):
    """The measured 2.1.317 prompt, Monitor call and acknowledgement, the call and acknowledgement moved onto TASK,
    placed at SECONDS in this record's order; every other field as measured. With TURN False the prompt is left out,
    so the call stands outside every turn."""
    prompt_, call, ack = measured_legacy()[0:3]
    ack['toolUseResult']['taskId'] = task
    for row_, second in zip((prompt_, call, ack), seconds):
        row_['timestamp'] = (AT + timedelta(seconds=second)).isoformat()
    return [prompt_, call, ack] if turn else [call, ack]


def shifted(rows, seconds):
    for row_ in rows:
        row_['timestamp'] = (datetime.fromisoformat(row_['timestamp']) + timedelta(seconds=seconds)).isoformat()
    return rows


def versioned(row_, version):
    row_['version'] = version
    return row_


def background_of(record):
    """The reading's own background task set, as its state() projection received it."""
    seen = []
    original = claude_background.BackgroundBash.state

    def spy(self, state, **kwargs):
        seen.append(self)
        return original(self, state, **kwargs)
    claude_background.BackgroundBash.state = spy
    try:
        found = claude.state(record)
    finally:
        claude_background.BackgroundBash.state = original
    return found, seen[-1]


# -- settled ------------------------------------------------------------------------------------------------------

def test_the_measured_stop_settles_its_one_linked_monitor(tmp_path):
    baseline = claude.state(fixture(tmp_path / 'quiet', [*monitor_start(), *quiet(4)]))
    state, background = background_of(fixture(tmp_path / 'stop', [*monitor_start(), *stop(4)]))
    assert background.unbound is False
    assert state.pending_tools == () and state.active_tools == ()
    assert (state.pending_tools, state.active_tools) == (baseline.pending_tools, baseline.active_tools)
    start = background.linked_monitors[MONITOR_CALL]
    assert start.stopped_at is not None and not start.poisoned and start.task == MONITOR_TASK
    assert MONITOR_TASK not in background.task_calls and MONITOR_TASK not in background.monitor_tasks


def test_an_ended_bash_task_beside_it_keeps_its_own_reading(tmp_path):
    ended = [*shell_rows(SHELL), duration(3), *stop_rows(4)]  # its own measured stop ends the shell
    stopped = claude.state(fixture(tmp_path / 'stop', [
        *ended, *shifted([*monitor_start(), *stop(4, call='synthetic-monitor-stop')], 10)]))
    unstopped = claude.state(fixture(tmp_path / 'quiet', [*ended, *shifted([*monitor_start(), *quiet(4)], 10)]))
    assert stopped.pending_tools == () and stopped.active_tools == ()
    assert (stopped.pending_tools, stopped.active_tools) == (unstopped.pending_tools, unstopped.active_tools)


def test_an_earlier_callback_keeps_its_owner_after_the_stop(tmp_path):
    rows = [*monitor_start(), *callback(monitor_payload()), *stop(11)]
    record = seat_record(tmp_path, rows)
    launch(record, -1)
    state, turns = claude.read(record)
    assert state.queue_error is None and state.turn_open is False and state.pending_tools == ()
    assert [(turn.started, turn.input) for turn in turns if turn.input == ''] == [(AT + timedelta(seconds=7.02), '')]


def test_the_ordinary_legacy_monitor_stop_keeps_its_own_path(tmp_path):
    rows = measured_legacy()
    task = rows[2]['toolUseResult']['taskId']
    state, background = background_of(fixture(tmp_path, rows))
    assert background.unbound is False and task in background.stopped_monitors
    assert not background.linked_monitor_tasks and not background.stop_claims


def test_a_failed_stop_never_ends_the_monitor(tmp_path):
    state, background = background_of(fixture(tmp_path, [*monitor_start(), *stop(4, error=True)]))
    assert background.linked_monitors[MONITOR_CALL].stopped_at is None
    assert background.unbound is False  # only the stop invocation failed, as before


# -- refused: each leaves the tools unknown ---------------------------------------------------------------------------

def held(tmp_path, rows):
    state, background = background_of(fixture(tmp_path, rows))
    return state.pending_tools is None and background.unbound is True


def two_claims():
    rows = monitor_start()
    again = tool(2, 'synthetic-other-monitor', 'Monitor', command='synthetic', timeout_ms=1000)
    again.update(uuid='synthetic-other-start', parentUuid=rows[0]['uuid'])
    ack = result(2.5, 'synthetic-other-monitor', 'Monitor started.', persistent=False, timeoutMs=1000,
                 taskId=MONITOR_TASK)
    ack.update(uuid='synthetic-other-ack', parentUuid=again['uuid'], sourceToolAssistantUUID=again['uuid'],
               promptId='synthetic-other-prompt')
    return [*rows[:3], again, ack, rows[3]]


def poisoned():
    rows = monitor_start()
    rows[2]['toolUseResult'] = dict(rows[2]['toolUseResult'], extra=True)
    return rows


def unacknowledged():
    rows = monitor_start()
    return [rows[0], rows[1], rows[3]]


def bash_claim():
    """A Bash task, after the Monitor's acknowledgement, whose own handle is the Monitor's task id."""
    return [*monitor_start(), *shifted([*shell_rows(MONITOR_TASK), duration(3)], 4)]


def call_before_ack():
    """The stop's call written before the acknowledgement in file order, though timestamped after it, and its
    result after: at its own call no owner stands, so the later acknowledgement lends it none."""
    start = monitor_start()
    stops = stop(4)
    return [start[0], start[1], stops[0], stops[1], start[2], start[3], stops[2], stops[3]]


def bare(rows, index):
    rows[index]['timestamp'] = rows[index]['timestamp'].replace('+00:00', '')  # read as UTC, never dated
    return rows


@pytest.mark.parametrize('case', [
    'two-claims', 'poisoned', 'unacknowledged', 'bash-collision', 'duplicate-stop',
    'stop-before-ack', 'stop-at-ack', 'call-before-ack-in-file', 'resume-between', 'remeasured-release',
    'release-2.1.348', 'release-2.1.353', 'versions-differ', 'inexact-message', 'not-local-bash', 'other-task',
    'undated-result', 'bare-call-time', 'bare-result-time', 'other-session',
])
def test_every_other_stop_leaves_the_tools_unknown(tmp_path, case):
    starts, stops = monitor_start(), stop(4)
    if case == 'two-claims':
        starts = two_claims()
    elif case == 'poisoned':
        starts = poisoned()
    elif case == 'unacknowledged':
        starts = unacknowledged()
    elif case == 'bash-collision':
        starts, stops = bash_claim(), stop(10)
    elif case == 'duplicate-stop':
        stops = [*stop(4), *stop(8, call='synthetic-second-stop')]
    elif case == 'stop-before-ack':
        stops = stop(0.2)
    elif case == 'stop-at-ack':
        stops = stop(0.5)  # its call row lands at the acknowledgement's own second
    elif case == 'call-before-ack-in-file':
        starts, stops = call_before_ack(), []
    elif case == 'resume-between':
        starts = [*starts, lineage()]
    elif case == 'remeasured-release':
        stops = [versioned(row_, claude_background.REMEASURED) if i in (1, 2) else row_ for i, row_ in enumerate(stops)]
    elif case.startswith('release-'):
        version = case.removeprefix('release-')
        stops = [versioned(row_, version) if i in (1, 2) else row_ for i, row_ in enumerate(stops)]
    elif case == 'versions-differ':
        stops[2] = versioned(stops[2], claude_background.REMEASURED)
    elif case == 'inexact-message':
        stops = stop(4, message='Successfully stopped task')
    elif case == 'not-local-bash':
        stops = stop(4, task_type='local_agent')
    elif case == 'other-task':
        stops = stop(4, task='synthetic-unknown-task')
    elif case == 'undated-result':
        stops[2]['timestamp'] = '<timestamp>'
    elif case == 'bare-call-time':
        stops = bare(stops, 1)
    elif case == 'bare-result-time':
        stops = bare(stops, 2)
    elif case == 'other-session':
        stops[1]['sessionId'] = stops[2]['sessionId'] = 'other-session'
    assert held(tmp_path, [*starts, *stops])


def test_a_sidechain_stop_is_never_this_sessions_and_leaves_the_tools_unknown(tmp_path):
    """The receipt walk and observe_tools skip a sidechain row, so such a TaskStop stops nothing and the background
    walk stays bound; the main reader marks the tools unknown on any sidechain row, since that stream cannot prove the
    child's work ended (the cautious rule)."""
    stops = stop(4)
    stops[1]['isSidechain'] = stops[2]['isSidechain'] = True
    baseline = claude.state(fixture(tmp_path / 'quiet', [*monitor_start(), *quiet(4)]))
    state, background = background_of(fixture(tmp_path / 'sidechain', [*monitor_start(), *stops]))
    assert background.linked_monitors[MONITOR_CALL].stopped_at is None
    assert background.unbound is False
    assert state.pending_tools is None and state.active_tools == baseline.active_tools


def test_a_legacy_claim_resumed_into_the_linked_record_holds_the_stop(tmp_path):
    """A conversation resumed across the move from 2.1.317 to 2.1.331 holds both forms in one record, each inside its
    own turn: the measured 2.1.317 prompt, Monitor call and acknowledgement, moved onto the linked Monitor's task, then
    the linked stop. The collision rule holds it. Every fact in one comparison, so a failure shows each at once:
    whether the legacy call and its acknowledgement registered, whether the collision left the walk unbound, and
    whether the tools read unknown."""
    legacy = legacy_claim(MONITOR_TASK)
    call = legacy[1]['message']['content'][0]['id']
    state, background = background_of(fixture(tmp_path, [*monitor_start(), *legacy, *stop(4)]))
    observed = dict(legacy_call_registered=call in background.monitor_calls,
                    legacy_ack_registered=background.monitor_tasks.get(MONITOR_TASK) == call,
                    unbound=background.unbound, pending_tools=state.pending_tools,
                    linked_stopped=background.linked_monitors[MONITOR_CALL].stopped_at is not None)
    assert observed == dict(legacy_call_registered=True, legacy_ack_registered=True, unbound=True,
                            pending_tools=None, linked_stopped=False)


@pytest.mark.parametrize('form', ['measured-2.1.317', 'linked-2.1.331'])
def test_a_monitor_call_the_walk_never_read_keeps_the_linked_stop_from_settling(tmp_path, form):
    """A Monitor call outside every turn is never handed to the walk, whatever its release: it may own the task, so
    the linked stop settles nothing, leaves the walk unbound and says why; the tools read unknown, as before."""
    if form == 'measured-2.1.317':
        unread = legacy_claim(MONITOR_TASK, turn=False)
    else:
        unread = [tool(3.2, 'synthetic-unread-monitor', 'Monitor', command='synthetic', timeout_ms=300000)]
    state, background = background_of(fixture(tmp_path, [*monitor_start(), *unread, *stop(4)]))
    observed = dict(unbound=background.unbound, pending_tools=state.pending_tools,
                    linked_stopped=background.linked_monitors[MONITOR_CALL].stopped_at is not None,
                    why=background.stop_holds.get(MONITOR_TASK))
    assert observed == dict(unbound=True, pending_tools=None, linked_stopped=False,
                            why=claude_background.UNREAD_MONITOR_CALL)
