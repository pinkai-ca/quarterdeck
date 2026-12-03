"""A completed inbox watch absorbed into the running turn is settled by its own three rows (claude_background's
WatchCompletionQueue.absorb), measured on 2.1.331: its enqueue; its absorbed_mid_turn removal with the exact text and
two distinct ids; its root queued_command attachment with the same prompt and ids, its own time the row's, at the
enqueue or 1 ms before it; all in the same root turn before its end. The rows between are the turn's own, in any
order the native writer gives them; the turn's end stays its turn reader's. Generated records only, in the measured
shape of test_claude_own_watch."""

from datetime import timedelta

import pytest

from quarterdeck.harness import claude, claude_background

from .test_claude_own_watch import (AT, CALL, DESC, NEW, OUT, SESSION, TASK, absorbed, answer, completed_notice,
                                    duration, queue, record, row, stamp, started_watch, tool, typed)


def settled(tmp_path, rows):
    reader = claude._Reader(record(tmp_path, started_watch() + rows))
    return [(task.phase, task.terminal) for task in reader.background.task_states()] == [('ended', 'completed')]


def worked_on():
    """The watch completes while the turn works on: no foreground call runs at the enqueue; the turn thinks and calls
    a foreground tool after it; the removal comes before that call's result is written (or after)."""
    text = completed_notice()
    call = tool(7, NEW, 'toolu_Later', 'Read', file_path='/synthetic/file')
    call['uuid'] = 'later-call'
    return [
        typed(4, 'prompt-busy', 'Run foreground work.'),
        queue('enqueue', 6, content=text),
        row('assistant', 6.5, NEW, uuid='later-thinking', message=dict(role='assistant', stop_reason='tool_use',
            content=[dict(type='thinking', thinking='', signature='synthetic')])),
        call,
        row('user', 8, NEW, promptId='prompt-busy', uuid='later-result', parentUuid='later-call',
            sourceToolAssistantUUID='later-call', message=dict(role='user', content=[
                dict(type='tool_result', tool_use_id='toolu_Later', content='Synthetic result.', is_error=False)])),
        queue('remove', 8.1, content=text, reason='absorbed_mid_turn', commandUuid='synthetic-command',
              deliveryId='synthetic-delivery'),
        row('attachment', 6, NEW, parentUuid='later-result', uuid='synthetic-attachment', dataFlowOn=True,
            attachment=dict(type='queued_command', prompt=text, source_uuid='synthetic-command',
                            delivery_id='synthetic-delivery', commandMode='task-notification',
                            origin=dict(kind='task-notification', producer='session-task'), rowSource='recorded',
                            runId='run-attachment', timestamp=stamp(6))),
        answer(9, 'synthetic-busy-answer'),
        duration(9.5, 'synthetic-busy-answer', 'synthetic-busy-end'),
    ]


def test_a_completion_absorbed_while_the_turn_works_on_is_settled_at_its_attachment(tmp_path):
    rows = worked_on()
    assert settled(tmp_path, rows)
    state = claude.state(record(tmp_path / 'state', started_watch() + rows))
    assert state.queue_error is None and state.turn_open is False


def test_the_removal_may_come_before_or_after_the_calls_result(tmp_path):
    rows = worked_on()
    rows[4], rows[5] = rows[5], rows[4]
    assert settled(tmp_path, rows)


def test_the_attachment_may_be_dated_one_ms_before_the_enqueue(tmp_path):
    rows = worked_on()
    early = stamp(6 - 0.001)
    rows[6]['timestamp'] = rows[6]['attachment']['timestamp'] = early
    assert settled(tmp_path, rows)


def test_a_second_enqueue_before_the_first_removal(tmp_path):
    """Another input is queued after the completion and before its removal: the completion still waits for its own
    removal and attachment."""
    rows = worked_on()
    rows.insert(2, queue('enqueue', 6.2, content='A synthetic queued input.'))
    rows.insert(-2, queue('remove', 8.2, content='A synthetic queued input.', reason='absorbed_mid_turn',
                          commandUuid='synthetic-command-2', deliveryId='synthetic-delivery-2'))
    reader = claude._Reader(record(tmp_path, started_watch() + rows))
    assert [(task.phase, task.terminal) for task in reader.background.task_states()] == [('ended', 'completed')]


