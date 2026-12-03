"""A watch armed in an earlier turn that completes as a later typed turn ends is dequeued there (claude_background's
WatchCompletionQueue), as one armed in that turn is: measured on 2.1.331. The completion is enqueued after the
later turn's last tool result, with no foreground call running; then a plain dequeue, written before the turn's final
answer (its thinking row, then its text) and its duration, which are dated just before it; then the watch's own
callback turn. Generated records only, in the measured
shape of test_claude_own_watch."""

import pytest

from quarterdeck.harness import claude

from .test_claude_own_watch import NEW, completed_notice, duration, queue, record, row, started_watch, typed

THINK = [dict(type='thinking', thinking='', signature='synthetic')]
TEXT = [dict(type='text', text='Synthetic response.')]


def said(second, identity, parent, content, stop='end_turn'):
    return row('assistant', second, NEW, uuid=identity, parentUuid=parent,
               message=dict(role='assistant', stop_reason=stop, content=content))


def later_turn(**change):
    text = completed_notice()
    rows = started_watch() + [
        typed(3.2, 'prompt-later', 'A later request.'),
        queue('enqueue', 5, content=text),
        queue('dequeue', 6),  # written first; the final answer and its duration are dated just before it
        said(5.8, 'later-thinking', None, THINK),
        said(5.9, 'later-answer', 'later-thinking', TEXT),
        duration(5.95, 'later-answer', 'later-end'),
        row('user', 6.1, NEW, uuid='callback', parentUuid='later-end', promptSource='system', rowSource='recorded',
            turnOrigin='task_notification', promptId='prompt-callback', turnPromptId='prompt-callback',
            queueSkipAttachments=True, origin=dict(kind='task-notification', producer='session-task', runId='run-watch'),
            message=dict(role='user', content=text)),
        said(7, 'callback-answer', 'callback', TEXT),
        duration(7.1, 'callback-answer', 'callback-end'),
    ]
    named = {entry.get('uuid') or entry.get('operation'): entry for entry in rows}
    for name, fields in change.items():
        named[name.replace('_', '-')].update(fields)
    return rows


def test_a_watch_from_an_earlier_turn_dequeued_as_a_later_turn_ends_is_proved_with_its_callback(tmp_path):
    state, turns = claude.read(record(tmp_path, later_turn()))
    assert state.queue_error is None and state.turn_open is False
    assert [turn.input for turn in turns] == ['Arm the inbox watch.', 'A later request.', '']
    assert [turn.index for turn in state.completed_turns] == [0, 1, 2], 'the callback turn has its timed end'
    assert state.completed_turns[-1].timed and state.completed_turns[-1].ended.isoformat().endswith('07.100000+00:00')


@pytest.mark.parametrize('change', [
    dict(dequeue=dict(timestamp=None)),  # the dequeue dated at or before the enqueue: filled below
    dict(later_thinking=dict(message=dict(role='assistant', stop_reason='tool_use', content=THINK))),  # not its end
    dict(later_thinking=dict(timestamp='late')),  # the thinking row after the dequeue
    dict(later_answer=dict(timestamp='late')),  # the text after the dequeue
    dict(dequeue=dict(operation='remove')),  # removed, not dequeued
])
def test_near_misses_keep_the_queue_unknown(tmp_path, change):
    from .test_claude_own_watch import stamp
    for fields in change.values():
        if fields.get('timestamp') is None and 'timestamp' in fields:
            fields['timestamp'] = stamp(5)
        elif fields.get('timestamp') == 'late':
            fields['timestamp'] = stamp(6.01)
    state = claude.state(record(tmp_path, later_turn(**change)))
    assert state.queue_error == 'task notification queue unresolved'
