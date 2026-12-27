"""The Claude reader's measured progress (claude.Progress): the open turn's last measured step, dated by its own
row, with its exact identity, whether its time can be trusted and whether everything after it is known. Synthetic
records read statically; nothing is sampled. A turn opened, a call opened, a result returned and a turn ended are
steps; a queue row, an attachment, an unknown row or a child's row never is."""

from dataclasses import replace

from quarterdeck.harness import claude
from quarterdeck.harness.types import State
from tests.contract.test_claude_2331_background import write
from tests.contract.test_claude_own_watch import SESSION, queue, record, row, stamp, tool

VERSION = '2.1.358'


def prompt(seconds, text='Synthetic turn'):
    return row('user', seconds, VERSION, message=dict(role='user', content=text))


def call(seconds, name):
    return tool(seconds, VERSION, f'toolu_Synthetic{name}', 'Write', file_path='paper', content='Example')


def result(seconds, name):
    return row('user', seconds, VERSION, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=f'toolu_Synthetic{name}', content='Done')]))


def end(seconds):
    return row('system', seconds, VERSION, subtype='turn_duration')


def at(seconds):
    return claude.when(stamp(seconds))


def progress(path):
    return claude.progress(claude.state(path))


def appended(path, *entries):
    write(path, list(entries), 'a')
    return progress(path)


def test_each_step_dates_the_mark_by_its_own_row_with_its_exact_identity(tmp_path):
    path = record(tmp_path, [prompt(0)])
    assert progress(path) == claude.Progress(at(0), 0, 1, 1, True, True), 'the turn opened: its first step'
    for line, (entry, seconds) in enumerate([(call(1, 'A'), 1), (result(2, 'A'), 2), (call(3, 'B'), 3),
                                             (result(4, 'B'), 4)], start=2):
        assert appended(path, entry) == claude.Progress(at(seconds), 0, line, line, True, True)


def test_the_cached_walk_and_a_full_walk_give_the_same_mark(tmp_path):
    rows = [prompt(0)]
    path = record(tmp_path / 'cached', rows)
    progress(path)
    for index, entry in enumerate([call(1, 'A'), result(2, 'A'), queue('enqueue', 3, content='Synthetic queued'),
                                   call(4, 'B'), result(5, 'B')]):
        rows.append(entry)
        assert appended(path, entry) == progress(record(tmp_path / str(index), rows))


def test_a_second_step_at_the_same_time_moves_the_identity_and_keeps_the_time_trusted(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    first = progress(path)
    second = appended(path, call(2, 'B'))
    assert first.at == second.at == at(2)
    assert (first.sequence, first.line) == (3, 3) and (second.sequence, second.line) == (4, 4)
    assert first != second and second.time_trusted and second.tail_known


def test_a_step_stamped_earlier_moves_the_identity_but_never_the_time_back(tmp_path):
    path = record(tmp_path, [prompt(0), call(3, 'A')])
    regressed = appended(path, result(1, 'A'))
    assert regressed.at == at(3), 'monotonic: the latest of the steps own times'
    assert (regressed.sequence, regressed.line) == (3, 3) and regressed.time_trusted is False
    recovered = appended(path, call(5, 'B'))
    assert recovered.at == at(5) and recovered.time_trusted is True and recovered.sequence == 4


def test_queue_and_attachment_rows_never_move_the_mark(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    step = progress(path)
    queued = appended(path, queue('enqueue', 3, content='Synthetic queued'))
    assert queued == step, 'a queue row is no step, and the reader knows it: the tail stays known'
    later = appended(path, row('attachment', 4, VERSION, attachment=dict(type='date')))
    assert (later.at, later.turn, later.sequence, later.line) == (step.at, step.turn, step.sequence, step.line)


def test_a_row_the_reader_holds_unknown_after_the_step_leaves_the_tail_unknown_until_a_new_step(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    step = progress(path)
    unknown = appended(path, dict(type='synthetic-unmeasured-row', timestamp=stamp(3), sessionId=SESSION))
    assert unknown == replace(step, tail_known=False), 'unknown never supplies progress, and is never read past'
    again = appended(path, call(4, 'B'))
    assert again == claude.Progress(at(4), 0, 4, 5, True, True), 'only a newly measured step clears the tail'


def test_a_childs_row_after_the_step_leaves_the_tail_unknown(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    step = progress(path)
    child = dict(row('assistant', 3, VERSION, message=dict(role='assistant', stop_reason='end_turn', content=[
        dict(type='text', text='Synthetic')])), isSidechain=True)
    assert appended(path, child) == replace(step, tail_known=False)


def test_an_unreadable_line_after_the_step_leaves_the_tail_unknown(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    step = progress(path)
    with path.open('a') as stream:
        stream.write('not a row\n')
    assert progress(path) == replace(step, tail_known=False)
    assert appended(path, call(5, 'B')) == claude.Progress(at(5), 0, 4, 5, True, True), 'its line is counted'


def test_an_unfinished_last_line_leaves_the_tail_unknown(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    with path.open('a') as stream:
        stream.write('{"type": "queue-operation", "operation": "enqueue"')
    mark = progress(path)
    assert (mark.at, mark.sequence, mark.line, mark.tail_known) == (at(2), 3, 3, False)


def test_an_undated_step_leaves_the_turn_without_a_mark_for_the_rest_of_it(tmp_path):
    undated = dict(call(1, 'A'), timestamp=stamp(1).replace('+00:00', ''))
    path = record(tmp_path, [prompt(0), undated])
    assert progress(path) is None, 'no older time stands over a step the reader saw'
    assert appended(path, result(2, 'A')) is None, 'not even after a later dated step of the same turn'
    assert appended(path, end(3)) is None, 'no turn open'
    assert appended(path, prompt(4, 'Synthetic second turn')) == claude.Progress(at(4), 1, 1, 5, True, True)


def test_a_step_the_reader_holds_unknown_never_supplies_progress(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    unnamed = row('assistant', 3, VERSION, message=dict(role='assistant', stop_reason='tool_use', content=[
        dict(type='tool_use', id='toolu_SyntheticUnnamed', name='?', input={})]))
    assert appended(path, unnamed) is None
    assert appended(path, result(4, 'Unnamed')) is None


def test_the_turns_end_carries_no_mark_and_the_next_turn_starts_its_own(tmp_path):
    path = record(tmp_path, [prompt(0), call(1, 'A'), result(2, 'A')])
    assert appended(path, end(3)) is None
    assert claude.state(path).turn_open is False
    assert appended(path, prompt(4, 'Synthetic second turn')) == claude.Progress(at(4), 1, 1, 5, True, True)
    assert appended(path, call(5, 'B')) == claude.Progress(at(5), 1, 2, 6, True, True)


def test_a_state_without_the_mark_gives_none():
    assert claude.progress(State(turn_open=True)) is None


def test_a_state_rebuilt_from_the_reading_drops_the_mark(tmp_path):
    state = claude.state(record(tmp_path, [prompt(0), call(1, 'A')]))
    assert claude.progress(state) is not None
    assert claude.progress(replace(state)) is None, 'kept out of the fields: a rebuilt state is not the reading'
    assert replace(state) == state, 'and out of comparisons'
