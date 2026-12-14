"""Generated background notices. A consumed queue item and a proved terminal are separate facts."""

from dataclasses import replace
import json

import pytest

from quarterdeck import inbox_watch
from quarterdeck.harness import claude, claude_background as background, claude_watch, json_record

from . import test_claude_2331_background as bash
from . import test_claude_own_watch as watch
from . import test_claude_watch_resume_binding as binding
from .test_claude_331_bash_resume import snapshot
from .test_claude_monitor_callback import UNRESOLVED, agree, launch, reasons, seat_record
from .test_claude_remaining_task_notices import aggregate_stop, member_rows, reading, transcript_stop


def ordinary():
    """A described, explicitly background Bash call with the plain acknowledgement."""
    start, sequence, _ = bash.absorbed_bash_transcript()
    ack = start[2]
    hint = ack['toolUseResult'].pop('backgroundCwdHint')
    block = ack['message']['content'][0]
    block['content'] = block['content'].removesuffix('\n' + hint)
    return start[:3], sequence


def later_turn(start):
    previous = bash.native_end(3, 'synthetic-previous-end', start[-1]['uuid'])
    prompt = dict(start[0], uuid='synthetic-next-row', timestamp=bash.row('user', 4)['timestamp'],
                  parentUuid=previous['uuid'], promptId='synthetic-next', turnPromptId='synthetic-next')
    return [previous, prompt]


def completion(form, *, cross_turn):
    start, (enqueue, thinking, _, call, removal, result, attachment) = ordinary()
    if form == 'B':
        # Same pending owner. Only the direct callback can still take its dequeue.
        enqueue, dequeue, carrier, reply, end = bash.standalone_task_callback(enqueue['content'])
        previous, prompt = later_turn(start)
        start.append(previous)
        if not cross_turn:
            return start, [enqueue, dequeue], [carrier, reply, end]
        start.append(prompt)
        answer = bash.row('assistant', 7.015, uuid='synthetic-answer', parentUuid=prompt['uuid'],
                          message=dict(role='assistant', stop_reason='end_turn',
                                       content=[dict(type='text', text='Synthetic answer')]))
        carrier['parentUuid'] = answer['uuid']
        return start, [enqueue, dequeue], [answer, carrier, reply, end]

    if cross_turn:
        start.extend(later_turn(start))
        result['promptId'] = start[-1]['promptId']
    # Make the absorbing result as strong as possible. Its parent proves the
    # foreground call. That call supplies no prompt id for the earlier task.
    end = bash.native_end(8, 'synthetic-end', attachment['uuid'])
    if form == 'A':
        thinking['parentUuid'] = start[-1]['uuid']
        call['parentUuid'] = thinking['uuid']
        return start, [enqueue], [thinking, call, removal, result, attachment, end]
    call.update(parentUuid=start[-1]['uuid'], timestamp=bash.row('assistant', 4.5)['timestamp'])
    return start + [call], [enqueue], [removal, result, attachment, end]


def append_rows(record, rows):
    for entry in rows:
        bash.write(record, [entry], 'a')
        claude.read(record)
        claude.inputs(record)


