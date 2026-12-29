"""A root queue item that a child of the record carried is settled item by item, on its owner, departure and carrier.

Measured by structure on two person's seats (Claude Code 2.1.331, 27 Dec 2026, 31 items): a subagent's own background
Bash call completes (explicitly in the background, or timed out into it); its exact completion notice is enqueued in
the root queue; the root removes that item, named by its own text, as absorbed_mid_turn with a command id and a
delivery id; and the subagent's own record holds exactly one queued_command attachment of that text in
task-notification mode, its delivery id the removal's, its source the removal's command id, its own time the row's.
Of the 31 carriers measured, 29 were dated at the enqueue and two 1 ms before it; the reader accepts that measured
interval alone, from 1 ms before the enqueue through the enqueue, both inclusive, strictly after the call's result, and
a later carrier holds until it is measured. The default carrier here is the measured one, at the enqueue. Only that whole chain, read from stable child
records, discharges the root queue's hold on the item. The child's own background forms stay unread (the child leaf
holds the tools as before), so such a seat is not woken by this alone. The finished-Agent notices and the root
completions absorbed with an attachment (forms B and C) still hold. Rows are synthetic and recreate only measured
structure.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from quarterdeck import human_wake
from quarterdeck.harness import claude, claude_children
from tests.contract.test_claude_2331_background import (AGENT_CALL, AT, CHILD, CHILD_CALL, CHILD_SHELL,
                                                       agent_rows, child_path, child_rows, duration,
                                                       notice_text, queue, row, write)
from tests.contract.test_claude_monitor_callback import launch, seat_record
from tests.unit.test_human_wake_claude_validation import desk  # noqa: F401 (the desk fixture)

COMMAND, DELIVERY = 'synthetic-command-id', 'synthetic-delivery-id'
TEXT = notice_text('bash', task=CHILD_SHELL, call=CHILD_CALL, output='/synthetic/child-shell.output')
ENQUEUED, REMOVED = 12, 12.04


def fixture(tmp_path, root_rows, child_rows_=None):
    """The record in a seat's own folder, its child beside it, and the one launch that holds the whole of it, as the
    service saves it: a discharged item's enqueue and removal must lie in one launch (monitor_launch_scope)."""
    record = seat_record(tmp_path, root_rows)
    if child_rows_ is not None:
        write(child_path(record), child_rows_)
    launch(record, -1)
    return record


def at(second):
    return (AT + timedelta(seconds=second)).isoformat()


def child(*, timed=False):
    """The measured child: its prompt, its own background Bash call and acknowledgement, its answer; uuids chained."""
    rows = child_rows(background=True)
    for number, entry in enumerate(rows):
        if entry['type'] != 'data-flow-records':
            entry['uuid'] = f'child-row-{number}'
    if timed:  # timed out into the background, as measured: no run_in_background, its result names the timeout
        call = next(entry for entry in rows if entry['type'] == 'assistant'
                    and entry['message']['content'][0].get('id') == CHILD_CALL)
        arguments = call['message']['content'][0]['input']
        arguments.pop('run_in_background')
        arguments['timeout'] = 30000
        result = next(entry for entry in rows if entry['type'] == 'user' and isinstance(entry['message']['content'], list)
                      and entry['message']['content'][0].get('tool_use_id') == CHILD_CALL)
        result['toolUseResult']['timedOutAfterMs'] = 30000
    return rows


def carrier(second=ENQUEUED, *, parent='child-row-0', **changes):
    attachment = dict(type='queued_command', prompt=TEXT, commandMode='task-notification', delivery_id=DELIVERY,
                      source_uuid=COMMAND, origin=dict(kind='task-notification', producer='session-task'),
                      rowSource='recorded', runId='synthetic-run', timestamp=at(second))
    attachment.update(changes)
    entry = row('attachment', second, uuid='child-carrier', parentUuid=parent, attachment=attachment)
    entry.update(isSidechain=True, agentId=CHILD)
    return entry


def root(*, reason='absorbed_mid_turn', command=COMMAND, delivery=DELIVERY):
    return [*agent_rows(), duration(6),
            queue(ENQUEUED, 'enqueue', content=TEXT),
            queue(REMOVED, 'remove', content=TEXT, reason=reason, commandUuid=command, deliveryId=delivery)]


def read(tmp_path, root_rows, child_rows_):
    record = fixture(tmp_path, root_rows, child_rows_)
    reader = claude._Reader(record)
    state = reader.state()
    return record, state, reader.task_queue


def held(queue_):
    return bool(queue_.causes)


