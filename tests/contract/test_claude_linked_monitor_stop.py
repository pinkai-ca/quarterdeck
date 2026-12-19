"""A measured successful TaskStop of one acknowledged linked Monitor on 2.1.331 settles that Monitor; generated rows.

The shape of the rows is test_claude_monitor_callback.monitor_start (a linked Monitor call and its measured
acknowledgement) and test_claude_2331_background.stop_rows (a TaskStop and its local_bash success). Before this, the
stop's task was looked up only among Bash tasks and 2.1.317 Monitors, so the record's tools read unknown for good.
The owner must already stand, acknowledged, at the stop's own call in file order, and stay the unique one at its
result; both stop rows carry an explicit offset.
"""

from datetime import datetime, timedelta
import json

import pytest

from quarterdeck.harness import claude, claude_background

from .test_claude_2331_background import (AT, MONITOR_CALL, MONITOR_TASK, SESSION, SHELL, STOP_CALL, duration,
                                          fixture, monitor_payload, prompt, result, shell_rows, stop_rows, tool)
from .test_claude_monitor_callback import callback, launch, monitor_start, seat_record

LEGACY = '2.1.317'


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


def legacy_monitor(second, task):
    """A 2.1.317 Monitor call and its result naming TASK: the older Monitor path (monitor_tasks)."""
    call = tool(second, 'synthetic-legacy-monitor', 'Monitor', command='synthetic', timeout_ms=1000)
    ack = result(second + .5, 'synthetic-legacy-monitor', 'Monitor started.', persistent=False, timeoutMs=1000,
                 taskId=task)
    return [versioned(row_, LEGACY) for row_ in (call, ack)]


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
    rows = [*legacy_monitor(1, 'synthetic-legacy-task'),
            *[versioned(row_, LEGACY) for row_ in stop(4, 'synthetic-legacy-task')]]
    state, background = background_of(fixture(tmp_path, rows))
    assert background.unbound is False and 'synthetic-legacy-task' in background.stopped_monitors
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
    'two-claims', 'poisoned', 'unacknowledged', 'bash-collision', 'legacy-collision', 'duplicate-stop',
    'stop-before-ack', 'stop-at-ack', 'call-before-ack-in-file', 'resume-between', 'remeasured-release',
    'release-2.1.348', 'release-2.1.353', 'versions-differ', 'inexact-message', 'not-local-bash', 'other-task',
    'undated-result', 'bare-call-time', 'bare-result-time', 'sidechain', 'other-session',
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
    elif case == 'legacy-collision':
        starts = [*monitor_start(), *legacy_monitor(3.2, MONITOR_TASK)]  # both kinds of Monitor claim one task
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
    elif case == 'sidechain':
        stops[1]['isSidechain'] = stops[2]['isSidechain'] = True
    elif case == 'other-session':
        stops[1]['sessionId'] = stops[2]['sessionId'] = 'other-session'
    assert held(tmp_path, [*starts, *stops])
