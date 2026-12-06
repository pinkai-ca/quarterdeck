"""Five crew-measured native forms, recreated without native identities or content."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from quarterdeck.harness import claude
from quarterdeck.harness.claude_background import LINKED_VERSION, RESUME_STOPPED
from tests.compaction_shapes import claude_reminder_turn
from tests.contract import test_claude_own_watch as watch_shape
from tests.unit.test_claude_background_ordinary import AT, CALL, TASK, call, ended, initial, notice, prompt, read, result, row, text
from tests.unit.test_claude_monitor_notice import MONITOR_TASK, monitor_started


def load(name):
    path = Path(__file__).parents[1] / 'fixtures/claude/2.1.317/record-forms.json'
    return json.loads(path.read_text())[name]


@pytest.mark.parametrize('blocks', [False, True])
def test_meta_text_between_ends_preserves_the_original_turn_and_receipt(tmp_path, blocks):
    session = 'synthetic-reminder'
    rows = claude_reminder_turn(AT, session, blocks=blocks)
    path, _ = read(tmp_path, rows, name=f'{session}.jsonl')
    state, turns = claude.read(path)
    assert state.turn_open is False and len(turns) == 1
    assert list(state.completed_turns) == turns
    assert state.last_input_at == AT
    assert [item.text for item in claude.inputs(path)] == ['Synthetic handoff request']
    assert claude.person_inputs(path, ()) == [AT]
    close = claude.ClaudeHarness.closed_for_refresh(state, LINKED_VERSION)
    assert close.input_at == AT and close.turn == turns[0] and close.tail_clear


@pytest.mark.parametrize('blocks', [False, True])
def test_a_lone_meta_reminder_opens_an_accountable_program_turn_without_input(tmp_path, blocks):
    session = 'synthetic-reminder'
    rows = claude_reminder_turn(AT, session, blocks=blocks)
    reminder = dict(rows[2], parentUuid=None)
    path, state = read(tmp_path, [reminder], name=f'{session}.jsonl')
    assert state.turn_open is True
    assert state.last_input_at is None and not state.completed_turns
    assert claude.person_inputs(path, ()) == [] and list(claude.inputs(path)) == []

    with path.open('a') as stream:
        stream.writelines(json.dumps(row) + '\n' for row in rows[3:])
    state, turns = claude.read(path)
    assert state.turn_open is False and len(turns) == 1 and list(state.completed_turns) == turns
    assert turns[0].input == '' and state.last_input_at is None
    assert claude.ClaudeHarness.closed_for_refresh(state, LINKED_VERSION) is None

    at = AT + timedelta(seconds=len(rows))
    later = dict(rows[0], uuid='later-person-input', parentUuid=rows[-1]['uuid'], timestamp=at.isoformat(),
                 message=dict(role='user', content='Synthetic later person input'))
    with path.open('a') as stream:
        stream.write(json.dumps(later) + '\n')
    assert claude.state(path).last_input_at == at and claude.state(path).turn_open is True
    assert claude.person_inputs(path, ()) == [at]
    assert [item.text for item in claude.inputs(path)] == ['Synthetic later person input']


@pytest.mark.parametrize('before_duration', [True, False])
def test_a_reminder_without_a_later_end_is_in_progress_or_unproved(tmp_path, before_duration):
    session = 'synthetic-reminder'
    rows = claude_reminder_turn(AT, session, thinking=False, prefix=True)
    path, state = read(tmp_path, rows[:-1] if before_duration else rows, name=f'{session}.jsonl')
    assert state.turn_open is before_duration and not state.completed_turns
    assert claude.ClaudeHarness.closed_for_refresh(state, LINKED_VERSION) is None


@pytest.mark.parametrize('fault', [None, 'other-parent', 'earlier-time', 'premature-duration'])
def test_watch_callback_requires_its_own_later_end_after_a_linked_reminder(tmp_path, fault):
    prefix = watch_shape.started_watch() + watch_shape.standalone_watch_callback()[:-2]
    parent = prefix[-1]
    at = datetime.fromisoformat(parent['timestamp']) + timedelta(milliseconds=1)
    rows = claude_reminder_turn(at, watch_shape.SESSION, parent=parent['uuid'], input_row=False,
                                prefix=fault == 'premature-duration')
    if fault == 'other-parent':
        rows[1]['parentUuid'] = parent['uuid']
    elif fault == 'earlier-time':
        rows[1]['timestamp'] = (at - timedelta(milliseconds=1)).isoformat()
    path = watch_shape.record(tmp_path, prefix + rows)
    state, turns = claude.read(path)
    assert state.last_input_at.isoformat() == watch_shape.stamp(4.1)
    assert len(turns) == 2 and state.turn_open is False
    if fault is None:
        assert state.completed_turns[-1] == turns[-1]
    else:
        assert turns[-1] not in state.completed_turns
        assert claude.ClaudeHarness.closed_for_refresh(state, LINKED_VERSION) is None


def test_textless_dequeue_consumes_the_adjacent_timed_notice_and_preserves_receipt(tmp_path):
    record, state = read(tmp_path, load('textless-dequeue'))
    assert state.queued == ()
    receipts = [item for item in claude.inputs(record) if item.text.startswith('<task-notification>')]
    assert len(receipts) == 1 and receipts[0].kind == 'consumed'
    assert receipts[0].at == AT + timedelta(seconds=4)
    assert receipts[0].consumed_at == AT + timedelta(seconds=4.1)


@pytest.mark.parametrize('fault', ['version', 'same-time', 'older-time', 'late', 'missing-time',
                                  'intervening-enqueue', 'intervening-remove', 'ordinary-input', 'malformed'])
def test_textless_dequeue_requires_the_exact_measured_relation(tmp_path, fault):
    rows = load('textless-dequeue')
    if fault == 'version':
        for entry in rows: entry['version'] = '2.1.399'
    elif fault in ('same-time', 'older-time', 'late'):
        seconds = {'same-time': 4, 'older-time': 3.9, 'late': 5.001}[fault]
        rows[-1]['timestamp'] = (AT + timedelta(seconds=seconds)).isoformat()
    elif fault == 'missing-time':
        del rows[-1]['timestamp']
    elif fault.startswith('intervening-'):
        operation = fault.removeprefix('intervening-')
        rows.insert(-1, row('queue-operation', 4.05, operation=operation, content='synthetic different input'))
    elif fault == 'ordinary-input': rows[-2]['content'] = 'synthetic ordinary input'
    elif fault == 'malformed': rows[-2]['content'] = '<task-notification>synthetic malformed'
    _, state = read(tmp_path, rows)
    assert state.queued


def test_textless_dequeue_does_not_reconsume_a_notice_already_taken_by_a_user(tmp_path):
    rows = load('textless-dequeue')
    rows.insert(-1, notice('user', 4.05))
    record, state = read(tmp_path, rows)
    assert state.queued == ()
    receipts = [item for item in claude.inputs(record) if item.text.startswith('<task-notification>')]
    assert len(receipts) == 1
    assert receipts[0].consumed_at == AT + timedelta(seconds=4.05)


def test_terminal_notice_between_call_and_handle_result_ends_the_matching_task(tmp_path):
    record, state = read(tmp_path, load('notice-before-result'))
    assert state.pending_tools == () and state.active_tools == ()
    task = claude._Reader(record).background.tasks[CALL]
    assert task.started == AT + timedelta(seconds=2)
    assert task.called_at == AT + timedelta(seconds=1)
    assert task.latest == AT + timedelta(seconds=1.5)
    assert task.terminal == 'failed' and not task.invalid


def test_terminal_notice_before_the_call_still_invalidates_the_task(tmp_path):
    rows = load('notice-before-result')
    rows[2]['timestamp'] = (AT + timedelta(seconds=.5)).isoformat()
    _, state = read(tmp_path, rows)
    assert state.pending_tools is None


def test_failed_background_invocation_with_string_result_creates_no_task(tmp_path):
    record, state = read(tmp_path, load('background-error-string'))
    assert state.pending_tools == () and state.active_tools == ()
    reader = claude._Reader(record)
    assert not reader.background.tasks and not reader.background.unknown_calls


@pytest.mark.parametrize('fault', ['not-error', 'unmeasured', 'missing-version', 'time-before-call', 'handle'])
def test_failed_background_result_requires_the_measured_complete_failure_shape(tmp_path, fault):
    rows = load('background-error-string')
    if fault == 'not-error': rows[2]['message']['content'][0]['is_error'] = False
    elif fault == 'unmeasured':
        for entry in rows: entry['version'] = '2.1.399'
    elif fault == 'missing-version': del rows[2]['version']
    elif fault == 'time-before-call': rows[2]['timestamp'] = AT.isoformat()
    elif fault == 'handle': rows[2]['toolUseResult'] = {'backgroundTaskId': TASK}
    _, state = read(tmp_path, rows)
    assert state.pending_tools is None


def test_taskstop_of_known_monitor_never_becomes_an_unbound_bash_stop(tmp_path):
    record, state = read(tmp_path, load('monitor-stop'))
    assert state.pending_tools == ()
    background = claude._Reader(record).background
    assert MONITOR_TASK in background.stopped_monitors and not background.unbound


def test_monitor_stop_does_not_end_another_background_command(tmp_path):
    chain = load('monitor-stop')[1:]
    for entry in chain:
        entry['timestamp'] = (datetime.fromisoformat(entry['timestamp']) + timedelta(seconds=4)).isoformat()
    rows = initial() + [prompt(4)] + chain
    _, state = read(tmp_path, rows)
    assert state.pending_tools == ('Bash',)


def test_a_monitor_stop_with_no_known_monitor_stays_unknown(tmp_path):
    rows = load('monitor-stop')
    del rows[1:3]
    _, state = read(tmp_path, rows)
    assert state.pending_tools is None


def test_old_resume_stopped_task_ends_by_relaunch_without_claiming_completion(tmp_path):
    record, state = read(tmp_path, load('old-resume-stopped'))
    assert state.pending_tools is None
    reader = claude._Reader(record)
    projection = list(reader.background.task_states(AT + timedelta(seconds=10)))
    assert projection[0].phase == 'ended-by-relaunch' and projection[0].terminal is None
    assert reader.state(launched_at=AT + timedelta(seconds=10)).pending_tools == ()
    assert reader.background.tasks[CALL].phase == 'unknown'
    assert reader.state().pending_tools is None


@pytest.mark.parametrize('version', ['2.1.317', '2.1.325'])
def test_old_pending_command_ends_by_measured_program_exit(tmp_path, version):
    rows = initial()
    for entry in rows: entry['version'] = version
    record, state = read(tmp_path, rows)
    assert state.pending_tools == ('Bash',)
    reader = claude._Reader(record)
    assert list(reader.background.task_states(AT + timedelta(seconds=10)))[0].phase == 'ended-by-relaunch'
    assert reader.state(launched_at=AT + timedelta(seconds=10)).pending_tools == ()


@pytest.mark.parametrize('fault', ['no-launch', 'new-command', 'new-result', 'new-running', 'unclassified-notice'])
def test_relaunch_never_settles_unproved_or_current_work(tmp_path, fault):
    rows = load('old-resume-stopped');launch = AT + timedelta(seconds=10)
    if fault == 'no-launch': launch = None
    elif fault == 'new-command': launch = AT + timedelta(seconds=1)
    elif fault == 'new-result': rows[2]['timestamp'] = (AT + timedelta(seconds=11)).isoformat()
    elif fault == 'new-running': rows.append(row('attachment', 11, attachment=dict(type='task_status', taskId=TASK, taskType='local_bash', status='running')))
    elif fault == 'unclassified-notice': rows[-1]['message']['content'] = text(status='stopped', note=True)
    record, _ = read(tmp_path, rows)
    assert claude._Reader(record).state(launched_at=launch).pending_tools != ()


@pytest.mark.parametrize('current', [False, True])
@pytest.mark.parametrize('kind', ['Bash', 'Monitor', 'synthetic-unmeasured-kind'])
def test_only_an_old_invalid_measured_bash_task_ends_by_relaunch(tmp_path, current, kind):
    rows = initial()
    malformed = ('<task-notification><task-id>' + TASK + '</task-id>'
                 '<summary>synthetic unparsed notice</summary></task-notification>')
    rows.append(row('user', 4, origin=dict(kind='task-notification'),
                    message=dict(role='user', content=malformed)))
    record, native = read(tmp_path, rows)
    assert native.pending_tools is None
    reader = claude._Reader(record)
    task = reader.background.tasks[CALL]
    assert task.invalid and task.evidence_errors == ('unparsed-task-notification',)
    task.kind = kind
    launch = AT + timedelta(seconds=1 if current else 10)
    projected = list(reader.background.task_states(launch))[0]
    if not current and kind == 'Bash':
        assert projected.phase == 'ended-by-relaunch-after-unreadable-evidence'
        assert projected.terminal is None and projected.invalid
        assert projected.evidence_errors == ('unparsed-task-notification',)
        assert reader.state(launched_at=launch).pending_tools == ()
    else:
        assert projected.phase == 'unknown'
        assert reader.state(launched_at=launch).pending_tools is None
    assert task.phase == 'unknown' and task.invalid


def test_old_invalid_bash_with_running_evidence_after_relaunch_stays_held(tmp_path):
    rows = initial()
    malformed = ('<task-notification><task-id>' + TASK + '</task-id>'
                 '<summary>synthetic unparsed notice</summary></task-notification>')
    rows.append(row('user', 4, origin=dict(kind='task-notification'),
                    message=dict(role='user', content=malformed)))
    rows.append(row('attachment', 11, attachment=dict(
        type='task_status', taskId=TASK, taskType='local_bash', status='running')))
    record, _ = read(tmp_path, rows)
    reader = claude._Reader(record)
    launch = AT + timedelta(seconds=10)
    projected = list(reader.background.task_states(launch))[0]
    assert projected.called_at < launch < projected.other_evidence_at
    assert projected.invalid and projected.phase == 'unknown'
    assert reader.state(launched_at=launch).pending_tools is None


UNPARSED = ('<task-notification><task-id>' + TASK + '</task-id>'
            '<summary>synthetic unparsed notice</summary></task-notification>')


def unparsed(carrier, second):
    if carrier in ('enqueue', 'remove'):
        return row('queue-operation', second, operation=carrier, content=UNPARSED)
    if carrier == 'user':
        return row('user', second, origin=dict(kind='task-notification'), message=dict(role='user', content=UNPARSED))
    return row('attachment', second, attachment=dict(type='queued_command', commandMode='task-notification',
                                                     origin=dict(kind='task-notification'), prompt=UNPARSED))


def held_at(tmp_path, rows, launch):
    record, _ = read(tmp_path, rows)
    reader = claude._Reader(record)
    [projected] = list(reader.background.task_states(launch))
    return projected, reader.state(launched_at=launch)


# The ruling: anything seen after the relaunch holds the task. A dated row is read at its time; a row the reader
# cannot date may be from after the launch, so it holds the task too.
@pytest.mark.parametrize('carrier', ['user', 'enqueue', 'attachment'])
def test_an_unparsed_notice_after_the_relaunch_holds_the_task(tmp_path, carrier):
    launch = AT + timedelta(seconds=10)
    projected, state = held_at(tmp_path, initial() + [unparsed(carrier, 11)], launch)
    assert projected.phase == 'unknown' and projected.invalid
    assert projected.called_at < launch < projected.other_evidence_at, 'a dated row is read at its own time'
    assert state.pending_tools is None


@pytest.mark.parametrize('carrier', ['user', 'enqueue', 'attachment'])
def test_an_unparsed_notice_the_reader_cannot_date_holds_the_task(tmp_path, carrier):
    late = unparsed(carrier, 11)
    del late['timestamp']
    projected, state = held_at(tmp_path, initial() + [late], AT + timedelta(seconds=10))
    assert projected.phase == 'unknown' and projected.invalid
    assert state.pending_tools is None


@pytest.mark.parametrize('carrier', ['user', 'enqueue', 'attachment'])
@pytest.mark.parametrize('status', ['completed', 'running'])
def test_a_parsed_notice_the_reader_cannot_date_holds_the_task(tmp_path, carrier, status):
    timeless = notice(carrier, 11, status=status)
    del timeless['timestamp']
    projected, state = held_at(tmp_path, initial() + [timeless], AT + timedelta(seconds=10))
    assert projected.phase == 'unknown' and projected.invalid
    assert state.pending_tools is None


def test_an_unparsed_notice_dated_before_the_relaunch_still_lets_the_old_task_end_by_it(tmp_path):
    launch = AT + timedelta(seconds=10)
    projected, state = held_at(tmp_path, initial() + [unparsed('user', 4)], launch)
    assert projected.phase == 'ended-by-relaunch-after-unreadable-evidence'
    assert projected.other_evidence_at == AT + timedelta(seconds=4) and state.pending_tools == ()