def test_the_measured_chain_discharges_the_item(tmp_path):
    record, state, queue_ = read(tmp_path, root(), child() + [carrier()])
    assert not held(queue_) and state.queue_error is None
    # Raised at the removal, discharged by the child's carrier alone.
    assert queue_.holds and all(queue_.child_delivery_span(hold.slot) is not None for hold in queue_.holds.values())
    # The child's own task still reads running in its own record (its completion went through the root queue), so the
    # tools are not settled and nothing here wakes the seat.
    assert state.pending_tools != ()


def test_without_the_carrier_the_item_holds(tmp_path):
    _, state, queue_ = read(tmp_path, root(), child())
    assert held(queue_) and state.queue_error


@pytest.mark.parametrize('timed', [False, True], ids=['explicit-background', 'timed-out-into-background'])
def test_both_measured_background_forms_own_the_notice(tmp_path, timed):
    _, _, queue_ = read(tmp_path, root(), child(timed=timed) + [carrier()])
    assert not held(queue_)


def test_a_carrier_one_millisecond_before_the_enqueue_is_measured(tmp_path):
    _, _, queue_ = read(tmp_path, root(), child() + [carrier(ENQUEUED - 0.001)])
    assert not held(queue_)


@pytest.mark.parametrize('second, settles', [
    (ENQUEUED - 0.001, True),    # 1 ms before the enqueue, as two were measured: the lower bound, inclusive
    (ENQUEUED - 0.0011, False),  # just below it
    (ENQUEUED, True),            # at the enqueue, as 29 were measured: the upper bound, inclusive
    (ENQUEUED + 0.0001, False),  # just after the enqueue
    (ENQUEUED + 0.001, False),   # 1 ms after the enqueue: never measured, held
    (ENQUEUED + 0.02, False),    # 20 ms after: held
    (REMOVED, False),            # at the removal: held
    (REMOVED + 0.0001, False),   # after the removal: held
], ids=['skew-inclusive', 'below-skew', 'at-enqueue', 'just-after-enqueue', 'enqueue-plus-1ms', 'enqueue-plus-20ms',
        'at-removal', 'after-removal'])
def test_the_carrier_interval_is_the_measured_one_inclusive_at_both_ends(tmp_path, second, settles):
    _, _, queue_ = read(tmp_path, root(), child() + [carrier(second)])
    assert held(queue_) is not settles


@pytest.mark.parametrize('second', [ENQUEUED + 0.001, None], ids=['enqueue-plus-1ms', 'uncarried'])
def test_a_late_carrier_holds_once_in_the_seats_watch_as_an_uncarried_item_does(tmp_path, second):
    """The hold a carrier 1 ms after the enqueue leaves is the item's own one hold, exactly the one an uncarried item
    leaves: one unresolved item, one task queue cause, one queue_holds line naming it, and that cause shown once in the
    seat's watch (watch's own queue_display reading); at the enqueue the same chain settles, with no detail and
    nothing shown."""
    from quarterdeck.harness import queue_display

    def one_hold(state, queue_):
        unresolved = [hold for hold in queue_.holds.values() if not queue_.discharged(hold)]
        assert len(unresolved) == 1, unresolved
        assert len(queue_.causes) == 1, queue_.causes
        [cause] = queue_.causes
        assert unresolved[0].cause == cause
        assert state.queue_holds == (f'task queue: {cause}',), state.queue_holds
        shown = queue_display.holds(state.queue_holds)
        assert shown == (f'task queue: {cause}',), 'a fixed cause the watch names as it is'
        full = queue_display.reason(state.queue_error, shown, full=True)
        assert full is not None and full.count(cause) == 1, full
        return cause, queue_display.reason(state.queue_error, shown)

    late = child() + ([carrier(second)] if second is not None else [])
    _, state, queue_ = read(tmp_path / 'late', root(), late)
    _, uncarried, uncarried_queue = read(tmp_path / 'uncarried', root(), child())
    assert state.queue_error and uncarried.queue_error
    assert one_hold(state, queue_) == one_hold(uncarried, uncarried_queue), 'the same one hold, once'
    _, control, control_queue = read(tmp_path / 'control', root(), child() + [carrier(ENQUEUED)])
    assert control.queue_error is None and control_queue.causes == set() and control_queue.hold_details() == []
    assert queue_display.reason(control.queue_error, ()) is None, 'at the enqueue: settled, no detail and nothing shown'