def test_two_completions_removed_together_each_settle_on_their_own_ids(tmp_path):
    """Two queued items absorbed into one turn: each removal, then each attachment, is matched by its own text and
    ids; the watch's completion settles on its own pair whichever comes first."""
    rows = worked_on()
    other = 'A synthetic queued input.'
    rows.insert(2, queue('enqueue', 6.2, content=other))
    removal = rows.index(next(entry for entry in rows if entry.get('operation') == 'remove'))
    rows.insert(removal, queue('remove', 8.05, content=other, reason='absorbed_mid_turn',
                               commandUuid='synthetic-command-2', deliveryId='synthetic-delivery-2'))
    assert settled(tmp_path, rows)


REARMED_CALL, REARMED_TASK, REARMED_OUT = 'toolu_WatchQuillTwo', 'synthwatchtwo', '/synthetic/watch-two.output'


def rearmed_and_both_absorbed():
    """The watch completes, the turn re-arms it, the re-armed watch completes too, and both completions are absorbed
    into the same turn: two enqueues, two removals, two attachments, each on its own text and ids."""
    first = completed_notice()
    second = first.replace(TASK, REARMED_TASK).replace(CALL, REARMED_CALL).replace(OUT, REARMED_OUT)
    rearm = tool(6.3, NEW, REARMED_CALL, 'Bash', command='qd inbox --wait', description=DESC, run_in_background=True)
    rearm.update(uuid='rearm-call', promptId='prompt-busy')
    handle = (f'Command running in background with ID: {REARMED_TASK}. Output is being written to: {REARMED_OUT}. '
              + claude_background.BASH_ACK_GUIDANCE)
    ack = row('user', 6.4, NEW, promptId='prompt-busy', uuid='rearm-ack', parentUuid='rearm-call',
              sourceToolAssistantUUID='rearm-call',
              toolUseResult=dict(backgroundTaskId=REARMED_TASK, stdout='', stderr='', interrupted=False, isImage=False,
                                 noOutputExpected=False),
              message=dict(role='user', content=[dict(type='tool_result', tool_use_id=REARMED_CALL, is_error=False,
                                                      content=handle)]))

    def attachment(index, text, at, command, delivery):
        return row('attachment', at, NEW, uuid=f'synthetic-attachment-{index}', parentUuid='rearm-ack',
                   dataFlowOn=True, attachment=dict(
                       type='queued_command', prompt=text, source_uuid=command, delivery_id=delivery,
                       commandMode='task-notification', origin=dict(kind='task-notification', producer='session-task'),
                       rowSource='recorded', runId=f'synthetic-run-{index}', timestamp=stamp(at)))
    return [
        typed(4, 'prompt-busy', 'Run foreground work.'),
        queue('enqueue', 6, content=first),
        rearm, ack,
        queue('enqueue', 7, content=second),
        queue('remove', 8, content=first, reason='absorbed_mid_turn', commandUuid='synthetic-command-1',
              deliveryId='synthetic-delivery-1'),
        queue('remove', 8.1, content=second, reason='absorbed_mid_turn', commandUuid='synthetic-command-2',
              deliveryId='synthetic-delivery-2'),
        attachment(1, first, 6, 'synthetic-command-1', 'synthetic-delivery-1'),
        attachment(2, second, 7, 'synthetic-command-2', 'synthetic-delivery-2'),
        answer(9, 'synthetic-busy-answer'), duration(9.5, 'synthetic-busy-answer', 'synthetic-busy-end'),
    ]


def test_a_rearmed_watch_absorbed_with_the_first_leaves_both_accounted_for(tmp_path):
    """Two completions settled together: each watch ends on its own rows, so neither the first delivery nor the
    re-arm is lost, and the one absorbed watch the state names is the later one, the current watch generation whose
    batch the passive absorbed-watch alert reads."""
    path = record(tmp_path, started_watch() + rearmed_and_both_absorbed())
    reader = claude._Reader(path)
    assert [(task.call, task.phase, task.terminal) for task in reader.background.task_states()] == [
        (CALL, 'ended', 'completed'), (REARMED_CALL, 'ended', 'completed')]
    state = claude.ClaudeHarness().state(path)
    assert state.queue_error is None and state.pending_tools == ()
    assert state.absorbed_watch is not None and state.absorbed_watch.task == REARMED_TASK


@pytest.mark.parametrize('fault', ['other-reason', 'other-text', 'same-ids', 'other-delivery', 'other-source',
                                   'two-ms-early', 'value-time-differs', 'typed-turn-between', 'end-between',
                                   'compaction-between', 'sidechain', 'other-session', 'no-attachment'])