@pytest.mark.parametrize(('form', 'cause'), [
    ('A', 'intervening-turn'), ('B', 'intervening-turn'), ('C', 'queue-disposition-unproved'),
])
def test_consumption_after_the_first_break_never_ends_the_task(tmp_path, form, cause):
    start, queued, tail = completion(form, cross_turn=True)
    path = seat_record(tmp_path, start + queued)
    launch(path, -1)
    reading(path)
    before = claude._Reader(path)
    pending = before.task_queue.pending
    task = before.background.tasks[bash.SHELL_CALL]
    assert task.bash_ack and task.watch is None and task.absorption_ack is None
    assert before.background.owns_completion(task, pending, task.bash_ack)
    turn = before.task_queue.turn
    assert task.called_at < turn.started and task.bash_ack.prompt != turn.prompt
    assert not before.task_queue.holds

    append_rows(path, tail[:1])
    broken = claude._Reader(path)
    assert broken.background.tasks[bash.SHELL_CALL].phase == 'unknown'
    assert broken.task_queue.causes == {cause}
    assert claude.state(path).queue_error == UNRESOLVED
    append_rows(path, tail[1:-1])
    assert claude.state(path).queue_error == UNRESOLVED
    append_rows(path, tail[-1:])
    state, _, receipts = agree(tmp_path, path, start + queued + tail, (-1,))
    assert state.queue_error is None and not reasons(receipts)
    if form == 'B':  # its one exact root callback ends the projected tool state alone ('ended-native')
        # The callback opens a separate root turn while this cross-turn's prompt is open: an independent hold
        # (start_notice_turn sets the reader's tools_known False), so the tool state stays unknown.
        assert state.pending_tools is None and state.open_tool is None and state.active_tools == ()
        from .test_claude_native_task_terminal import overlap_hold
        overlap_hold(path)
    else:
        assert state.pending_tools is None and state.open_tool is None
        assert [tool.name for tool in state.active_tools] == ['Bash']
    assert all(item.text != pending.text for item in receipts)
    reader = claude._Reader(path)
    queue = reader.task_queue
    slot = queue.ledger.unique(pending.text)
    assert queue.ledger.proved(slot) and queue.ledger.transcript_span(slot) is None
    assert slot.position == ('dequeued' if form == 'B' else 'removed')
    expected = {cause, 'recorded-carrier-unmatched'} if form == 'B' else {cause}
    assert set(queue.holds) == {(name, slot) for name in expected}
    assert all(queue.discharged(hold) for hold in queue.holds.values())
    assert member_rows(path) == ()
    task = reader.background.tasks[bash.SHELL_CALL]
    assert task.invalid and task.phase == 'unknown' and task.terminal is None
    # Only form B carries the exact, unique call, acknowledgement and root callback that the projection needs.
    assert reader.background.native_ended(task) == (form == 'B')
    errors = {'held-task-notification'}
    if form != 'B':
        errors.add('unmeasured-or-conflicting-task-notification')
    assert set(task.evidence_errors) == errors

    # Even the transport discharge depends on the launch covering the full span.
    launch(path, -1, 7.5)
    assert 'consumption-launch-unproved' in ' '.join(claude.state(path).queue_holds)
    assert UNRESOLVED in reasons(claude.inputs(path))


@pytest.mark.parametrize('form', ['A', 'B', 'C'])
def test_same_turn_absorption_or_direct_owned_callback_ends_the_task(tmp_path, form):
    start, queued, tail = completion(form, cross_turn=False)
    record = seat_record(tmp_path, start + queued)
    launch(record, -1)
    reading(record)
    append_rows(record, tail)
    state, _, receipts = agree(tmp_path, record, start + queued + tail, (-1,))
    assert state.queue_error is None and state.pending_tools == () and not reasons(receipts)
    assert claude._Reader(record).background.tasks[bash.SHELL_CALL].terminal == 'completed'
    assert bool(member_rows(record)) == (form == 'B')


def test_direct_callback_transport_cannot_supply_missing_ownership(tmp_path):
    start, queued, tail = completion('B', cross_turn=False)
    ack = start[2]['message']['content'][0]
    ack['content'] = ack['content'].replace('/synthetic/shell.output', '/synthetic/other.output')
    record = seat_record(tmp_path, start + queued)
    launch(record, -1)
    reading(record)
    append_rows(record, tail)
    state, _, receipts = agree(tmp_path, record, start + queued + tail, (-1,))
    reader = claude._Reader(record)
    queue = reader.task_queue
    assert queue.ledger.proved(queue.ledger.unique(queued[0]['content']))
    assert queue.causes == {'dequeued-bash-owner-unproved'}
    assert state.queue_error == UNRESOLVED and UNRESOLVED in reasons(receipts)
    assert reader.background.tasks[bash.SHELL_CALL].terminal is None and member_rows(record) == ()


def stopped_batch(checkpoint):
    _, _, _, _, _, _, _, stop, dequeue, carrier, _, _ = watch.remote_resume(watch.NEW)
    # Keep all clocks and the carrier envelope exact, even where a weaker
    # witness would fail additional checks. Vary only the extra checkpoint.
    between = [snapshot('synthetic-between', 6.005)] if checkpoint else []
    return [stop, *between, dequeue, watch.queue('enqueue', 6.021), watch.queue('dequeue', 6.03),
            snapshot('synthetic-history', 6.04), carrier]


