"""Three Claude Code 2.1.331 memory-pressure kills queued together are settled item by item, each on its own proof.

Measured by structure on a person's seat (28 Dec 2026), and read in that count alone: three kills of root background
Bash tasks, the last of them the seat's own inbox watch, enqueued one after another into an empty queue, then three
bare dequeues one after another, which left it empty, then, on the very next rows, three recorded notice rows, each its
own row and prompt, each carrying one kill's text, in the order of the enqueues, each parented to the one before, and
one turn that answered them all and ended. A textless dequeue names no item, so each item's departure is proved only by
the count: all three left by the last dequeue (QueueLedger's QueueDrain). Each item then ends its task as killed only
on its own proof: its owner (the single chain's whole notice from the task's own acknowledgement, the task pending and
valid), its departure in the drain, and its own carrier in the chain. An item short of any of them holds alone; the
others are still proved. Two, four or any other count stays held. Rows are synthetic and recreate only measured
structure.
"""

from __future__ import annotations

import json

import pytest

from quarterdeck import human_wake
from quarterdeck.harness import claude, claude_background
from tests.contract.test_claude_own_watch import CALL, DESC, END, NEW, OUT, SESSION, TASK, queue, record, row
from tests.unit.test_claude_reaped_linked import killed, ordinary_start, watch_start
from tests.unit.test_human_wake_claude_validation import EXACT, desk  # noqa: F401 (the desk fixture)

JOBS = (
    ('toolu_ShellQuill', 'synthshell', '/synthetic/shell.output', 'Run the synthetic job'),
    ('toolu_OtherQuill', 'synthother', '/synthetic/other.output', 'Run another job'),
    ('toolu_ThirdQuill', 'synththird', '/synthetic/third.output', 'Run a third job'),
    ('toolu_FourthQuill', 'synthfourth', '/synthetic/fourth.output', 'Run a fourth job'),
)
WATCH = (CALL, TASK, OUT, DESC)
SECOND = 30  # the batch's first enqueue, after every start


def starts(count, *, watch=False):
    """Typed prompts each starting one explicit background Bash call with its exact plain acknowledgement, each turn
    ended; with WATCH, the seat's own inbox watch armed first. The last turn's end is END, the batch's first parent.
    Returns the rows and the jobs in batch order (the watch last, as measured)."""
    rows, jobs = [], list(JOBS[:count - 1 if watch else count])
    previous = None
    if watch:
        rows = watch_start()
        rows[-1]['uuid'] = previous = 'end-watch'
    for number, (call, task, output, description) in enumerate(jobs):
        part = ordinary_start(call, task, output, description, second=4 + number * 4, prompt=f'prompt-{number}')
        if previous is not None:
            part[0]['parentUuid'] = previous
        part[3]['uuid'] = previous = f'end-{number}'
        rows += part
    rows[-1]['uuid'] = END
    return rows, jobs + ([WATCH] if watch else [])


def text_of(job, description=None):
    call, task, output, own = job
    return killed(task, call, output, description or own)


def carrier(number, text, parent, second):
    return row('user', second, NEW, uuid=f'kill-{number}-carrier', parentUuid=parent, promptSource='system',
               rowSource='recorded', turnOrigin='task_notification', promptId=f'prompt-kill-{number}',
               turnPromptId=f'prompt-kill-{number}', queueSkipAttachments=True,
               origin=dict(kind='task-notification', producer='session-task', runId=f'run-{number}'),
               message=dict(role='user', content=text))


def batch(texts):
    """The measured batch: the enqueues, the bare dequeues at one moment, the chained carriers in enqueue order on the
    next rows, then the one turn's answer and its end."""
    rows = [queue('enqueue', SECOND + number * 0.01, content=text) for number, text in enumerate(texts)]
    rows += [queue('dequeue', SECOND + 0.1) for _ in texts]
    parent = END
    for number, text in enumerate(texts):
        rows.append(carrier(number, text, parent, SECOND + 0.2 + number * 0.01))
        parent = rows[-1]['uuid']
    rows.append(row('assistant', SECOND + 1, NEW, uuid='batch-reply', parentUuid=parent,
                    message=dict(role='assistant', content=[dict(type='text', text='Synthetic report of the stops.')])))
    rows.append(row('system', SECOND + 2, NEW, subtype='turn_duration', uuid='batch-end', parentUuid='batch-reply',
                    durationMs=1000))
    return rows


def measured(*, watch=True, descriptions=()):
    start, jobs = starts(3, watch=watch)
    texts = [text_of(job, dict(descriptions).get(number)) for number, job in enumerate(jobs)]
    return start, jobs, batch(texts)


def read(tmp_path, rows):
    path = record(tmp_path, rows)
    return path, claude.state(path), claude._Reader(path).background


