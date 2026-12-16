"""Generated records, Claude Code 2.1.331: an explicitly backgrounded Bash call that exits nonzero is settled only by
its own exact chain, the measured sequence: its call, its acknowledgement naming its task, a linked failed-bash
enqueue, a textless dequeue, the native failed notice and its owned reply. Anything less stays held, as before."""

import copy
import json

import pytest

from quarterdeck.harness import claude

from . import test_claude_2331_background as bash
from .test_claude_2331_background import (SHELL_CALL, assert_notice_readings_agree, fixture, native_end, queue,
                                          standalone_task_callback, write)
from .test_claude_held_background_notices import ordinary

HOLD = 'failed-bash-acknowledgement-unproved'


def failed_payload(sequence, code='3'):
    return sequence[0]['content'].replace('<status>completed', '<status>failed').replace(
        'completed (exit code 0)', f'failed with exit code {code}')


def record_of(tmp_path, start, rows):
    """Appended row by row, as a live record grows, then read whole and cold: both readings must agree."""
    record = fixture(tmp_path, start)
    for entry in rows[:-1]:
        write(record, [entry], 'a')
        claude.state(record)
        claude.inputs(record)
    with record.open('a') as stream:
        stream.write(json.dumps(rows[-1]))
    assert claude.state(record).queue_error  # the last row unterminated: nothing settles yet
    with record.open('a') as stream:
        stream.write('\n')
    return record


@pytest.mark.parametrize('code', ['3', '1', '-9', '255'])
def test_the_measured_sequence_settles_the_failed_task_once(tmp_path, code):
    start, sequence = ordinary()
    task = claude._Reader(fixture(tmp_path / 'ack', start)).background.tasks[SHELL_CALL]
    assert task.bash_ack is not None and task.timeout_ack is None  # the explicit background form
    start.append(native_end(5, 'synthetic-previous-end', start[-1]['uuid']))
    rows = standalone_task_callback(failed_payload(sequence, code))
    record = record_of(tmp_path, start, rows)
    state, receipts = assert_notice_readings_agree(tmp_path, record, start + rows)
    assert state.queue_error is None and state.turn_open is False and not receipts.skipped
    assert state.pending_tools == () and state.queued == state.consumed == ()
    reader = claude._Reader(record)
    assert reader.background.tasks[SHELL_CALL].terminal == 'failed'
    assert not reader.task_queue.holds


@pytest.mark.parametrize('code', ['0', '-0'])
def test_a_failed_notice_with_zero_exit_leaves_the_task_unknown(tmp_path, code):
    start, sequence = ordinary()
    start.append(native_end(5, 'synthetic-previous-end', start[-1]['uuid']))
    rows = standalone_task_callback(failed_payload(sequence, code))
    record = fixture(tmp_path, start)
    for entry in rows:
        write(record, [entry], 'a')
        claude.state(record)
        claude.inputs(record)
    state, _ = assert_notice_readings_agree(tmp_path, record, start + rows)
    background = claude._Reader(record).background
    task = background.tasks[SHELL_CALL]
    assert task.phase == 'unknown' and task.terminal is None
    assert not background.native_ended(task)
    assert state.pending_tools is None


@pytest.mark.parametrize('fault', ['missing-ack', 'wrong-task', 'wrong-call', 'wrong-summary', 'wrong-output',
                                   'duplicate-notice', 'named-by-command', 'wrong-dequeue', 'carrier-mismatch',
                                   'wrong-parent', 'wrong-end-parent', 'undated-end', 'resume', 'competing-dequeue'])
def test_anything_short_of_the_exact_chain_stays_held(tmp_path, fault):
    start, sequence = ordinary()
    payload = failed_payload(sequence)
    if fault == 'missing-ack':
        start[2]['toolUseResult'].pop('backgroundTaskId')  # no native acknowledgement of a task
    elif fault == 'wrong-task':
        payload = payload.replace(f'<task-id>{bash.SHELL}</task-id>', '<task-id>bsynthwrong</task-id>')
    elif fault == 'wrong-call':
        payload = payload.replace(f'<tool-use-id>{SHELL_CALL}</tool-use-id>',
                                  '<tool-use-id>toolu_synthetic_other</tool-use-id>')
    elif fault == 'wrong-summary':
        payload = payload.replace('"Synthetic"', '"Unrelated"')
    elif fault == 'wrong-output':
        payload = payload.replace('/synthetic/shell.output', '/synthetic/wrong.output')
    elif fault == 'named-by-command':
        start[1]['message']['content'][0]['input'].pop('description')  # its failed form is not measured
    start.append(native_end(5, 'synthetic-previous-end', start[-1]['uuid']))
    if fault == 'resume':  # before the turn's end, as the timed-out form's test places it
        start.insert(-1, bash.metadata('derived-from', sessions=[dict(type='claude_code_session', id=bash.SESSION,
                                                                      via='resume')]))
    rows = standalone_task_callback(payload)
    if fault == 'duplicate-notice':
        again = copy.deepcopy(rows[2])
        again['uuid'] = 'synthetic-callback-again'
        rows.insert(3, again)
    elif fault == 'wrong-dequeue':
        rows[1]['sessionId'] = 'foreign-session'
    elif fault == 'carrier-mismatch':
        rows[2]['message']['content'] += '\n'
    elif fault == 'wrong-parent':
        rows[2]['parentUuid'] = 'other-turn-end'
    elif fault == 'wrong-end-parent':
        rows[-1]['parentUuid'] = 'other-reply'
    elif fault == 'undated-end':
        rows[-1]['timestamp'] = rows[-1]['timestamp'].split('+')[0]
    elif fault == 'competing-dequeue':
        rows.insert(0, queue(6, 'enqueue', content='independent person input'))
    record = record_of(tmp_path, start, rows)
    state, receipts = assert_notice_readings_agree(tmp_path, record, start + rows)
    task = claude._Reader(record).background.tasks.get(SHELL_CALL)
    assert state.queue_error and receipts.skipped  # held, as before this change
    assert task is None or task.terminal is None


def test_the_timed_out_form_and_the_completed_form_read_as_before(tmp_path):
    from quarterdeck.harness import claude_background
    start, sequence = ordinary()
    reader = claude._Reader(fixture(tmp_path, start)).background
    task = reader.tasks[SHELL_CALL]
    assert claude_background.BackgroundBash.failed_ack(task) is task.bash_ack
    timed = copy.copy(task)
    timed.timeout_ack = task.bash_ack
    timed.bash_ack = None
    assert claude_background.BackgroundBash.failed_ack(timed) is timed.timeout_ack  # the timed-out form first
    watch = copy.copy(task)
    watch.bash_ack = None
    assert claude_background.BackgroundBash.failed_ack(watch) is None  # no absorbed or watch acknowledgement