def saved_watch(tmp_path, monkeypatch, start):
    """An exact retained registration and unoffered marker. Never consult a real process."""
    path = watch.record(tmp_path, start)
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda *_: False)
    first = binding.launch(path, -2)
    token = 'a' * 32
    folder = claude_watch.bindings_path(path)
    folder.mkdir(parents=True)
    marker = dict(seat=folder.parent.parent.name, generation=token, launch='b' * 64,
                  watch=f'1111 {watch.stamp(1.5)}', process_start='1000', previous=None,
                  launch_at=first.at, launch_pid=first.pid, launch_pane=first.pane,
                  launch_pool=first.pool, launch_harness=first.harness)
    evidence = dict(marker, format=1, call=watch.CALL, task=watch.TASK,
                    called_at=watch.stamp(1), acknowledged_at=watch.stamp(2))
    (folder / f'{token}.json').write_text(json.dumps(evidence))
    unoffered = inbox_watch.unoffered_path(tmp_path / 'runtime', token)
    unoffered.parent.mkdir(parents=True, exist_ok=True)
    unoffered.write_text(json.dumps(marker))
    assert claude_watch.retained_binding(path, marker)[:2] == (watch.CALL, watch.TASK)
    return path


def reread(path):
    warm = reading(path)
    json_record.release(path)
    assert reading(path) == warm
    reader = claude._Reader(path)
    assert replace(claude.state(path), projection_usage=None) == reader.state()
    return reader


@pytest.mark.parametrize('checkpoint', [False, True], ids=['adjacent', 'extra-history'])
@pytest.mark.parametrize('break_at', ['turn-end', 'derived-from'])
def test_stopped_carrier_cannot_repair_an_interrupted_watch_exit(tmp_path, monkeypatch, checkpoint, break_at):
    start = watch.remote_origin(watch.NEW)[:2] + watch.started_watch()
    last, cost, killed, dequeue, tools, lineage, incomplete, *_ = watch.remote_resume(watch.NEW)
    if break_at == 'turn-end':
        # A parent exists for the later carrier, but no retained duration at kill.
        start[-1] = watch.row('assistant', 3, watch.NEW, uuid=watch.END,
                              message=dict(role='assistant', stop_reason='end_turn',
                                           content=[dict(type='text', text='Synthetic answer')]))
        # Close the ordinary turn, without giving the exit reader an identified duration.
        start.append(watch.row('system', 3.1, watch.NEW, subtype='turn_duration'))
        checkpoint_rows = [watch.bridge_pointer(), watch.flow('data-flow-records', records=[])]
        lineage['sessions'][0]['via'] = 'branch'
        after_tools = [lineage]
    else:
        checkpoint_rows = [last]
        after_tools = []
    path = saved_watch(tmp_path, monkeypatch, start)
    append_rows(path, [*checkpoint_rows, cost])
    before = claude._Reader(path)
    assert before.open is None and not before.queued
    assert (before.bash_relaunch.turn_end is None) == (break_at == 'turn-end')
    assert before.background.tasks[watch.CALL].watch.exact_acknowledgement
    append_rows(path, [killed, dequeue, tools])
    progress = claude._Reader(path).bash_relaunch
    if break_at == 'turn-end':
        assert progress.exit is None
    else:
        assert isinstance(progress.exit, background.RemoteWatchExit)
        assert progress.failure_step(progress.exit) == 'derived-from'
    suppression = dict(type='history-suppression', sessionId=watch.SESSION, cause='migration', ts=watch.stamp(5.1))
    binding.launch(path, 5, resume=True)
    append_rows(path, [*after_tools, suppression])
    failed = claude._Reader(path).bash_relaunch
    assert failed.exit is None and len(failed.failures) == int(break_at == 'derived-from')
    rows = stopped_batch(checkpoint)
    append_rows(path, [snapshot('synthetic-before', 5.2), incomplete, *rows])
    reader = reread(path)
    queue, relaunch = reader.task_queue, reader.bash_relaunch
    slot = queue.ledger.unique(rows[0]['content'])
    assert slot.position == 'dequeued' and slot.notice_carriers == 1
    assert slot.moved_index - slot.index == (2 if checkpoint else 1)
    assert not background.aggregate_stopped_text(slot.text)
    assert queue.ledger.transcript_span(slot) is None and not queue.ledger.proved(slot)
    assert queue.causes == {'stopped'} and len(queue.stopped) == 1
    assert queue.stopped[0][1:] == (watch.CALL, watch.TASK)
    task = reader.background.tasks[watch.CALL]
    assert task.invalid and task.phase == 'unknown'
    assert 'unmeasured-or-conflicting-task-notification' in task.evidence_errors
    assert task.terminal == ('killed' if break_at == 'derived-from' else None)
    _, history = claude_watch.joined_launches(path)
    assert len(history) == 2
    assert claude_watch.scoped_stops(path, reader.background, queue.stopped, history) == (set(), set())
    # Even a positive process witness cannot repair the independent task defect.
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda *_: True)
    assert claude_watch.scoped_stops(path, reader.background, queue.stopped, history) == (set(), set())
    if break_at == 'derived-from':
        (exit, _), = relaunch.failures
        assert relaunch.failure_step(exit) == 'derived-from'
        assert relaunch.harness_notice(exit, rows[-1]) and relaunch.stopped_carrier(exit, rows[-1])
        assert relaunch.unresolved(history[-1][0], set())
    else:
        assert not relaunch.failures
    state = claude.state(path)
    assert state.queue_error and state.pending_tools is None
    assert 'carrier-unsettled (1)' in ' '.join(state.queue_holds)
    assert UNRESOLVED in reasons(claude.inputs(path))