def terminals(background, jobs):
    return [background.tasks[job[0]].terminal for job in jobs]


def suppressed(state):
    """What holds the waking line: the record cannot say its activity, or work it can name is still running."""
    return bool(human_wake.record_unknown(state) or state.pending_tools or state.turn_open is not False)


def contrary_status(task, second):
    """A task status row no measured form admits (not 'running', on a release with no status form): it leaves its
    task invalid (unknown) before its kill, as other evidence had left two of the measured kills' tasks."""
    return row('attachment', second, NEW, attachment=dict(type='task_status', taskType='local_bash', taskId=task,
                                                          status='completed'))


# -- the measured batch ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize('watch', [True, False], ids=['with-its-watch', 'ordinary'])
def test_the_measured_batch_ends_every_task(tmp_path, watch):
    start, jobs, rows = measured(watch=watch)
    path, state, background = read(tmp_path, start + rows)
    assert terminals(background, jobs) == ['killed'] * 3
    assert not any(background.tasks[job[0]].invalid for job in jobs)
    assert state.queue_error is None and state.queued == () and state.pending_tools == ()
    assert state.turn_open is False and human_wake.record_unknown(state) == []
    # Kills deliver nothing: the inputs are the prompts that armed or started them. The batch is one turn.
    assert [entry.text for entry in claude.inputs(path)] == [entry['message']['content'] for entry in start
                                                            if entry.get('origin') == {'kind': 'human'}]
    warm, turns = claude.read(path)
    cold, cold_turns = claude.read(record(tmp_path / 'cold', start + rows))
    assert len(turns) == 4 and turns == cold_turns
    assert warm.pending_tools == cold.pending_tools == () and warm.queue_error == cold.queue_error is None


def test_the_ledger_places_each_drained_item_at_the_last_dequeue(tmp_path):
    start, _, rows = measured()
    ledger = claude._Reader(record(tmp_path, start + rows)).task_queue.ledger
    drained = sorted((slot for slots in ledger.by_text.values() for slot in slots
                      if claude_background.queued_reaped_notice(slot.text)), key=lambda slot: slot.index)
    assert [slot.position for slot in drained] == ['dequeued'] * 3
    assert len({slot.moved_index for slot in drained}) == 1 and all(slot.opened == 1 for slot in drained)
    assert all(ledger.proved(slot) for slot in drained) and ledger.drain is None
    assert claude_background.REAPED_BATCH == 3


@pytest.mark.parametrize('count', [2, 4])
def test_any_other_count_stays_unproved(tmp_path, count):
    start, jobs = starts(count)
    _, state, background = read(tmp_path, start + batch([text_of(job) for job in jobs]))
    assert terminals(background, jobs) == [None] * count
    assert suppressed(state)


def test_each_item_is_proved_on_its_own(tmp_path):
    """The middle kill's notice names another description: only it holds. The first and the last still end."""
    start, jobs, rows = measured(descriptions=[(1, 'Another description')])
    _, state, background = read(tmp_path, start + rows)
    assert terminals(background, jobs) == ['killed', None, 'killed']
    assert suppressed(state)  # the unproved middle task still reads running: the waking line stays held


def test_a_task_invalid_before_its_kill_holds_alone(tmp_path):
    """As measured: a kill whose task other evidence had already left invalid cannot prove its owner."""
    start, jobs, rows = measured()
    start.append(contrary_status(jobs[0][1], 27))
    _, state, background = read(tmp_path, start + rows)
    first = background.tasks[jobs[0][0]]
    assert first.terminal != 'killed' and first.invalid
    assert terminals(background, jobs)[1:] == ['killed', 'killed']
    assert suppressed(state)


def test_a_remaining_hold_keeps_the_wake_held(tmp_path):
    """The batch is proved, but an independent notice is still pending at the record's end: it stays held."""
    start, jobs = starts(4)
    call, task, output, description = jobs[3]
    pending = (killed(task, call, output, description).split('<note>')[0]
               .replace('<status>killed</status>', '<status>completed</status>') + '</task-notification>')
    rows = start + batch([text_of(job) for job in jobs[:3]]) + [queue('enqueue', SECOND + 5, content=pending)]
    _, state, background = read(tmp_path, rows)
    assert terminals(background, jobs[:3]) == ['killed'] * 3
    assert background.tasks[call].terminal is None
    assert state.queue_error and suppressed(state)


# -- what breaks the proof ------------------------------------------------------------------------------------------


