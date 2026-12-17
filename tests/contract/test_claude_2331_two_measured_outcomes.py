"""Generated records, Claude Code 2.1.331: two outcomes of an own background Bash, each measured once on a person's seat
(its structure alone: kinds, positions, parents and times), each delivered by the end-of-turn dequeue.

(1) The failed notice of a described call acknowledged with the native cwd hint. Its callback turn carried two
environment attachments, each after a tool result, before its timed end. (2) The 'No matches found' completion of a
described call acknowledged plainly, whose turn has no attachment.

Each settles only on its exact chain: one enqueue, the textless dequeue at the head, one carrier opening that slot and
parented to the preceding timed end, the call's own acknowledgement, and the slot's whole consumption to its own
timed end, inside one launch. Until then every prefix holds, and a later row that takes that proof away holds it
again. Nothing near either form, nor any other release, is read by it.
"""

import copy

import pytest

from quarterdeck import idle
from quarterdeck.harness import claude, claude_background as background

from .test_claude_2331_background import (SHELL_CALL, bash_notice, native_end, queue, row, standalone_task_callback,
                                          write)
from .test_claude_2331_notice_completion_forms import MEASURED, NO_MATCHES, OUTPUT, call_start
from .test_claude_enqueue_hold_expiry import carrier
from .test_claude_monitor_callback import agree, launch, reasons, seat_record

FAILED_HOLD = 'failed-bash-acknowledgement-unproved'
OWNER_HOLD = 'dequeued-bash-owner-unproved'
LATER = '2.1.333'


def plain(start):
    """The same described background call, acknowledged with no cwd hint."""
    acknowledgement = start[2]
    hint = acknowledgement['toolUseResult'].pop('backgroundCwdHint')
    block = acknowledgement['message']['content'][0]
    block['content'] = block['content'].removesuffix('\n' + hint)
    return start


def opened(form, *, described=True):
    """The call, its acknowledgement (cwd-hint or plain) and the timed turn end its notice's carrier names."""
    start = call_start('background', described=described)
    if form == 'plain':
        plain(start)
    start.append(native_end(5, 'synthetic-previous-end', start[-1]['uuid']))
    return start


def no_matches_text():
    return bash_notice(7, output=OUTPUT)[0]['content'].replace(MEASURED, NO_MATCHES)


def failed_text(code='1'):
    return bash_notice(7, output=OUTPUT)[0]['content'].replace('<status>completed', '<status>failed').replace(
        'completed (exit code 0)', f'failed with exit code {code}')


def environment(second, index, parent, **value):
    """An environment attachment of the measured shape: exactly a type, a list of changes and a snapshot."""
    attachment = dict(type='environment', changes=[dict(kind='synthetic')], snapshot=dict(cwd='/synthetic'))
    attachment.update(value)
    return row('attachment', second, uuid=f'synthetic-environment-{index}', parentUuid=parent, attachment=attachment)


def tool_round(second, index, parent, prompt_id):
    """One call of the callback turn and its own result."""
    call = f'synthetic-callback-tool-{index}'
    use = row('assistant', second, uuid=f'synthetic-callback-call-{index}', parentUuid=parent,
              message=dict(role='assistant', stop_reason='tool_use', content=[
                  dict(type='tool_use', id=call, name='Read', input=dict(file_path='/synthetic/input.txt'))]))
    done = row('user', second + .1, uuid=f'synthetic-callback-result-{index}', parentUuid=use['uuid'],
               sourceToolAssistantUUID=use['uuid'], promptId=prompt_id, message=dict(role='user', content=[
                   dict(type='tool_result', tool_use_id=call, content='synthetic', is_error=False)]))
    return [use, done]


def callback_rows(text, *, attachments):
    """Enqueue, dequeue, carrier; two tool rounds, the first ATTACHMENTS of them followed by an environment
    attachment; then the reply and the timed end."""
    enqueue, dequeue, head, reply, finish = standalone_task_callback(text)
    chain = [head]
    for index in (1, 2):
        chain += tool_round(7 + index * .3, index, chain[-1]['uuid'], head['promptId'])
        if index <= attachments:
            chain.append(environment(7 + index * .3 + .2, index, chain[-1]['uuid']))
    reply['parentUuid'] = chain[-1]['uuid']
    return [enqueue, dequeue, *chain, reply, finish]


def measured(form):
    if form == 'failed':
        return opened('hinted'), callback_rows(failed_text(), attachments=2)
    return opened('plain'), callback_rows(no_matches_text(), attachments=0)


def grown(tmp_path, start, rows):
    """Appended row by row under one saved launch, as a live record grows: every prefix holds, in state and inputs."""
    record = seat_record(tmp_path, start)
    launch(record, -1)
    for entry in rows[:-1]:
        write(record, [entry], 'a')
        state = claude.state(record)
        assert state.queue_error and idle.check(state) is not None
        assert reasons(claude.inputs(record))
    write(record, [rows[-1]], 'a')
    return record