def near_miss(fault):
    root_rows, child_rows_, extra = root(), child(), [carrier()]
    if fault == 'delivery-differs':
        extra = [carrier(delivery_id='synthetic-other-delivery')]
    elif fault == 'source-differs':
        extra = [carrier(source_uuid='synthetic-other-command')]
    elif fault == 'prompt-differs':
        extra = [carrier(prompt=TEXT + '\n')]
    elif fault == 'mode-differs':
        extra = [carrier(commandMode='prompt')]
    elif fault == 'unstamped':
        extra = [carrier(timestamp=at(ENQUEUED + 0.5))]
    elif fault == 'unparented':
        extra = [carrier(parent='synthetic-missing-row')]
    elif fault == 'not-sidechain':
        extra = [dict(carrier(), isSidechain=False)]
    elif fault == 'other-release':
        extra = [dict(carrier(), version='2.1.333')]
    elif fault == 'too-early':
        extra = [carrier(ENQUEUED - 0.01)]
    elif fault == 'after-removal':
        extra = [carrier(REMOVED + 0.01)]
    elif fault == 'repeated-carrier':
        extra = [carrier(), dict(carrier(ENQUEUED - 0.0005), uuid='child-carrier-again')]  # in the window too
    elif fault == 'repeated-call':
        child_rows_ = child_rows_ + [dict(next(entry for entry in child_rows_ if entry['type'] == 'assistant'
                                               and entry['message']['content'][0].get('id') == CHILD_CALL),
                                          uuid='child-call-again')]
    elif fault == 'call-in-root':
        root_rows = root_rows[:2] + [row('assistant', 4.5, message=dict(role='assistant', stop_reason='tool_use',
                                         content=[dict(type='tool_use', id=CHILD_CALL, name='Bash',
                                                       input=dict(command='sleep 25', run_in_background=True))]))] \
            + root_rows[2:]
    elif fault == 'wrong-task':
        result = next(entry for entry in child_rows_ if entry['type'] == 'user'
                      and isinstance(entry['message']['content'], list)
                      and entry['message']['content'][0].get('tool_use_id') == CHILD_CALL)
        result['toolUseResult']['backgroundTaskId'] = 'synthetic-other-shell'
    elif fault == 'foreground-call':
        call = next(entry for entry in child_rows_ if entry['type'] == 'assistant'
                    and entry['message']['content'][0].get('id') == CHILD_CALL)
        call['message']['content'][0]['input'].pop('run_in_background')
    elif fault == 'reason-differs':
        root_rows = root(reason='synthetic_reason')
    elif fault == 'ids-reused':
        root_rows = root(command=DELIVERY, delivery=DELIVERY)
    elif fault == 'duplicate-enqueue':
        root_rows = root_rows + [queue(REMOVED + 1, 'enqueue', content=TEXT)]
    elif fault == 'removal-on-other-release':
        root_rows = [dict(entry, version='2.1.333') if 'version' in entry else entry for entry in root_rows]
    return root_rows, child_rows_, extra


FAULTS = ['delivery-differs', 'source-differs', 'prompt-differs', 'mode-differs', 'unstamped', 'unparented',
          'not-sidechain', 'other-release', 'too-early', 'after-removal', 'repeated-carrier', 'repeated-call',
          'call-in-root', 'wrong-task', 'foreground-call', 'reason-differs', 'ids-reused', 'duplicate-enqueue',
          'removal-on-other-release']


@pytest.mark.parametrize('fault', FAULTS)
def test_a_near_miss_holds(tmp_path, fault):
    root_rows, child_rows_, extra = near_miss(fault)
    _, state, queue_ = read(tmp_path, root_rows, child_rows_ + extra)
    assert held(queue_) or state.queue_error, fault


def test_a_sibling_record_carrying_it_proves_nothing(tmp_path):
    record = fixture(tmp_path, root(), child())
    write(record.with_suffix('') / 'subagents' / 'agent-synthetic-sibling.jsonl', [carrier()])
    reader = claude._Reader(record)
    reader.state()
    assert held(reader.task_queue)


def test_a_missing_or_unreadable_child_record_proves_nothing(tmp_path):
    record = fixture(tmp_path, root(), child() + [carrier()])
    child_path(record).unlink()
    reader = claude._Reader(record)
    reader.state()
    assert held(reader.task_queue)
    write(child_path(record), child() + [carrier()])
    with child_path(record).open('a') as stream:
        stream.write('{not json}\n')
    reader = claude._Reader(record)
    reader.state()
    assert held(reader.task_queue)


def test_a_child_record_changed_during_the_reading_proves_nothing(tmp_path, monkeypatch):
    record = fixture(tmp_path, root(), child() + [carrier()])
    from quarterdeck.harness import base
    calls = iter(range(10 ** 6))
    original = base.record_fingerprint
    monkeypatch.setattr(base, 'record_fingerprint', lambda path: (*original(path), next(calls)))
    assert claude_children.child_deliveries(record) is None