def faulty(fault):
    start, jobs, rows = measured()
    enqueues, dequeues, carriers = rows[:3], rows[3:6], rows[6:9]
    expected = [None] * 3  # the terminals that stand after the fault
    metadata = dict(type='data-flow-records', v=1, sessionId=SESSION, records=[])
    request = dict(type='api-request', id='synthetic-request', sessionId=SESSION,
                   timestamp=carriers[0]['timestamp'], version=NEW)
    if fault == 'gap-between-enqueues':
        rows.insert(1, row('attachment', SECOND + 0.005, NEW, attachment=dict(type='total_tokens_reminder')))
    elif fault == 'fewer-dequeues':
        rows.remove(dequeues[-1])
    elif fault == 'extra-dequeue':
        rows.insert(6, queue('dequeue', SECOND + 0.1))
    elif fault == 'other-enqueue-in-batch':
        rows.insert(1, queue('enqueue', SECOND + 0.005, content='independent person input'))
    elif fault == 'carrier-order':
        first, second = carriers[0], carriers[1]
        first['message'], second['message'] = second['message'], first['message']
    elif fault == 'carrier-parent':
        carriers[1]['parentUuid'] = END
        expected = ['killed', None, None]
    elif fault == 'shared-prompt':
        carriers[1]['promptId'] = carriers[1]['turnPromptId'] = carriers[0]['promptId']
        expected = ['killed', None, None]
    elif fault == 'repeated-carrier-row':
        carriers[2]['uuid'] = carriers[1]['uuid']
        carriers[2]['parentUuid'] = carriers[1]['uuid']
        rows[-2]['parentUuid'] = carriers[1]['uuid']
        expected = ['killed', 'killed', None]
    elif fault == 'row-between-carriers':
        rows.insert(7, row('attachment', SECOND + 0.205, NEW, uuid='between', parentUuid=carriers[0]['uuid'],
                           attachment=dict(type='total_tokens_reminder')))
        expected = ['killed', None, None]
    elif fault == 'metadata-between-carriers':
        rows.insert(7, metadata)  # a row the ledger passes over at once: the chain still breaks there
        expected = ['killed', None, None]
    elif fault == 'request-between-carriers':
        rows.insert(7, request)
        expected = ['killed', None, None]
    elif fault == 'sidechain-between-carriers':
        rows.insert(7, row('user', SECOND + 0.205, NEW, uuid='side',
                           message=dict(role='user', content='synthetic sidechain prompt')))
        rows[7]['isSidechain'] = True  # row() writes False; the sidechain row says True
        expected = ['killed', None, None]
    elif fault == 'metadata-after-dequeues':
        rows.insert(6, metadata)
    elif fault == 'missing-carrier':
        rows.remove(carriers[-1])
        rows[-2]['parentUuid'] = carriers[1]['uuid']
        expected = ['killed', 'killed', None]
    elif fault == 'carrier-transcript-only':
        carriers[1]['queueTranscriptOnly'] = True
        expected = ['killed', None, None]
    elif fault == 'dequeue-before-enqueue':
        for entry in dequeues:
            entry['timestamp'] = enqueues[-1]['timestamp']
    elif fault == 'foreign-dequeue':
        dequeues[1]['sessionId'] = 'foreign-session'
    elif fault == 'release':
        start = [dict(entry, version=claude_background.REMEASURED) if 'version' in entry else entry
                 for entry in start]
        for entry in rows:
            if 'version' in entry:
                entry['version'] = claude_background.REMEASURED
    elif fault == 'resume-between':
        rows.insert(6, dict(type='derived-from', v=1, sessionId=SESSION,
                            sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'duplicate-text':
        rows[1]['content'] = rows[0]['content']
        carriers[1]['message'] = dict(carriers[0]['message'])
    return start, jobs, rows, expected


FAULTS = ['gap-between-enqueues', 'fewer-dequeues', 'extra-dequeue', 'other-enqueue-in-batch', 'carrier-order',
          'carrier-parent', 'shared-prompt', 'repeated-carrier-row', 'row-between-carriers',
          'metadata-between-carriers', 'request-between-carriers', 'sidechain-between-carriers',
          'metadata-after-dequeues', 'missing-carrier', 'carrier-transcript-only', 'dequeue-before-enqueue',
          'foreign-dequeue', 'release', 'resume-between', 'duplicate-text']


@pytest.mark.parametrize('fault', FAULTS)
def test_a_missing_proof_holds_its_items_and_the_wake(tmp_path, fault):
    start, jobs, rows, expected = faulty(fault)
    _, state, background = read(tmp_path, start + rows)
    assert terminals(background, jobs) == expected, fault
    assert suppressed(state), fault


def test_an_interrupted_batch_holds_at_every_cut(tmp_path):
    """A record that ends part way through the batch ends only the tasks whose carriers it already holds."""
    start, jobs, rows = measured()
    for cut in range(1, len(rows)):
        _, state, background = read(tmp_path / str(cut), start + rows[:cut])
        carried = max(0, min(3, cut - 6))
        assert terminals(background, jobs) == ['killed'] * carried + [None] * (3 - carried), cut
        assert suppressed(state), cut


@pytest.mark.parametrize('split', [1, 2, 4, 6, 7, 8, 9])
def test_reading_part_way_through_the_batch_agrees_with_cold(tmp_path, split):
    start, _, rows = measured()
    path = record(tmp_path / 'warm', start + rows[:split])
    claude.state(path)  # the reading kept part way through the batch
    with path.open('a') as stream:
        stream.write(''.join(json.dumps(entry) + '\n' for entry in rows[split:]))
    warm, turns = claude.read(path)
    cold, cold_turns = claude.read(record(tmp_path / 'cold', start + rows))
    assert (warm.pending_tools, warm.queue_error, warm.queued, warm.turn_open) == (
        cold.pending_tools, cold.queue_error, cold.queued, cold.turn_open)
    assert turns == cold_turns and warm.pending_tools == ()


def test_two_queued_inputs_drained_together_stay_uncertain(tmp_path):
    """The drain is read for memory-pressure kills alone: any other queue taken by bare dequeues stays uncertain."""
    start, _ = starts(1)
    rows = start + [queue('enqueue', SECOND, content='first person input'),
                    queue('enqueue', SECOND + 0.01, content='second person input'),
                    queue('enqueue', SECOND + 0.02, content='third person input'),
                    queue('dequeue', SECOND + 0.1), queue('dequeue', SECOND + 0.1), queue('dequeue', SECOND + 0.1)]
    ledger = claude._Reader(record(tmp_path, rows)).task_queue.ledger
    assert {slot.position for text in ('first person input', 'second person input', 'third person input')
            for slot in ledger.by_text[text]} == {'uncertain'}


# -- the wake through its own decision and a recording door ---------------------------------------------------------


def wake_on(desk, monkeypatch, tmp_path, rows):  # noqa: F811 (the desk fixture)
    """The desk's wake decided on the reader's own state of ROWS; the recording composer stands in for the door."""
    path = record(tmp_path / 'batch', rows)
    monkeypatch.setattr(desk.seat.harness, 'state', lambda record: claude.state(path))
    desk.order()
    for _ in range(3):
        human_wake.run(desk.seat)


def test_a_proved_batch_with_its_watch_wakes_once_with_one_fixed_line(desk, monkeypatch, tmp_path):  # noqa: F811
    start, _, rows = measured(watch=True)
    wake_on(desk, monkeypatch, tmp_path, start + rows)
    assert desk.pastes() == [EXACT] and desk.keys() == [('Enter',)]


def test_a_box_holding_text_gets_no_line(desk, monkeypatch, tmp_path):  # noqa: F811
    desk.tmux.box = 'synthetic draft of the person'
    start, _, rows = measured(watch=True)
    wake_on(desk, monkeypatch, tmp_path, start + rows)
    assert desk.pastes() == [] and desk.keys() == []


def remaining(case):
    """The measured batch with one fault named by CASE."""
    start, jobs, rows = measured(watch=True, descriptions=[(1, 'Another description')] if case == 'middle-unproved'
                                 else ())
    if case == 'prior-invalid':
        start.append(contrary_status(jobs[0][1], 27))
    elif case == 'interrupted':
        rows = rows[:7]
    elif case == 'remaining-hold':
        rows.append(queue('enqueue', SECOND + 5, content='independent person input'))
    elif case == 'chain-break':
        rows.insert(7, dict(type='data-flow-records', v=1, sessionId=SESSION, records=[]))
    return start, jobs, rows


@pytest.mark.parametrize('case', ['prior-invalid', 'middle-unproved', 'chain-break'])
def test_an_unproved_kill_of_a_completed_turn_is_the_programs_own_notice_and_wakes_once(
        desk, monkeypatch, tmp_path, case):  # noqa: F811
    """An unproved remainder of the batch stays unended, as the reading ends only what it proves; but it is a notice
    of the program's own work, which no person typed, like any unresolved task notice (human_wake.completed_turn):
    one fixed line into the empty box."""
    start, jobs, rows = remaining(case)
    _, state, background = read(tmp_path / 'read', start + rows)
    assert None in terminals(background, jobs) and suppressed(state)
    assert state.turn_open is False and state.queued == ()
    wake_on(desk, monkeypatch, tmp_path, start + rows)
    assert desk.pastes() == [EXACT] and desk.keys() == [('Enter',)]


@pytest.mark.parametrize('case', ['interrupted', 'remaining-hold'])
def test_a_turn_still_open_or_a_queued_input_gets_no_line(desk, monkeypatch, tmp_path, case):  # noqa: F811
    start, _, rows = remaining(case)
    wake_on(desk, monkeypatch, tmp_path, start + rows)
    assert desk.pastes() == [] and desk.keys() == []
