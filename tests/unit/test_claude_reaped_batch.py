"""A batch of Claude Code 2.1.331 memory-pressure kills queued together is settled item by item, each on its own proof.

Measured by structure on a person's seat (28 Dec 2026): three kills of root background Bash tasks, one of them the
seat's own inbox watch, enqueued one after another into an empty queue, then three bare dequeues one after another,
which left it empty, then three recorded notice rows, each its own prompt, each carrying one kill's text, in the order
of the enqueues, each parented to the one before, and one turn that answered them all and ended. A textless dequeue
names no item, so the departure of each is proved only by the count: all of them left by the last dequeue
(QueueLedger's QueueDrain). Each item then ends its task as killed only on its own proof: its owner (the single chain's
whole notice from the task's own acknowledgement), its departure in the drain, and its own carrier in the chain. An
item short of any of them holds alone; the others are still proved. Rows are synthetic and recreate only measured
structure.
"""

from __future__ import annotations

import pytest

from quarterdeck import human_wake
from quarterdeck.harness import claude, claude_background
from tests.contract.test_claude_own_watch import END, NEW, SESSION, queue, record, row
from tests.unit.test_claude_reaped_linked import killed, ordinary_start

JOBS = (
    ('toolu_ShellQuill', 'synthshell', '/synthetic/shell.output', 'Run the synthetic job'),
    ('toolu_OtherQuill', 'synthother', '/synthetic/other.output', 'Run another job'),
    ('toolu_ThirdQuill', 'synththird', '/synthetic/third.output', 'Run a third job'),
    ('toolu_FourthQuill', 'synthfourth', '/synthetic/fourth.output', 'Run a fourth job'),
)
SECOND = 20  # the batch's first enqueue, after every start


def starts(count):
    """COUNT typed prompts, each starting one explicit background Bash call with its exact plain acknowledgement, each
    turn ended; the last turn's end is END, which the batch's first carrier is parented to."""
    rows = []
    for number in range(count):
        call, task, output, description = JOBS[number]
        part = ordinary_start(call, task, output, description, second=number * 4, prompt=f'prompt-{number}')
        if number:
            part[0]['parentUuid'] = f'end-{number - 1}'
        part[3]['uuid'] = END if number == count - 1 else f'end-{number}'
        rows += part
    return rows


def carrier(number, text, parent, second):
    return row('user', second, NEW, uuid=f'kill-{number}-carrier', parentUuid=parent, promptSource='system',
               rowSource='recorded', turnOrigin='task_notification', promptId=f'prompt-kill-{number}',
               turnPromptId=f'prompt-kill-{number}', queueSkipAttachments=True,
               origin=dict(kind='task-notification', producer='session-task', runId=f'run-{number}'),
               message=dict(role='user', content=text))


def batch(count, *, texts=None):
    """The measured batch: COUNT enqueues, COUNT bare dequeues at one moment, COUNT chained carriers in enqueue order,
    then the one turn's answer and its end. Returns the rows and the kill texts."""
    texts = texts or [killed(task, call, output, description) for call, task, output, description in JOBS[:count]]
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
    return rows, texts


def read(tmp_path, rows):
    path = record(tmp_path, rows)
    return path, claude.state(path), claude._Reader(path).background


def terminals(background, count):
    return [background.tasks[JOBS[number][0]].terminal for number in range(count)]


def suppressed(state):
    """What holds the waking line: the record cannot say its activity, or work it can name is still running."""
    return bool(human_wake.record_unknown(state) or state.pending_tools)


@pytest.mark.parametrize('count', [2, 3])
def test_a_proved_batch_ends_every_task_and_wakes_once(tmp_path, count):
    rows = starts(count) + batch(count)[0]
    path, state, background = read(tmp_path, rows)
    assert terminals(background, count) == ['killed'] * count
    assert all(not background.tasks[JOBS[number][0]].invalid for number in range(count))
    assert state.queue_error is None and state.queued == () and state.pending_tools == ()
    assert state.turn_open is False and human_wake.record_unknown(state) == []
    # Kills deliver nothing: the only inputs are the typed prompts. The batch is one turn, not one per carrier.
    assert [entry.text for entry in claude.inputs(path)] == [rows[4 * number]['message']['content']
                                                            for number in range(count)]
    warm, turns = claude.read(path)
    cold, cold_turns = claude.read(record(tmp_path / 'cold', rows))
    assert len(turns) == count + 1 and turns == cold_turns
    assert warm.pending_tools == cold.pending_tools == () and warm.queue_error == cold.queue_error is None