def test_a_carrier_appended_later_agrees_warm_and_cold(tmp_path):
    record = fixture(tmp_path / 'warm', root(), child())
    assert claude.state(record).queue_error  # held until the child's carrier is written
    write(child_path(record), [carrier()], 'a')
    warm, warm_turns = claude.read(record)
    cold, cold_turns = claude.read(fixture(tmp_path / 'cold', root(), child() + [carrier()]))
    assert warm.queue_error == cold.queue_error is None
    assert (warm.pending_tools, warm.queued, warm_turns) == (cold.pending_tools, cold.queued, cold_turns)


def test_a_carrier_taken_away_holds_again(tmp_path):
    record = fixture(tmp_path, root(), child() + [carrier()])
    assert claude.state(record).queue_error is None
    write(child_path(record), child())
    assert claude.state(record).queue_error


# -- the one carrier anywhere, complete evidence and proved order --------------------------------------------------


def sibling(record, rows):
    write(record.with_suffix('') / 'subagents' / 'agent-synthetic-sibling.jsonl', rows)


def result_row(rows):
    return next(entry for entry in rows if entry['type'] == 'user' and isinstance(entry['message']['content'], list)
                and entry['message']['content'][0].get('tool_use_id') == CHILD_CALL)


def other_attachment(**changes):
    """A second queued_command attachment beside the carrier, another row of its own, dated inside the measured
    window too, so that only its reuse holds the item."""
    entry = carrier(ENQUEUED - 0.0005, **changes)
    entry['uuid'] = 'child-other-attachment'
    return entry


REUSES = {
    'delivery reused in another mode': [other_attachment(commandMode='prompt', prompt='Synthetic other input',
                                                         source_uuid='synthetic-other-command')],
    'source reused': [other_attachment(delivery_id='synthetic-other-delivery')],
    'prompt reused': [other_attachment(delivery_id='synthetic-other-delivery', source_uuid='synthetic-other-command')],
}


@pytest.mark.parametrize('reuse', REUSES)
def test_a_carrier_whose_delivery_source_or_prompt_another_attachment_reuses_holds(tmp_path, reuse):
    _, state, queue_ = read(tmp_path, root(), child() + [carrier()] + REUSES[reuse])
    assert held(queue_) or state.queue_error, reuse


@pytest.mark.parametrize('mode', ['task-notification', 'prompt'])
def test_the_same_delivery_in_another_child_holds_in_any_mode(tmp_path, mode):
    record = fixture(tmp_path, root(), child() + [carrier()])
    sibling(record, [other_attachment(commandMode=mode, prompt='Synthetic other input',
                                      source_uuid='synthetic-other-command')])
    reader = claude._Reader(record)
    reader.state()
    assert held(reader.task_queue)


def test_the_same_ids_on_a_root_attachment_hold(tmp_path):
    reused = row('attachment', REMOVED + 0.01, attachment=dict(
        type='queued_command', prompt='Synthetic other input', commandMode='prompt', delivery_id=DELIVERY,
        source_uuid=COMMAND, timestamp=at(REMOVED + 0.01)))
    _, state, queue_ = read(tmp_path, root() + [reused], child() + [carrier()])
    assert held(queue_) or state.queue_error


@pytest.mark.parametrize('where', ['owner', 'sibling'])
def test_an_unfinished_child_tail_holds_whatever_came_before_it(tmp_path, where):
    record = fixture(tmp_path, root(), child() + [carrier()])
    target = child_path(record) if where == 'owner' else record.with_suffix('') / 'subagents' / 'agent-synthetic-sibling.jsonl'
    if where == 'sibling':
        sibling(record, [])
    with target.open('a') as stream:
        stream.write('{"type": "attachment", "attachment": {"type": "queued_comm')
    assert claude_children.child_deliveries(record) is None
    reader = claude._Reader(record)
    reader.state()
    assert held(reader.task_queue), where


def test_a_parent_written_after_the_carrier_is_no_parent(tmp_path):
    late = row('user', ENQUEUED + 0.03, uuid='child-late-parent', message=dict(role='user', content='Synthetic later'))
    late.update(isSidechain=True, agentId=CHILD)
    _, state, queue_ = read(tmp_path, root(), child() + [carrier(parent='child-late-parent'), late])
    assert held(queue_) or state.queue_error


