"""The inbox watch a release check's throwaway may run: the bare 'qd inbox --wait', or exactly the absolute command
its own brief names (seat_command.qd_command of the private ship), as the qualification knows it at setup.

Every brief, the throwaway's included, tells a seat to run its absolute qd command; the hook and the evidence took
the bare form only, so on 2.1.346 no watch started, nothing enqueued and the watch cases held. The path is bound once
from the setup, in the hook's argument and the launch's 'watch' field, and never derived from a row or a cwd.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from quarterdeck.harness import claude_qualification_evidence as evidence
from quarterdeck.harness import claude_qualification_hook as hook
from quarterdeck.seat_command import qd_command
from tests.unit.test_qualification_watch_record_ordinary import (SESSION, bash_rows, launch, queue, row)

FOLDER = '/synthetic/private/o'
BRIEF = qd_command(__import__('pathlib').Path(FOLDER), 'inbox', '--wait')
LOOK_ALIKES = [
    '/synthetic/other/o/runtime/bin/qd inbox --wait',         # another directory
    '/synthetic/private/link/runtime/bin/qd inbox --wait',    # a symlinked spelling of the folder
    'runtime/bin/qd inbox --wait',                            # relative
    './runtime/bin/qd inbox --wait',
    BRIEF + ' --extra',                                       # extra arguments
    BRIEF.replace(' inbox', '  inbox'),                       # another spacing
    '/synthetic/private/o/runtime/bin/../bin/qd inbox --wait',
    '/synthetic/private/o//runtime/bin/qd inbox --wait',
    "'" + FOLDER + "/runtime/bin/qd' inbox --wait",           # another quoting
    BRIEF.replace('--wait', '--wait=1'),
    'qd inbox --wait --extra',
]
assert BRIEF == FOLDER + '/runtime/bin/qd inbox --wait'


def bash(command, background=True):
    return dict(hook_event_name='PreToolUse', tool_name='Bash',
                tool_input=dict(command=command, run_in_background=background))


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / '.qualification-foreground').touch()
    return tmp_path


def test_the_hook_admits_the_bare_watch_and_exactly_the_briefs_own(workspace):
    assert hook.allowed(workspace, bash(hook.WATCH), BRIEF)
    assert hook.allowed(workspace, bash(BRIEF), BRIEF)
    assert hook.allowed(workspace, bash(BRIEF), BRIEF)
    assert not hook.allowed(workspace, bash(BRIEF), BRIEF), 'three arms in all, whichever form each took'


@pytest.mark.parametrize('command', LOOK_ALIKES)
def test_the_hook_refuses_every_look_alike(workspace, command):
    assert not hook.allowed(workspace, bash(command), BRIEF)


def test_without_the_briefs_watch_the_hook_admits_the_bare_one_alone(workspace):
    assert not hook.allowed(workspace, bash(BRIEF))
    assert not hook.allowed(workspace, bash(BRIEF), '')
    assert hook.allowed(workspace, bash(hook.WATCH))


def test_the_hook_program_takes_the_watch_as_its_one_further_argument(workspace):
    def run(*arguments, command=BRIEF):
        return subprocess.run([sys.executable, '-I', hook.__file__, str(workspace), *arguments],
                              input=json.dumps(bash(command)).encode(), capture_output=True).returncode

    assert run(BRIEF) == 0
    assert run() == 2
    assert run(BRIEF, 'extra') == 2
    assert run(BRIEF, command=LOOK_ALIKES[0]) == 2


def test_the_qualification_passes_the_briefs_own_rendering_to_the_hook():
    from pathlib import Path
    import inspect
    from quarterdeck.harness import claude_qualification as qualification
    source = inspect.getsource(qualification)
    assert "qd_command(copied.folder, 'inbox', '--wait')" in source
    from quarterdeck import standing
    assert 'qd_command(ship.folder)' in inspect.getsource(standing.seat_section)
    assert qd_command(Path(FOLDER), 'inbox', '--wait') == BRIEF


@pytest.mark.parametrize('value, shaped', [(BRIEF, True), *[(item, False) for item in LOOK_ALIKES[2:]],
                                           (None, False), (7, False), ('', False)])
def test_the_launch_watch_has_the_briefs_shape_or_is_refused(value, shaped):
    assert evidence.brief_watch(value) is shaped
    current = launch() | {evidence.WATCH_FIELD: value}
    assert evidence.watch_commands(current) == (frozenset({hook.WATCH, BRIEF}) if shaped else frozenset({hook.WATCH}))


def test_a_launch_without_the_field_admits_the_bare_watch_alone():
    assert evidence.watch_commands(launch()) == frozenset({hook.WATCH})


def own_rows(start, rearm, restored, text='generated watch output'):
    call, ack, (task, tool, output, description) = bash_rows('idle', 21, command=start)
    complete = evidence._completion_text(task, tool, output, description)
    again, again_ack, (task2, tool2, output2, description2) = bash_rows('rearmed', 27, command=rearm)
    return [
        call, ack,
        queue('enqueue', 23, content=complete),
        queue('dequeue', 24),
        row('user', 25, origin=dict(kind='task-notification', producer='session-task', runId='generated'),
            promptSource='system', rowSource='recorded', turnOrigin='task_notification',
            queueSkipAttachments=True, promptId='notice', turnPromptId='notice',
            message=dict(role='user', content=complete)),
        row('user', 26, message=dict(role='user', content=[dict(type='tool_result', tool_use_id='read-output',
                                                            content=text)])),
        again, again_ack,
        row('system', 29, subtype='turn_duration', durationMs=4),
        row('system', 30, subtype='compact_boundary', compactMetadata={'trigger': 'manual'}),
        row('attachment', 31, attachment=dict(type='task_status', taskId=task2, taskType='local_bash',
            description=description2, status='running', deltaSummary=None, outputFilePath=output2,
            shell=dict(kind='bash', command=restored, toolUseId=tool2))),
    ]


def own_watch(rows, current):
    return evidence._own_watch(rows, dict(session=SESSION), current)


WITH = launch() | {evidence.WATCH_FIELD: BRIEF}


@pytest.mark.parametrize('start, rearm', [(BRIEF, BRIEF), (hook.WATCH, BRIEF), (BRIEF, hook.WATCH),
                                          (hook.WATCH, hook.WATCH)])
def test_own_watch_reads_either_form_and_the_restoration_carries_the_rearms_own(start, rearm):
    assert own_watch(own_rows(start, rearm, rearm), WITH)


@pytest.mark.parametrize('start, rearm, restored', [(BRIEF, BRIEF, hook.WATCH), (hook.WATCH, hook.WATCH, BRIEF),
                                                    (BRIEF, hook.WATCH, BRIEF)])
def test_a_restoration_naming_another_command_than_its_start_is_refused(start, rearm, restored):
    assert not own_watch(own_rows(start, rearm, restored), WITH)


@pytest.mark.parametrize('command', LOOK_ALIKES)
def test_no_look_alike_is_a_watch_start(command):
    assert not own_watch(own_rows(command, command, command), WITH)
    assert evidence._watch_starts(own_rows(command, command, command), WITH, SESSION) == []


def test_an_earlier_launch_without_the_field_reads_the_bare_form_alone():
    assert own_watch(own_rows(hook.WATCH, hook.WATCH, hook.WATCH), launch())
    assert not own_watch(own_rows(BRIEF, BRIEF, BRIEF), launch())


def test_a_launch_whose_watch_is_not_the_briefs_shape_is_not_a_launch():
    from types import SimpleNamespace
    artifact = SimpleNamespace(version=launch()['version'], sha256=launch()['sha256'])
    assert evidence._launch(launch(), artifact)
    assert evidence._launch(WITH, artifact)
    for value in LOOK_ALIKES[2:]:
        assert not evidence._launch(launch() | {evidence.WATCH_FIELD: value}, artifact)
