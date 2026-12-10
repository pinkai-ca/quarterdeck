"""Generated shapes of a long conversation whose owned notice turns stay counted and whose queue proof holds.

A dying 2.1.331 launch can enqueue its killed notice and never dequeue it; the resumed process writes the stopped
envelope of a task this record called first, then the textless pair and the transcript-only stop. And a person can
return the one queued input to the draft (popAll) before typing again. In both, a later owned Bash completion is
dequeued at the head of the queue, and its carrier opens a turn of its own, with its own reply and end: that turn is
counted. Every other form keeps the queue as unproved as before.
"""
from datetime import timedelta
import json
import re
from pathlib import Path

from quarterdeck import trusted_files
from quarterdeck.harness import claude, claude_background as background

from .test_claude_2331_background import AT, SESSION, queue, row
from .test_claude_remaining_task_notices import no_matches_rows

FIXTURE = Path(__file__).parents[1] / 'fixtures' / 'claude' / '2.1.331' / 'notice-forms-and-resume.jsonl'


def measured_texts():
    """The killed and stopped envelopes of the generated 2.1.331 resume fixture (rows 489 and 492)."""
    rows = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    return rows[488]['content'], rows[491]['content']


def stopped_call():
    return re.search(r'<tool-use-id>([^<]+)</tool-use-id>', measured_texts()[1])[1]


def earlier_call(call):
    """The old process's own background call of the task the resumed process reports stopped."""
    return row('assistant', -20, uuid='synthetic-old-call-row', parentUuid='synthetic-old-prompt',
               message=dict(role='assistant', stop_reason='tool_use',
                            content=[dict(type='tool_use', id=call, name='Bash', input=dict(command='synthetic'))]))


RESUMED_AT = -7  # the resumed launch, between the killed notice (-9) and the stopped envelope (-6)


def record(tmp_path, rows, launches=(RESUMED_AT,)):
    """The record in a seat's home, with the ship's own journal of the launches joined to it."""
    runtime = tmp_path / 'runtime'
    path = runtime / 'seats' / 'synthetic-seat' / 'home' / 'projects' / 'synthetic' / f'{SESSION}.jsonl'
    path.parent.mkdir(parents=True)
    path.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
    trusted = runtime / 'trusted' / 'synthetic-seat'
    trusted.mkdir(parents=True)
    (trusted / trusted_files.LAUNCHES).write_text(''.join(
        json.dumps(dict(record=str(path), at=(AT + timedelta(seconds=second)).isoformat(), harness='claude',
                        pool='synthetic-pool')) + '\n' for second in launches))
    return path


def carrier_turn_counted(tmp_path, before, launches=(RESUMED_AT,)):
    """Whether the carrier's dequeue is proved its owned notice's consumption, the queue settling. Its turn is counted
    either way, where the old reader counted it."""
    start, callback = no_matches_rows()
    path = record(tmp_path, [*before, *start, *callback], launches)
    carrier = callback[2]['timestamp']
    assert any(turn.started is not None and turn.started.isoformat() == carrier
               for turn in claude.ClaudeHarness().turns(path)), 'the carrier opens its own turn, as before'
    return claude.state(path).queue_error is None


def resumed(*, joined=True, after=()):
    """The old process's call and killed notice, never dequeued; then the resumed process's own first queue acts."""
    killed, stopped = measured_texts()
    return [*([earlier_call(stopped_call())] if joined else []), queue(-9, 'enqueue', content=killed),
            queue(-6, 'enqueue', content=stopped), *after, queue(-5.9, 'dequeue'),
            queue(-5.8, 'enqueue'), queue(-5.7, 'dequeue')]


def drafted(items=1, *, named='Synthetic queued input 0.'):
    """Inputs queued, a draft return, then the edited input queued again and taken."""
    rows = [queue(-9 + index, 'enqueue', content=f'Synthetic queued input {index}.') for index in range(items)]
    return [*rows, queue(-6, 'popAll', content=named),
            queue(-5.5, 'enqueue', content='Synthetic edited input.'), queue(-5, 'dequeue')]


def test_the_measured_owned_turn_is_counted_alone(tmp_path):
    assert carrier_turn_counted(tmp_path, [])


def test_a_killed_notice_the_dying_process_never_dequeued_does_not_shift_the_resumed_queue(tmp_path):
    assert carrier_turn_counted(tmp_path, resumed())


def test_without_the_resume_the_stale_notice_still_stands_ahead(tmp_path):
    killed, _ = measured_texts()
    assert not carrier_turn_counted(tmp_path, [queue(-9, 'enqueue', content=killed)])


