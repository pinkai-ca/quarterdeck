"""A watch-opened turn whose response makes several tool calls at once is proved to its end (claude._WatchTurn).

One model response with several tool calls is recorded as one assistant row per call, each parented to the one
before, and each result parented to its own call: a small tree. Generated records only, in the measured 2.1.331 shape
of test_claude_own_watch's watch callback."""

import pytest

from quarterdeck.harness import claude

from .test_claude_own_watch import NEW, record, row, stamp, standalone_watch_callback, started_watch

PROMPT = 'prompt-callback'


def call(second, identity, parent, message, tool_id):
    return row('assistant', second, NEW, uuid=identity, parentUuid=parent, message=dict(
        id=message, role='assistant', stop_reason='tool_use',
        content=[dict(type='tool_use', id=tool_id, name='Read', input=dict(file_path='/synthetic/file'))]))


def result(second, identity, call_row, tool_id, *, source=None):
    return row('user', second, NEW, uuid=identity, parentUuid=call_row, promptId=PROMPT,
               sourceToolAssistantUUID=call_row if source is None else source,
               message=dict(role='user', content=[dict(type='tool_result', tool_use_id=tool_id,
                                                        content='synthetic result', is_error=False)]))


def turn(calls=2, *, results=None, between=None, end_parent=None):
    """The watch callback, whose response makes ``calls`` tool calls at once; then their results, a final answer
    and the duration row. ``results`` reorders or replaces the result rows; ``between`` is put after the first."""
    prefix, delivery = started_watch(), standalone_watch_callback()
    callback_rows, final, ending = delivery[:-2], delivery[-2], delivery[-1]
    context = callback_rows[-1]['uuid']
    rows, parent = [], context
    for index in range(calls):
        rows.append(call(4.2 + index * 0.01, f'call-{index}', parent, 'message-calls', f'toolu_Synth{index}'))
        parent = f'call-{index}'
    answers = [result(4.4 + index * 0.01, f'result-{index}', f'call-{index}', f'toolu_Synth{index}')
               for index in range(calls)]
    if results is not None:
        answers = results(answers)
    if between is not None:
        answers.insert(1, between)
    last = answers[-1]['uuid'] if answers else parent
    final.update(parentUuid=last, timestamp=stamp(4.8))
    final['message']['id'] = 'message-answer'
    ending.update(parentUuid=final['uuid'] if end_parent is None else end_parent)
    return prefix + callback_rows + rows + answers + [final, ending]


def proved(tmp_path, rows):
    state = claude.state(record(tmp_path, rows))
    assert state.turn_open is False and state.input_id == PROMPT
    ending = state.completed_turns[-1]
    return ending.started == state.last_input_at and ending.timed


def test_a_single_call_is_proved_as_before(tmp_path):
    assert proved(tmp_path, turn(1))


def test_two_parallel_calls_are_proved(tmp_path):
    """The desk's shape: two calls of one message, each result parented to its own call."""
    assert proved(tmp_path, turn(2))


def test_three_parallel_calls_are_proved_in_any_result_order(tmp_path):
    assert proved(tmp_path, turn(3))
    assert proved(tmp_path / 'reversed', turn(3, results=reversed_in_time))


def reversed_in_time(answers):
    """The results finish in the reverse of their calls' order, each written, and dated, as it finishes."""
    answers = answers[::-1]
    for index, entry in enumerate(answers):
        entry['timestamp'] = stamp(4.4 + index * 0.01)
    return answers


def test_results_dated_out_of_their_written_order_drop_the_lineage(tmp_path):
    """The existing time-order rule stands for results too: a later row dated before the lineage's latest drops it."""
    assert not proved(tmp_path, turn(3, results=lambda answers: answers[::-1]))


def test_an_unanswered_call_at_the_duration_row_leaves_the_turn_unproved(tmp_path):
    rows = turn(2, results=lambda answers: answers[:1])
    final, ending = rows[-2], rows[-1]
    rows.remove(final)  # no new message: the duration row follows the one answered call
    ending.update(parentUuid='result-0')
    assert not proved(tmp_path, rows)


def test_a_result_naming_another_lineages_call_drops_the_lineage(tmp_path):
    def foreign(answers):
        answers[1].update(parentUuid='call-elsewhere', sourceToolAssistantUUID='call-elsewhere')
        return answers
    assert not proved(tmp_path, turn(2, results=foreign))


def test_a_foreign_row_between_drops_the_lineage(tmp_path):
    stranger = row('attachment', 4.405, NEW, uuid='stranger', parentUuid='somewhere-else',
                   attachment=dict(type='session_context'))
    assert not proved(tmp_path, turn(2, between=stranger))


def test_a_result_before_its_call_drops_the_lineage(tmp_path):
    rows = turn(2)
    second_call = next(entry for entry in rows if entry.get('uuid') == 'call-1')
    second_result = next(entry for entry in rows if entry.get('uuid') == 'result-1')
    rows.remove(second_result)
    rows.insert(rows.index(second_call), second_result)  # the result is written before its own call
    assert not proved(tmp_path, rows)


def test_a_new_message_before_every_call_is_answered_drops_the_lineage(tmp_path):
    rows = turn(2, results=lambda answers: answers[:1])  # the answer follows only the first result
    assert not proved(tmp_path, rows)