def test_the_ledger_places_each_drained_item_at_the_last_dequeue(tmp_path):
    path = record(tmp_path, starts(3) + batch(3)[0])
    ledger = claude._Reader(path).task_queue.ledger
    drained = sorted((slot for slots in ledger.by_text.values() for slot in slots
                      if claude_background.queued_reaped_notice(slot.text)), key=lambda slot: slot.index)
    assert [slot.position for slot in drained] == ['dequeued'] * 3
    assert len({slot.moved_index for slot in drained}) == 1 and all(slot.opened == 1 for slot in drained)
    assert all(ledger.proved(slot) for slot in drained) and ledger.drain is None


def test_each_item_is_proved_on_its_own(tmp_path):
    """The middle kill's notice names another description: only it holds. The first and the last still end."""
    texts = [killed(task, call, output, 'Another description' if number == 1 else description)
             for number, (call, task, output, description) in enumerate(JOBS[:3])]
    _, state, background = read(tmp_path, starts(3) + batch(3, texts=texts)[0])
    assert terminals(background, 3) == ['killed', None, 'killed']
    assert suppressed(state)  # the unproved middle task still reads running: the waking line stays held


def test_a_remaining_hold_keeps_the_wake_held(tmp_path):
    """The batch is proved, but an independent notice is still pending at the record's end: it stays held."""
    call, task, output, description = JOBS[3]
    pending = (killed(task, call, output, description).split('<note>')[0]
               .replace('<status>killed</status>', '<status>completed</status>') + '</task-notification>')
    rows = starts(4) + batch(3)[0] + [queue('enqueue', SECOND + 5, content=pending)]
    _, state, background = read(tmp_path, rows)
    assert terminals(background, 3) == ['killed'] * 3
    assert background.tasks[call].terminal is None
    assert state.queue_error and suppressed(state)


def faulty(fault):
    count = 3
    texts = [killed(task, call, output, description) for call, task, output, description in JOBS[:count]]
    rows, _ = batch(count, texts=texts)
    enqueues, dequeues, carriers = rows[:3], rows[3:6], rows[6:9]
    expected = [None] * count  # the terminals that stand after the fault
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
    elif fault == 'row-between-carriers':
        rows.insert(7, row('attachment', SECOND + 0.205, NEW, uuid='between', parentUuid=carriers[0]['uuid'],
                           attachment=dict(type='total_tokens_reminder')))
        expected = ['killed', None, None]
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
        for entry in rows:
            if 'version' in entry:
                entry['version'] = claude_background.REMEASURED
    elif fault == 'resume-between':
        rows.insert(6, dict(type='derived-from', v=1, sessionId=SESSION,
                            sessions=[dict(type='claude_code_session', id=SESSION, via='resume')]))
    elif fault == 'duplicate-text':
        rows[1]['content'] = rows[0]['content']
        carriers[1]['message'] = dict(carriers[0]['message'])
    return rows, expected


FAULTS = ['gap-between-enqueues', 'fewer-dequeues', 'extra-dequeue', 'other-enqueue-in-batch', 'carrier-order',
          'carrier-parent', 'shared-prompt', 'row-between-carriers', 'missing-carrier', 'carrier-transcript-only',
          'dequeue-before-enqueue', 'foreign-dequeue', 'release', 'resume-between', 'duplicate-text']


@pytest.mark.parametrize('fault', FAULTS)
def test_a_missing_proof_holds_its_items_and_the_wake(tmp_path, fault):
    rows, expected = faulty(fault)
    start = starts(3)
    if fault == 'release':
        start = [dict(entry, version=claude_background.REMEASURED) if 'version' in entry else entry
                 for entry in start]
    _, state, background = read(tmp_path, start + rows)
    assert terminals(background, 3) == expected, fault
    assert suppressed(state), fault


def test_two_queued_inputs_drained_together_stay_uncertain(tmp_path):
    """The drain is read for memory-pressure kills alone: any other queue taken by bare dequeues stays uncertain."""
    rows = starts(1) + [queue('enqueue', SECOND, content='first person input'),
                        queue('enqueue', SECOND + 0.01, content='second person input'),
                        queue('dequeue', SECOND + 0.1), queue('dequeue', SECOND + 0.1)]
    ledger = claude._Reader(record(tmp_path, rows)).task_queue.ledger
    assert [slot.position for text in ('first person input', 'second person input')
            for slot in ledger.by_text[text]] == ['uncertain', 'uncertain']