def test_a_carrier_dated_before_its_result_within_the_skew_holds(tmp_path):
    rows = child()
    result_row(rows)['timestamp'] = at(ENQUEUED - 0.0004)
    _, state, queue_ = read(tmp_path, root(), rows + [carrier(ENQUEUED - 0.0008)])
    assert held(queue_) or state.queue_error
    control = child()
    result_row(control)['timestamp'] = at(ENQUEUED - 0.0004)
    _, _, settled = read(tmp_path / 'control', root(), control + [carrier(ENQUEUED - 0.0002)])
    assert not held(settled), 'the same result, its carrier after it: the measured window still settles'


def test_a_carrier_row_before_its_result_row_holds(tmp_path):
    rows = child()
    result = result_row(rows)
    position = rows.index(result)
    reordered = rows[:position] + [carrier()] + rows[position:]
    _, state, queue_ = read(tmp_path, root(), reordered)
    assert held(queue_) or state.queue_error


def test_repeated_readings_of_unchanged_children_read_no_child_again(tmp_path, monkeypatch):
    record = fixture(tmp_path, root(), child() + [carrier()])
    loads = []
    real = claude_children.json.loads

    def counted(text, *args, **kwargs):
        loads.append(text)
        return real(text, *args, **kwargs)
    monkeypatch.setattr(claude_children.json, 'loads', counted)
    first = claude_children.child_deliveries(record)
    read_once = len(loads)
    assert first is not None and read_once > 0
    for _ in range(3):
        assert claude_children.child_deliveries(record) is first
    assert len(loads) == read_once, 'unchanged files: the stable reading stands, nothing is parsed again'
    write(child_path(record), [other_attachment(delivery_id='synthetic-other-delivery',
                                                source_uuid='synthetic-other-command', prompt='Synthetic other')], 'a')
    again = claude_children.child_deliveries(record)
    assert again is not first and len(loads) > read_once, 'a changed file is read anew'
    sibling(record, [])
    assert claude_children.child_deliveries(record) is not again, 'a new child file is read anew'


# -- forms that still hold --------------------------------------------------------------------------------------------


def test_a_finished_agent_notice_with_a_row_between_its_dequeue_and_carrier_holds(tmp_path):
    """Form C as measured: the finished notice naming its call, dequeued while the sole item, then an isMeta user row,
    then its own recorded notice row. That form is not read: the item holds."""
    text = notice_text('finished').replace('<output-file>', f'<tool-use-id>{AGENT_CALL}</tool-use-id>\n<output-file>', 1)
    prompt_id = 'synthetic-prompt-finished'
    rows = [*agent_rows(), duration(6), queue(20, 'enqueue', content=text), queue(20.01, 'dequeue'),
            row('user', 20.02, isMeta=True, message=dict(role='user', content='synthetic meta')),
            row('user', 20.02, message=dict(role='user', content=text), promptSource='system', rowSource='recorded',
                origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run-finished'),
                turnOrigin='task_notification', queueSkipAttachments=True, promptId=prompt_id,
                turnPromptId=prompt_id)]
    record = fixture(tmp_path, rows, child())
    state = claude.state(record)
    assert human_wake.record_unknown(state)


def test_a_root_completion_absorbed_with_its_task_already_invalid_holds(tmp_path):
    """Form B as measured: the root's own task already read unknown; its absorbed completion proves no owner."""
    from tests.contract.test_claude_2331_background import SHELL, SHELL_CALL, shell_rows
    text = notice_text('bash', task=SHELL, call=SHELL_CALL)
    contrary = row('attachment', 5, attachment=dict(type='task_status', taskType='local_bash', taskId=SHELL,
                                                    status='completed'))
    rows = [*shell_rows(SHELL), duration(3), contrary,
            queue(ENQUEUED, 'enqueue', content=text),
            queue(REMOVED, 'remove', content=text, reason='absorbed_mid_turn', commandUuid=COMMAND,
                  deliveryId=DELIVERY)]
    record = fixture(tmp_path, rows)
    state = claude.state(record)
    assert human_wake.record_unknown(state)


# -- the wake --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize('case', ['carried', 'uncarried'])
def test_no_line_while_any_doubt_remains(desk, monkeypatch, tmp_path, case):  # noqa: F811 (the desk fixture)
    record = fixture(tmp_path / 'batch', root(), child() + ([carrier()] if case == 'carried' else []))
    monkeypatch.setattr(desk.seat.harness, 'state', lambda path: claude.state(record))
    desk.order()
    for _ in range(3):
        human_wake.run(desk.seat)
    assert desk.pastes() == [] and desk.keys() == []