def test_a_stopped_envelope_joined_to_no_call_of_this_record_is_no_boundary(tmp_path):
    assert not carrier_turn_counted(tmp_path, resumed(joined=False))


def test_an_input_the_resumed_process_queued_is_never_discarded(tmp_path):
    """After the boundary, the current launch's own input stays queued ahead: the later dequeue is contested."""
    assert not carrier_turn_counted(tmp_path, resumed(after=[queue(-5.95, 'enqueue', content='Synthetic new input.')]))


def test_an_input_queued_after_the_launch_and_before_the_envelope_is_kept(tmp_path):
    """The journal's launch, not the envelope, bounds the ended process: an input of the current launch written
    before the envelope stays queued, and the later dequeue is contested."""
    rows = resumed()
    rows.insert(2, queue(-6.5, 'enqueue', content='Synthetic input of the current launch.'))
    assert not carrier_turn_counted(tmp_path, rows)


def test_without_a_joined_launch_the_envelope_proves_no_boundary(tmp_path):
    assert not carrier_turn_counted(tmp_path, resumed(), launches=())


def test_a_launch_only_after_the_envelope_proves_no_boundary(tmp_path):
    assert not carrier_turn_counted(tmp_path, resumed(), launches=(-5,))


def test_an_unproved_slot_keeps_its_position_and_place_at_the_boundary():
    killed, stopped = measured_texts()
    ledger = background.QueueLedger(SESSION)
    ledger.launches = (AT + timedelta(seconds=RESUMED_AT),)
    rows = [earlier_call(stopped_call()), queue(-12, 'enqueue', content='Synthetic old input.'),
            queue(-11, 'enqueue', content=killed), queue(-10, 'dequeue'), queue(-6, 'enqueue', content=stopped)]
    slots = {}
    for entry in rows:
        ledger.observe(entry, claude.when(entry['timestamp']))
        if entry['type'] == 'queue-operation' and entry['operation'] == 'enqueue':
            slots[entry['content']] = ledger.current
    assert slots['Synthetic old input.'].position == 'uncertain', 'a contested dequeue left both unproved'
    assert slots[killed].position == 'uncertain', 'and the boundary settles neither'
    assert [slot.text for slot in ledger.queue] == [killed, stopped], 'it stays queued, held, after the boundary'


def test_one_input_returned_to_the_draft_leaves_the_queue_empty(tmp_path):
    assert carrier_turn_counted(tmp_path, drafted(1))


def test_the_returned_input_is_a_draft_never_a_consumption():
    ledger = background.QueueLedger(SESSION)
    ledger.launches = ()
    for entry in drafted(1)[:2]:
        ledger.observe(entry, claude.when(entry['timestamp']))
    assert ledger.queue == [] and ledger.by_text['Synthetic queued input 0.'][0].position == 'draft'


def test_a_draft_return_among_several_inputs_names_none(tmp_path):
    assert not carrier_turn_counted(tmp_path, drafted(2))


def test_a_draft_return_naming_another_text_names_none(tmp_path):
    assert not carrier_turn_counted(tmp_path, drafted(1, named='Synthetic text queued nowhere.'))


def test_a_contested_dequeue_still_opens_and_ends_the_head_carriers_turn_without_proving_it():
    """Two notices queued, one textless dequeue: the strict reading names neither, and the old FIFO reading takes the
    head. That carrier's turn opens and ends where the old reader's did; its consumption stays unproved."""
    from .test_claude_2331_background import agent_notice, native_end, row as message_row
    first, dequeue, carrier = agent_notice(7)
    second = dict(first, content=first['content'].replace('<task-id>', '<task-id>other-', 1), timestamp=first['timestamp'])
    carrier.update(uuid='synthetic-carrier-row', parentUuid='synthetic-previous-end')
    reply = message_row('assistant', 8, uuid='synthetic-carrier-reply', parentUuid=carrier['uuid'],
                        message=dict(role='assistant', content=[dict(type='text', text='Synthetic reply.')]))
    end = native_end(9, 'synthetic-carrier-end', reply['uuid'])
    ledger = background.QueueLedger(SESSION)
    for entry in (first, second, dequeue, carrier, reply, end):
        ledger.observe(entry, claude.when(entry['timestamp']))
    (head,) = ledger.by_text[first['content']]
    assert head.position == 'uncertain' and head.legacy == 'dequeued', 'contested strictly, the head by FIFO'
    assert head.opened == 1 and head.last == claude.when(end['timestamp']), 'its turn opened and ended natively'
    assert not ledger.proved(head), 'and nothing is proved by it'
