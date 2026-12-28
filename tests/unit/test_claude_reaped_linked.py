"""Claude Code 2.1.331's memory-pressure kill of a root background Bash task ends that task, on its measured chain alone.

Measured from records by structure (27 Dec 2026, seven kills on five records): the kill's notice carries exactly
task-id, tool-use-id, output-file and status 'killed', a summary naming the call's own description and the words
REAPED_SUMMARY, and then the same 575-byte note that 2.1.317 writes (REAPED). It is queued as an unversioned enqueue,
the bare dequeue right after it and one recorded user task-notification of the same text. Four of the seven were the
seat's own inbox watch, three ordinary background calls. Only that chain, on literal 2.1.331, ends the task, as
killed; a killed watch delivers nothing and only stops being armed. Every near miss holds as it did before: another
release, wording, summary, header, order, carrier or identity, a duplicate or a contrary row. Rows are synthetic and
recreate only measured structure.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from quarterdeck.harness import claude, claude_background
from quarterdeck.harness.claude_record import BACKGROUND_HEADER
from tests.contract.test_claude_own_watch import (CALL, DESC, END, NEW, OUT, SESSION, TASK, queue, record, row,
                                                  started_watch, tool, typed)

REAPED_BYTES, REAPED_SHA256 = 575, '2ae527973fe60f5907820d2bac80448687235c4483428ccdde334d19b86372dc'
WORDS = 'was stopped because the system is running low on memory'  # written out here, apart from the source
SHELL_CALL, SHELL_TASK, SHELL_OUT = 'toolu_ShellQuill', 'synthshell', '/synthetic/shell.output'
SHELL_DESC = 'Run the synthetic job'
UNRELATED_CALL, UNRELATED_TASK = 'toolu_OtherQuill', 'synthother'


def ordinary_start(call=SHELL_CALL, task=SHELL_TASK, output=SHELL_OUT, description=SHELL_DESC, *, second=0,
                   prompt='prompt-shell', described=True):
    """A typed prompt, its explicit background Bash call and the call's exact plain acknowledgement, then the turn's
    end."""
    arguments = dict(command='synthetic job', run_in_background=True)
    if described:
        arguments['description'] = description
    start = [typed(second, prompt, 'Start the synthetic job.'),
             tool(second + 1, NEW, call, 'Bash', **arguments),
             row('user', second + 2, NEW, message=dict(role='user', content=[dict(
                 type='tool_result', tool_use_id=call, is_error=False,
                 content=(f'{BACKGROUND_HEADER}{task}. Output is being written to: {output}. '
                          + claude_background.BASH_ACK_GUIDANCE))]),
                 toolUseResult=dict(backgroundTaskId=task, stdout='', stderr='', interrupted=False, isImage=False,
                                    noOutputExpected=False)),
             row('system', second + 3, NEW, subtype='turn_duration', uuid=END, durationMs=1000)]
    start[0]['uuid'] = f'{prompt}-row'
    start[1].update(uuid=f'{call}-row', parentUuid=start[0]['uuid'])
    start[2].update(uuid=f'{call}-result', promptId=prompt, parentUuid=start[1]['uuid'],
                    sourceToolAssistantUUID=start[1]['uuid'])
    start[3]['parentUuid'] = start[2]['uuid']
    return start


def watch_start():
    start = started_watch()
    start[-1].update(parentUuid=start[2].get('uuid', 'watch-result'), durationMs=1000)
    return start


def killed(task=TASK, call=CALL, output=OUT, description=DESC, *, words=WORDS, note=None, status='killed',
           before=False, extra=''):
    note = claude_background.REAPED if note is None else note
    noted = f'<note>{note}</note>\n'
    return (f'<task-notification>\n<task-id>{task}</task-id>\n<tool-use-id>{call}</tool-use-id>\n'
            f'<output-file>{output}</output-file>\n<status>{status}</status>\n{extra}' + (noted if before else '')
            + f'<summary>Background command "{description}" {words}</summary>\n'
            + ('' if before else noted) + '</task-notification>')


def chain(text, second=5, *, name='kill'):
    """The measured chain: the unversioned enqueue, the bare dequeue right after it and one recorded carrier, then the
    turn it opens."""
    carrier = row('user', second + 0.2, NEW, uuid=f'{name}-carrier', parentUuid=END, promptSource='system',
                  rowSource='recorded', turnOrigin='task_notification', promptId=f'prompt-{name}',
                  turnPromptId=f'prompt-{name}', queueSkipAttachments=True,
                  origin=dict(kind='task-notification', producer='session-task', runId=f'run-{name}'),
                  message=dict(role='user', content=text))
    reply = row('assistant', second + 1, NEW, uuid=f'{name}-reply', parentUuid=carrier['uuid'],
                message=dict(role='assistant', content=[dict(type='text', text='Synthetic report of the stop.')]))
    ending = row('system', second + 2, NEW, subtype='turn_duration', uuid=f'{name}-end', parentUuid=reply['uuid'],
                 durationMs=1000)
    return [queue('enqueue', second, content=text), queue('dequeue', second + 0.1), carrier, reply, ending]


def case(kind):
    if kind == 'watch':
        return watch_start(), killed()
    return ordinary_start(), killed(SHELL_TASK, SHELL_CALL, SHELL_OUT, SHELL_DESC)


def read(tmp_path, rows):
    path = record(tmp_path, rows)
    state = claude.state(path)
    return path, state, claude._Reader(path).background


def assert_cold_agrees(tmp_path, path, rows):
    warm, turns = claude.read(path)
    cold, cold_turns = claude.read(record(tmp_path / 'cold', rows))
    assert warm.pending_tools == cold.pending_tools and warm.queue_error == cold.queue_error
    assert turns == cold_turns
    return warm


def test_the_source_holds_the_measured_note_summary_and_release():
    assert len(claude_background.REAPED.encode()) == REAPED_BYTES
    assert hashlib.sha256(claude_background.REAPED.encode()).hexdigest() == REAPED_SHA256
    assert claude_background.REAPED_SUMMARY == WORDS
    assert claude_background.REAPED_LINKED_VERSION == '2.1.331'
    assert claude_background.REAPED_VERSIONS == {  # the 2.1.317 carriers are unchanged
        ('queue-operation', 'enqueue'): {'2.1.317'}, ('user', 'task-notification'): {'2.1.317'}}


def test_the_envelope_is_read_by_its_fields_and_its_note_alone():
    notice = claude_background.queued_reaped_notice(killed())
    assert notice == claude_background.TaskNotice('killed', TASK, CALL, OUT)
    for text in (killed(note=claude_background.REAPED + ' '), killed(status='stopped'), killed(before=True),
                 killed(extra='<status>killed</status>\n'), killed().replace(f'<output-file>{OUT}</output-file>\n', ''),
                 killed(note='synthetic other note')):
        assert claude_background.queued_reaped_notice(text) is None
    # The linked completion and failure readers still never read a kill.
    assert claude_background.queued_task_notice(killed()) is None
    assert claude_background.linked_notice(killed()) is None


@pytest.mark.parametrize('kind', ['watch', 'ordinary'])
def test_the_measured_chain_ends_the_task_as_killed(tmp_path, kind):
    start, text = case(kind)
    rows = start + chain(text)
    path, state, background = read(tmp_path, rows)
    task = background.tasks[CALL if kind == 'watch' else SHELL_CALL]
    assert task.phase == 'ended' and task.terminal == 'killed' and not task.invalid
    assert state.pending_tools == () and state.active_tools == ()
    assert state.queue_error is None and state.queued == state.consumed == ()
    assert state.turn_open is False
    # A killed watch delivers nothing: the only input is the prompt that armed or started it.
    assert [entry.text for entry in claude.inputs(path)] == [start[0]['message']['content']]
    assert assert_cold_agrees(tmp_path, path, rows).pending_tools == ()


@pytest.mark.parametrize('kind', ['watch', 'ordinary'])
def test_each_row_of_the_chain_holds_until_the_carrier_proves_it(tmp_path, kind):
    start, text = case(kind)
    rows = chain(text)
    for end in (1, 2):
        _, state, background = read(tmp_path / str(end), start + rows[:end])
        assert state.queue_error, end
        assert background.tasks[CALL if kind == 'watch' else SHELL_CALL].terminal is None


def test_an_unrelated_background_task_keeps_running(tmp_path):
    start = ordinary_start() + ordinary_start(UNRELATED_CALL, UNRELATED_TASK, '/synthetic/other.output',
                                              'Run another job', second=3.5, prompt='prompt-other')
    start[3]['uuid'] = 'first-end'
    start[4]['parentUuid'] = 'first-end'
    rows = start + chain(killed(SHELL_TASK, SHELL_CALL, SHELL_OUT, SHELL_DESC), second=8)
    _, state, background = read(tmp_path, rows)
    assert background.tasks[SHELL_CALL].terminal == 'killed'
    assert background.tasks[UNRELATED_CALL].phase == 'pending' and background.tasks[UNRELATED_CALL].terminal is None
    assert state.pending_tools == ('Bash',) and state.queue_error is None


def near_miss(kind, fault):
    start, text = case(kind)
    task, call, output, description = ((TASK, CALL, OUT, DESC) if kind == 'watch'
                                       else (SHELL_TASK, SHELL_CALL, SHELL_OUT, SHELL_DESC))
    variants = {
        'wording': dict(note=claude_background.REAPED.replace('critically low', 'critically  low')),
        'note-extended': dict(note=claude_background.REAPED + ' Synthetic addition.'),
        'summary-description': dict(description='Another description'),
        'summary-words': dict(words='was stopped'),
        'status': dict(status='stopped'),
        'note-before-summary': dict(before=True),
        'output': dict(output='/synthetic/other.output'),
        'task-id': dict(task='synthunknown'),
        'call-id': dict(call='toolu_UnknownQuill'),
    }
    if fault in variants:
        fields = dict(task=task, call=call, output=output, description=description)
        fields.update(variants[fault])
        text = killed(**fields)
    rows = chain(text)
    enqueue, dequeue, carrier = rows[:3]
    if fault == 'release-333':
        start = [dict(entry, version=claude_background.REMEASURED) if 'version' in entry else entry
                 for entry in start]
        for entry in rows:
            if 'version' in entry:
                entry['version'] = claude_background.REMEASURED
    elif fault == 'carrier-release':
        carrier['version'] = claude_background.REMEASURED
    elif fault == 'no-dequeue':
        rows.remove(dequeue)
    elif fault == 'late-dequeue':
        rows.insert(1, row('attachment', 5.05, NEW, attachment=dict(type='total_tokens_reminder')))
    elif fault == 'remove-not-dequeue':
        rows[1] = queue('remove', 5.1, content=text, reason='delivered_to_agent')
    elif fault == 'carrier-first':
        rows[1], rows[2] = carrier, dequeue
    elif fault == 'versioned-enqueue':
        enqueue['version'] = NEW
    elif fault == 'foreign-enqueue':
        enqueue['sessionId'] = 'foreign-session'
    elif fault == 'undated-enqueue':
        enqueue['timestamp'] = enqueue['timestamp'].split('+')[0]
    elif fault == 'carrier-text':
        carrier['message']['content'] = text + '\n'
    elif fault == 'carrier-transcript-only':
        carrier['queueTranscriptOnly'] = True
    elif fault == 'carrier-harness-row':
        carrier['rowSource'] = 'harness'
    elif fault == 'sidechain-carrier':
        carrier['isSidechain'] = True
    elif fault == 'kill-before-ack':
        for entry, second in zip(rows[:3], (1.5, 1.6, 1.7)):
            entry['timestamp'] = row('user', second, NEW)['timestamp']
    elif fault == 'duplicate-carrier':
        rows.insert(3, dict(carrier, uuid='kill-carrier-again', timestamp=row('user', 5.3, NEW)['timestamp']))
    elif fault == 'duplicate-enqueue':
        rows.append(queue('enqueue', 8, content=text))
    elif fault == 'running-after':
        rows.insert(3, row('attachment', 5.25, NEW, attachment=dict(type='task_status', taskType='local_bash',
                                                                    taskId=task, status='running')))
    elif fault == 'resume-between':
        start.append(dict(type='derived-from', v=1, sessionId=SESSION,
                          sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'notice-pending':
        other = killed(task, call, output, description).replace('<status>killed</status>', '<status>completed</status>')
        rows.insert(0, queue('enqueue', 4.5, content=other.split('<note>')[0] + '</task-notification>'))
    return start, rows


FAULTS = ['wording', 'note-extended', 'summary-description', 'summary-words', 'status', 'note-before-summary',
          'output', 'task-id', 'call-id', 'release-333', 'carrier-release', 'no-dequeue', 'late-dequeue',
          'remove-not-dequeue', 'carrier-first', 'versioned-enqueue', 'foreign-enqueue', 'undated-enqueue',
          'carrier-text', 'carrier-transcript-only', 'carrier-harness-row', 'sidechain-carrier', 'kill-before-ack',
          'duplicate-carrier', 'duplicate-enqueue', 'running-after', 'resume-between', 'notice-pending']


@pytest.mark.parametrize('fault', FAULTS)
@pytest.mark.parametrize('kind', ['watch', 'ordinary'])
def test_a_near_miss_never_ends_the_task_and_holds(tmp_path, kind, fault):
    start, rows = near_miss(kind, fault)
    _, state, background = read(tmp_path, start + rows)
    task = background.tasks.get(CALL if kind == 'watch' else SHELL_CALL)
    if fault in ('duplicate-carrier', 'duplicate-enqueue'):
        # The first chain ended it; the duplicate is held as its own doubt, never a second end.
        assert task is not None and task.phase == 'ended' and task.terminal == 'killed'
        assert state.queue_error
    else:
        # A running status after the kill contradicts it: the task reads unknown again (its terminal kept only as
        # the conflict's evidence).
        assert task is None or task.phase != 'ended', fault
        assert state.pending_tools is None, fault


def test_a_command_named_call_is_not_read(tmp_path):
    start = ordinary_start(described=False)
    rows = chain(killed(SHELL_TASK, SHELL_CALL, SHELL_OUT, 'synthetic job'))
    _, state, background = read(tmp_path, start + rows)
    assert background.tasks[SHELL_CALL].terminal != 'killed'
    assert state.queue_error or state.pending_tools is None


def test_an_inexact_watch_arm_is_not_read(tmp_path):
    start = watch_start()
    start[2]['message']['content'][0]['content'] += ' Synthetic extra.'
    _, state, background = read(tmp_path, start + chain(killed()))
    assert background.tasks[CALL].terminal != 'killed'
    assert state.queue_error or state.pending_tools is None


def test_independent_queue_work_stays_held(tmp_path):
    start, text = case('ordinary')
    rows = chain(text)
    rows.insert(-1, queue('enqueue', 6.5, content='independent person input'))
    _, state, background = read(tmp_path, start + rows)
    assert background.tasks[SHELL_CALL].terminal == 'killed'
    assert state.queued == ('independent person input',)


def test_on_2317_the_note_is_still_read_by_its_own_carriers(tmp_path, monkeypatch):
    """2.1.317 keeps its own reading (BackgroundBash.notice with REAPED_VERSIONS); the task queue's chain never
    takes it there."""
    start = [dict(entry, version='2.1.317') if 'version' in entry else entry for entry in ordinary_start()]
    rows = [dict(entry, version='2.1.317') if 'version' in entry else entry
            for entry in chain(killed(SHELL_TASK, SHELL_CALL, SHELL_OUT, SHELL_DESC))]
    taken = []
    original = claude_background.TaskNoticeQueue.reaped_carrier
    monkeypatch.setattr(claude_background.TaskNoticeQueue, 'reaped_carrier',
                        lambda self, *args: taken.append(args) or original(self, *args))
    _, _, background = read(tmp_path, start + rows)
    assert background.tasks[SHELL_CALL].terminal == 'killed' and taken == []
    assert json.dumps(rows)  # the rows stay synthetic and serializable