def settled(tmp_path, record, rows, status):
    state, _, receipts = agree(tmp_path, record, rows, (-1,))
    assert state.queue_error is None and state.turn_open is False and idle.check(state) is None
    assert state.pending_tools == () and state.queued == state.consumed == ()
    assert not receipts.skipped
    reader = claude._Reader(record)
    assert reader.background.tasks[SHELL_CALL].terminal == status
    assert not reader.task_queue.causes


def held(tmp_path, record, rows, launches=(-1,)):
    """Never idle, never settled: the queue stays unresolved; or, where the record proves the notice's consumption
    inside the saved launch (a failed callback whose turn or end is unproved, as every such callback reads today), its
    hold is discharged and the task stays unended, its call active."""
    state, _, receipts = agree(tmp_path, record, rows, launches)
    reader = claude._Reader(record)
    task = reader.background.tasks.get(SHELL_CALL)
    assert idle.check(state) is not None
    if state.queue_error:
        assert reasons(receipts)
    else:
        assert task is None or task.terminal is None
        assert any(tool.name == 'Bash' for tool in state.active_tools)
    return reader


# -- each measured form settles at its whole consumption, never before --------------------------------------------

@pytest.mark.parametrize('form', ['failed', 'no-matches'])
def test_each_measured_form_settles_only_at_its_timed_end(tmp_path, form):
    start, rows = measured(form)
    record = grown(tmp_path, start, rows)
    settled(tmp_path, record, start + rows, 'failed' if form == 'failed' else 'completed')


@pytest.mark.parametrize('code', ['1', '2', '-9'])
def test_the_failed_form_reads_its_exit_code(tmp_path, code):
    start = opened('hinted')
    rows = callback_rows(failed_text(code), attachments=2)
    settled(tmp_path, grown(tmp_path, start, rows), start + rows, 'failed')


@pytest.mark.parametrize('attachments', [0, 1])
def test_the_failed_form_needs_no_environment_attachment(tmp_path, attachments):
    start = opened('hinted')
    rows = callback_rows(failed_text(), attachments=attachments)
    settled(tmp_path, grown(tmp_path, start, rows), start + rows, 'failed')


@pytest.mark.parametrize('form', ['failed', 'no-matches'])
def test_a_reading_cut_before_the_end_gives_no_credit(tmp_path, form):
    start, rows = measured(form)
    for cut in range(3, len(rows)):  # from the carrier to the row before the end
        record = seat_record(tmp_path / str(cut), start + rows[:cut])
        launch(record, -1)
        reader = held(tmp_path / str(cut), record, start + rows[:cut])
        if form == 'failed':
            assert reader.background.tasks[SHELL_CALL].terminal is None
        assert reader.task_queue.callback is not None or reader.task_queue.causes


@pytest.mark.parametrize('form', ['failed', 'no-matches'])
@pytest.mark.parametrize('later', ['duplicate-enqueue', 'second-carrier'])
def test_a_later_row_that_takes_the_proof_away_withdraws_the_credit(tmp_path, form, later):
    start, rows = measured(form)
    record = grown(tmp_path, start, rows)
    settled(tmp_path, record, start + rows, 'failed' if form == 'failed' else 'completed')
    text = rows[0]['content']
    extra = (queue(10, 'enqueue', content=text) if later == 'duplicate-enqueue'
             else carrier(10, text, rows[-1]['uuid'], 'synthetic-second-carrier'))
    write(record, [extra], 'a')
    reader = held(tmp_path / 'later', record, start + rows + [extra])
    assert (FAILED_HOLD if form == 'failed' else OWNER_HOLD) in reader.task_queue.causes


# -- one requirement broken: held, as before ----------------------------------------------------------------------

def broken(form, fault):
    start, rows = measured(form)
    text = rows[0]['content']
    head = rows[2]
    if fault == 'named-by-command':
        start[1]['message']['content'][0]['input'].pop('description')
    elif fault == 'other-release':
        for entry in start + rows:
            if 'version' in entry:
                entry['version'] = LATER
    elif fault == 'wrong-output':
        text = text.replace(OUTPUT, '/synthetic/other.output')
    elif fault == 'wrong-task':
        text = text.replace('<task-id>synthetic-shell', '<task-id>unowned-shell')
    elif fault == 'wrong-summary':
        text = text.replace('"Synthetic"', '"Unrelated"')
    elif fault == 'other-code':
        text = text.replace('exit code 1: No matches found', 'exit code 2: No matches found')
    elif fault == 'wrong-parent':
        head['parentUuid'] = 'synthetic-other-end'
    elif fault == 'undated-end':
        rows[-1]['timestamp'] = rows[-1]['timestamp'].split('+')[0]
    elif fault == 'carrier-text':
        head['message']['content'] = text + '\n'
    rows[0]['content'] = text
    if fault != 'carrier-text':
        head['message']['content'] = text
    if fault == 'duplicate-enqueue':
        rows.insert(1, dict(rows[0], timestamp=row('x', 7.005)['timestamp']))
    elif fault == 'person-ahead':
        rows.insert(0, queue(6, 'enqueue', content='Generated input still waiting.'))
    elif fault == 'foreign-dequeue':
        rows[1]['sessionId'] = 'foreign-session'
    elif fault == 'still-queued':
        del rows[1]
    elif fault == 'duplicate-carrier':
        again = copy.deepcopy(head)
        again['uuid'] = 'synthetic-callback-again'
        rows.insert(3, again)
    return start, rows