def test_watch_process_proof_and_valid_task_are_both_required(tmp_path, monkeypatch):
    path = saved_watch(tmp_path, monkeypatch, watch.started_watch())
    binding.launch(path, 5, resume=True)
    append_rows(path, [watch.resume_notice()])
    reader = reread(path)
    assert reader.background.tasks[watch.CALL].phase == 'pending'
    assert claude.state(path).queue_error == background.STOPPED_RESUME
    monkeypatch.setattr(claude_watch, '_watch_ended', lambda *_: True)
    assert claude.state(path).queue_error is None and claude.state(path).pending_tools == ()
    reread(path)


def test_complete_remote_exit_has_its_own_settlement(tmp_path):
    path = watch.record(tmp_path, watch.remote_origin(watch.NEW)[:2] + watch.started_watch())
    append_rows(path, watch.remote_resume(watch.NEW))
    reader = reread(path)
    assert not reader.bash_relaunch.failures and not reader.task_queue.stopped
    assert reader.background.tasks[watch.CALL].phase == 'ended-by-relaunch'
    assert claude.state(path).queue_error is None and claude.state(path).pending_tools == ()


@pytest.mark.parametrize('checkpoint', [False, True])
def test_only_adjacent_aggregate_transport_clears_and_leaves_other_work_pending(tmp_path, checkpoint):
    start, _ = ordinary()
    start.append(bash.native_end(3, 'synthetic-previous-end', start[-1]['uuid']))
    rows = transcript_stop(aggregate_stop())
    if checkpoint:
        between = snapshot('synthetic-between', 7.005)
        between['snapshot']['timestamp'] = bash.row('user', 7.005)['timestamp']
        rows.insert(1, between)
    path = seat_record(tmp_path, start)
    launch(path, -1)
    reading(path)
    append_rows(path, rows)
    state, _, receipts = agree(tmp_path, path, start + rows, (-1,))
    reader = claude._Reader(path)
    ledger = reader.task_queue.ledger
    slot = ledger.unique(rows[0]['content'])
    assert (ledger.transcript_span(slot) is None) == checkpoint
    assert (state.queue_error is not None) == checkpoint
    assert (UNRESOLVED in reasons(receipts)) == checkpoint
    assert reader.background.tasks[bash.SHELL_CALL].phase == 'pending'
    assert state.pending_tools == (None if checkpoint else ('Bash',))
