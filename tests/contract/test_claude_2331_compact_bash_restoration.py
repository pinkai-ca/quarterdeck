"""Generated 2.1.331 manual compaction rows for two ordinary Bash tasks and their later completion notices."""
from dataclasses import replace
import json

import pytest

from quarterdeck.harness import claude, claude_record, json_record
from tests.contract.test_claude_2331_notice_comparisons import reading, rows, saved

NAME = 'notice-compact-restore'
LAUNCHES = (-29.354456,)
HELD = 'dequeued-bash-owner-unproved'


def calls(prefix):
    return {block['id']: block['input'] for row in prefix if row['type'] == 'assistant'
            for block in row['message']['content'] if block.get('type') == 'tool_use' and block['name'] == 'Bash'}


def statuses(prefix):
    return [row['attachment'] for row in prefix
            if row['type'] == 'attachment' and row['attachment']['type'] == 'task_status']


def boundary(prefix):
    return next(row for row in prefix if row.get('subtype') == 'compact_boundary')


def test_the_restoration_writes_each_field_in_its_own_native_form():
    prefix = rows(NAME)
    first, second = statuses(prefix)
    made = calls(prefix)
    short, long = (made[status['shell']['toolUseId']] for status in (first, second))
    assert first['shell']['command'] == ' '.join(short['command'].split()) != short['command']
    assert first['description'] == ' '.join(short['description'].split()) != short['description']
    normalized = ' '.join(long['command'].split())
    assert len(normalized) == 559
    assert second['shell']['command'] == normalized[:500] + '… [+59 chars]'
    assert second['description'] == long['description']


@pytest.mark.parametrize('end', [118, 133])
def test_compacted_tasks_complete_through_their_own_notices(tmp_path, end):
    state, holds = reading(tmp_path, rows(NAME, end), LAUNCHES)
    assert state.turn_open is False and state.queue_error is None, holds


def test_restoration_leaves_both_tasks_pending_until_the_notices_arrive(tmp_path, monkeypatch):
    prefix = rows(NAME)
    stop = max(i for i, row in enumerate(prefix) if row.get('attachment', {}).get('type') == 'task_status') + 1
    record = saved(tmp_path / 'warm', prefix[:stop], LAUNCHES)
    calls = [status['shell']['toolUseId'] for status in statuses(prefix)]
    initial = claude.state(record)
    claude.inputs(record)
    assert initial.queue_error is None and [tool.name for tool in initial.active_tools] == ['Bash', 'Bash']
    tasks = claude._Reader(record).background.tasks
    assert [(tasks[call].phase, tasks[call].terminal) for call in calls] == [('pending', None)] * 2

    for row in prefix[stop:]:
        with record.open('a') as stream:
            stream.write(json.dumps(row) + '\n')
        claude.read(record)
        claude.inputs(record)
    warm, turns = claude.read(record)
    receipts = claude.inputs(record)
    assert warm.queue_error is None and warm.active_tools == ()
    tasks = claude._Reader(record).background.tasks
    assert [(tasks[call].phase, tasks[call].terminal) for call in calls] == [('ended', 'completed')] * 2

    def full_read(*_args):
        raise claude_record.CompatibilityRefusal('generated whole reader comparison')

    json_record.release(record)
    monkeypatch.setattr(claude_record, '_scan_layout', full_read)
    cold, cold_turns = claude.read(record)
    assert replace(warm, last_write=cold.last_write) == cold and turns == cold_turns
    assert claude.inputs(record) == receipts and claude.inputs(record).diagnostics() == receipts.diagnostics()


def variant(how):
    prefix = rows(NAME)
    first, second = statuses(prefix)
    call = calls(prefix)[first['shell']['toolUseId']]
    compact = boundary(prefix)
    status_row = next(row for row in prefix if row.get('attachment') is first)
    if how == 'changed-command':
        first['shell']['command'] = first['shell']['command'].replace('cA 0', 'cA 1')
    elif how == 'raw-command':
        first['shell']['command'] = call['command']
    elif how == 'changed-description':
        first['description'] += '!'
    elif how == 'raw-description':
        first['description'] = call['description']
    elif how == 'other-call':
        first['shell']['toolUseId'] = second['shell']['toolUseId']
    elif how == 'other-output':
        first['outputFilePath'] = second['outputFilePath']
    elif how == 'non-ascii-command':
        call['command'] = call['command'].replace('A-done', 'A-doné')
        first['shell']['command'] = first['shell']['command'].replace('A-done', 'A-doné')
    elif how == 'non-ascii-description':
        call['description'] += 'é'
        first['description'] += 'é'
    elif how == 'control-command':
        call['command'] += '\x1b'
    elif how == 'control-description':
        call['description'] += '\x7f'
    elif how == 'tab-command':
        call['command'] = call['command'].replace(' ', '\t', 1)
    elif how == 'newline-description':
        call['description'] += '\n'
    elif how == 'undescribed':
        del call['description']
        first['description'] = first['shell']['command']
    elif how == 'unproved-acknowledgement':
        ack = next(row['toolUseResult'] for row in prefix if isinstance(row.get('toolUseResult'), dict)
                   and row['toolUseResult'].get('backgroundTaskId') == first['taskId'])
        ack['isImage'] = True
    elif how == 'wrong-command-count':
        second['shell']['command'] = second['shell']['command'].replace('[+59 chars]', '[+58 chars]')
    elif how == 'description-truncation':
        call['description'] = 'a' * 201
        first['description'] = 'a' * 200 + '… [+1 chars]'
    elif how == 'extra-attachment-field':
        first['unmeasured'] = True
    elif how == 'extra-shell-field':
        first['shell']['unmeasured'] = True
    elif how == 'nonempty-delta':
        first['deltaSummary'] = 'Synthetic delta'
    elif how in ('auto', 'reactive'):
        compact['compactMetadata']['trigger'] = how
    elif how == 'unversioned-boundary':
        del compact['version']
    elif how == 'other-boundary-version':
        compact['version'] = '2.1.333'
    elif how == 'other-carrier-version':
        status_row['version'] = '2.1.333'
    elif how == 'before-compaction':
        prefix.remove(status_row)
        prefix.insert(prefix.index(compact), status_row)
    return prefix


@pytest.mark.parametrize('how', [
    'changed-command', 'raw-command', 'changed-description', 'raw-description', 'other-call', 'other-output',
    'non-ascii-command', 'non-ascii-description', 'control-command', 'control-description', 'tab-command',
    'newline-description', 'undescribed', 'unproved-acknowledgement', 'wrong-command-count', 'description-truncation',
    'extra-attachment-field', 'extra-shell-field', 'nonempty-delta', 'auto', 'reactive', 'unversioned-boundary',
    'other-boundary-version', 'other-carrier-version', 'before-compaction',
])
def test_every_other_restoration_stays_held(tmp_path, how):
    prefix = variant(how)
    first, second = statuses(prefix)
    status = second if how == 'wrong-command-count' else first
    record = saved(tmp_path / 'before-notice', prefix[:prefix.index(next(
        row for row in prefix if row.get('attachment') is status)) + 1], LAUNCHES)
    task = next(task for task in claude._Reader(record).background.tasks.values() if task.task == status['taskId'])
    assert task.terminal is None and 'unmeasured-or-conflicting-task-status' in task.evidence_errors
    state, holds = reading(tmp_path / 'after-notice', prefix, LAUNCHES)
    assert state.queue_error is not None and HELD in holds, (how, holds)