COMMON = ['named-by-command', 'other-release', 'wrong-output', 'wrong-task', 'wrong-summary', 'wrong-parent',
          'undated-end', 'carrier-text', 'duplicate-enqueue', 'person-ahead', 'foreign-dequeue', 'still-queued',
          'duplicate-carrier']


@pytest.mark.parametrize('fault', COMMON)
def test_the_failed_form_holds_short_of_its_exact_chain(tmp_path, fault):
    start, rows = broken('failed', fault)
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    reader = held(tmp_path, record, start + rows)
    task = reader.background.tasks.get(SHELL_CALL)
    assert task is None or task.terminal is None


@pytest.mark.parametrize('fault', [*COMMON, 'other-code'])
def test_the_no_matches_form_holds_short_of_its_exact_chain(tmp_path, fault):
    start, rows = broken('no-matches', fault)
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    reader = held(tmp_path, record, start + rows)
    if fault not in ('undated-end', 'duplicate-carrier'):  # these break the proof only after the carrier
        task = reader.background.tasks.get(SHELL_CALL)
        assert task is None or task.terminal is None


def test_a_reading_outside_its_launch_holds(tmp_path):
    for form in ('failed', 'no-matches'):
        start, rows = measured(form)
        record = seat_record(tmp_path / form, start + rows)
        launch(record, 8)  # a launch inside the consumption span: its evidence does not lie within one launch
        held(tmp_path / form, record, start + rows, (8,))


@pytest.mark.parametrize('case', ['other-keys', 'changes-null', 'changes-of-text', 'snapshot-list', 'other-version'])
def test_only_the_measured_environment_attachment_continues_the_callback(tmp_path, case):
    start = opened('hinted')
    rows = callback_rows(failed_text(), attachments=1)
    attachment = next(entry for entry in rows if entry['type'] == 'attachment')
    value = attachment['attachment']
    if case == 'other-keys':
        value['extra'] = 'synthetic'
    elif case == 'changes-null':
        value['changes'] = None
    elif case == 'changes-of-text':
        value['changes'] = ['synthetic']
    elif case == 'snapshot-list':
        value['snapshot'] = []
    elif case == 'other-version':
        attachment['version'] = LATER
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    reader = held(tmp_path, record, start + rows)
    assert reader.background.tasks[SHELL_CALL].terminal is None


# -- the neighbouring forms read as before -------------------------------------------------------------------------

def test_an_environment_attachment_holds_in_the_plain_failed_callback(tmp_path):
    """The plain failed form keeps today's attachments: an environment attachment ends its proof."""
    start = opened('plain')
    rows = callback_rows(failed_text(), attachments=1)
    record = seat_record(tmp_path, start + rows)
    launch(record, -1)
    reader = held(tmp_path, record, start + rows)
    assert reader.background.tasks[SHELL_CALL].terminal is None
    assert any(hold.cause == 'task-callback-end-unproved' for hold in reader.task_queue.holds.values())


def test_the_plain_failed_form_without_an_attachment_settles_as_before(tmp_path):
    start = opened('plain')
    rows = callback_rows(failed_text(), attachments=0)
    settled(tmp_path, grown(tmp_path, start, rows), start + rows, 'failed')


def test_the_shared_readers_are_not_widened(tmp_path):
    """failed_ack and the projected native end keep their own forms: neither reads the two new ones."""
    hinted = claude._Reader(seat_record(tmp_path / 'hinted', opened('hinted'))).background
    task = hinted.tasks[SHELL_CALL]
    assert task.absorption_ack is not None and task.bash_ack is None and task.timeout_ack is None
    assert background.BackgroundBash.failed_ack(task) is None
    assert hinted.native_linked_form(task, failed_text()) is None
    plain_reader = claude._Reader(seat_record(tmp_path / 'plain', opened('plain'))).background
    task = plain_reader.tasks[SHELL_CALL]
    assert task.bash_ack is not None and task.absorption_ack is None
    assert plain_reader.native_linked_form(task, no_matches_text()) is None