def test_near_misses_leave_the_completion_unsettled_and_the_queue_unknown(tmp_path, fault):
    rows = worked_on()
    removal = next(entry for entry in rows if entry.get('operation') == 'remove')
    attachment = next(entry for entry in rows if entry.get('type') == 'attachment')
    if fault == 'other-reason':
        removal['reason'] = 'delivered_to_agent'
    elif fault == 'other-text':
        removal['content'] += '\n'
    elif fault == 'same-ids':
        removal['deliveryId'] = removal['commandUuid']
        attachment['attachment']['delivery_id'] = removal['commandUuid']
    elif fault == 'other-delivery':
        attachment['attachment']['delivery_id'] = 'different-delivery'
    elif fault == 'other-source':
        attachment['attachment']['source_uuid'] = 'different-source'
    elif fault == 'two-ms-early':
        attachment['timestamp'] = attachment['attachment']['timestamp'] = stamp(6 - 0.002)
    elif fault == 'value-time-differs':
        attachment['attachment']['timestamp'] = stamp(6 - 0.001)
    elif fault == 'typed-turn-between':
        rows.insert(rows.index(attachment), typed(8.3, 'another-prompt', 'Another request.'))
    elif fault == 'end-between':
        rows.insert(rows.index(attachment), duration(8.3, 'later-result', 'early-end'))
    elif fault == 'compaction-between':
        rows.insert(rows.index(attachment), row('system', 8.3, NEW, subtype='compact_boundary',
                                                compactMetadata=dict(trigger='manual')))
    elif fault == 'sidechain':
        attachment['isSidechain'] = True
    elif fault == 'other-session':
        removal['sessionId'] = 'another-session'
    else:
        rows.remove(attachment)
    assert not settled(tmp_path, rows)
    assert claude.state(record(tmp_path / 'state', started_watch() + rows)).queue_error is not None


def earlier_work():
    """The completion is enqueued as a later typed turn ends; the turn's earlier work (a thinking row, a Read call and
    its result, all dated before the enqueue) is written after it; then the plain dequeue, the final answer and the
    watch's own callback turn."""
    text = completed_notice()
    call = tool(5.2, NEW, 'toolu_Earlier', 'Read', file_path='/synthetic/file')
    call['uuid'] = 'earlier-call'
    return [
        typed(4, 'prompt-later', 'A later request.'),
        queue('enqueue', 6, content=text),
        row('assistant', 5, NEW, uuid='earlier-thinking', message=dict(role='assistant', stop_reason='tool_use',
            content=[dict(type='thinking', thinking='', signature='synthetic')])),
        call,
        row('user', 5.3, NEW, promptId='prompt-later', uuid='earlier-result', parentUuid='earlier-call',
            sourceToolAssistantUUID='earlier-call', message=dict(role='user', content=[
                dict(type='tool_result', tool_use_id='toolu_Earlier', content='Synthetic result.', is_error=False)])),
        queue('dequeue', 6.4),
        dict(type='data-flow-records', sessionId=SESSION, v=1, records=[]),
        row('assistant', 6.3, NEW, uuid='later-answer', message=dict(role='assistant', stop_reason='end_turn',
            content=[dict(type='text', text='Synthetic response.')])),
        duration(6.35, 'later-answer', 'later-end'),
        row('user', 6.5, NEW, uuid='callback', parentUuid='later-end', promptSource='system', rowSource='recorded',
            turnOrigin='task_notification', promptId='prompt-callback', turnPromptId='prompt-callback',
            queueSkipAttachments=True, origin=dict(kind='task-notification', producer='session-task', runId='run-watch'),
            message=dict(role='user', content=text)),
        answer(7, 'callback-answer'),
        duration(7.1, 'callback-answer', 'callback-end'),
    ]


def test_earlier_work_written_after_the_enqueue_still_ends_in_the_turns_dequeue(tmp_path):
    rows = earlier_work()
    state = claude.state(record(tmp_path, started_watch() + rows))
    assert state.queue_error is None and state.turn_open is False
    assert settled(tmp_path / 'tasks', rows)


@pytest.mark.parametrize('fault', ['result-after-enqueue', 'result-of-another-call', 'call-after-enqueue'])
def test_earlier_work_near_misses_keep_the_queue_unknown(tmp_path, fault):
    rows = earlier_work()
    if fault == 'result-after-enqueue':
        rows[4]['timestamp'] = stamp(6.1)
    elif fault == 'result-of-another-call':
        rows[4]['message']['content'][0]['tool_use_id'] = 'toolu_Another'
    else:
        rows[3]['timestamp'] = stamp(6.1)
    assert claude.state(record(tmp_path, started_watch() + rows)).queue_error is not None
