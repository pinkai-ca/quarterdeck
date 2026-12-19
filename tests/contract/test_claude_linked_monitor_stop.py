"""A measured successful TaskStop of one acknowledged linked Monitor on 2.1.331 settles that Monitor; generated rows.

The shape of the rows is test_claude_monitor_callback.monitor_start (a linked Monitor call and its measured
acknowledgement) and test_claude_2331_background.stop_rows (a TaskStop and its local_bash success). Before this, the
stop's task was looked up only among Bash tasks and 2.1.317 Monitors, so the record's tools read unknown for good.
"""

import json

import pytest

from quarterdeck.harness import claude, claude_background

from .test_claude_2331_background import (MONITOR_CALL, MONITOR_TASK, SESSION, SHELL, STOP_CALL, duration, fixture,
                                          prompt, result, shell_rows, tool)
from .test_claude_monitor_callback import monitor_start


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


def test_the_measured_stop_settles_its_one_linked_monitor(tmp_path):
    baseline = claude.state(fixture(tmp_path / 'quiet', [*monitor_start(), *quiet(4)]))
    state, background = background_of(fixture(tmp_path / 'stop', [*monitor_start(), *stop(4)]))
    assert background.unbound is False and state.pending_tools is not None
    assert state.pending_tools == baseline.pending_tools and state.active_tools == baseline.active_tools
    start = background.linked_monitors[MONITOR_CALL]
    assert start.stopped_at is not None and not start.poisoned and start.task == MONITOR_TASK
    assert MONITOR_TASK not in background.task_calls and MONITOR_TASK not in background.monitor_tasks


def test_a_bash_task_beside_it_keeps_its_own_reading(tmp_path):
    rows = [*monitor_start(), *stop(4)]
    beside = [*shell_rows(SHELL), duration(3.5)]
    stopped = claude.state(fixture(tmp_path / 'stop', [*beside, *rows]))
    unstopped = claude.state(fixture(tmp_path / 'quiet', [*beside, *monitor_start(), *quiet(4)]))
    assert stopped.pending_tools == unstopped.pending_tools and stopped.active_tools == unstopped.active_tools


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


def with_bash_claim():
    """A Bash task whose own handle is the Monitor's task id."""
    return [*shell_rows(MONITOR_TASK), duration(0.5), *monitor_start()]


def versioned(rows, version, at=None):
    for index in (at if at is not None else range(len(rows))):
        rows[index]['version'] = version
    return rows


@pytest.mark.parametrize('case', [
    'two-claims', 'poisoned', 'unacknowledged', 'bash-collision', 'duplicate-stop', 'stop-before-ack',
    'stop-at-ack', 'resume-between', 'remeasured-release', 'later-release', 'versions-differ', 'inexact-message',
    'not-local-bash', 'other-task', 'undated-result', 'sidechain', 'other-session',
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
        starts = with_bash_claim()
    elif case == 'duplicate-stop':
        stops = [*stop(4), *stop(8, call='synthetic-second-stop')]
    elif case == 'stop-before-ack':
        stops = stop(0.2)
    elif case == 'stop-at-ack':
        stops = stop(0.5)  # its call row lands at the acknowledgement's own second
    elif case == 'resume-between':
        starts = [*starts, lineage()]
    elif case == 'remeasured-release':
        stops = versioned(stops, claude_background.REMEASURED, (1, 2))
    elif case == 'later-release':
        stops = versioned(stops, '2.1.353', (1, 2))
    elif case == 'versions-differ':
        stops = versioned(stops, claude_background.REMEASURED, (2,))
    elif case == 'inexact-message':
        stops = stop(4, message='Successfully stopped task')
    elif case == 'not-local-bash':
        stops = stop(4, task_type='local_agent')
    elif case == 'other-task':
        stops = stop(4, task='synthetic-unknown-task')
    elif case == 'undated-result':
        stops[2]['timestamp'] = '<timestamp>'
    elif case == 'sidechain':
        stops[1]['isSidechain'] = stops[2]['isSidechain'] = True
    elif case == 'other-session':
        stops[1]['sessionId'] = stops[2]['sessionId'] = 'other-session'
    assert held(tmp_path, [*starts, *stops])


def test_a_failed_stop_never_ends_the_monitor(tmp_path):
    state, background = background_of(fixture(tmp_path, [*monitor_start(), *stop(4, error=True)]))
    assert background.linked_monitors[MONITOR_CALL].stopped_at is None
    assert background.unbound is False  # only the stop invocation failed, as before


def test_a_legacy_monitor_stop_keeps_its_own_path():
    """The 2.1.317 Monitor's stop is unchanged: its task id reaches stopped_monitors alone."""
    background = claude_background.BackgroundBash()
    background.monitor_tasks['synthetic-legacy-task'] = 'synthetic-legacy-call'
    assert 'synthetic-legacy-task' not in background.linked_monitor_tasks
    assert background.stop_linked_monitor('synthetic-legacy-task', claude_background.LINKED_VERSION, None, None) is False
