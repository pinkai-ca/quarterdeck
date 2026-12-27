"""The Claude reader's measured progress (claude.Progress): the open turn's last measured step, dated by its own
row, with its exact identity, whether its time can be trusted and whether everything after it is known. Synthetic
records read statically; nothing is sampled. A turn opened, a call opened, a result returned and a turn ended are
steps; a queue row, an attachment, an unknown row or a child's row never is."""

from dataclasses import replace
import json

import pytest

from quarterdeck import stalled_turn
from quarterdeck.harness import claude
from quarterdeck.harness.types import State
from tests.contract.test_claude_2331_background import write
from tests.contract.test_claude_2331_launch_history_cache import modes, reader_of
from tests.contract.test_claude_own_watch import SESSION, queue, record, row, stamp, tool
from tests.unit.test_claude_data_flow_metadata import LISTED_RESPONSE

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


# -- the program's data-flow bookkeeping between steps, earlier unknown tools, bound readings, unfinished tails ---


def listed():
    """A data-flow row in the measured listed-response form: untimed bookkeeping, generated identifiers only."""
    return dict(type='data-flow-records', v=1, sessionId=SESSION, records=[LISTED_RESPONSE])


def short_calls(count, start=1):
    """A long turn of short calls, each call and its result with a listed-response row after it, as the measured
    span had them: (row, the time the mark stands at after it)."""
    rows, seconds = [], start
    for index in range(count):
        name = f'Span{chr(ord("A") + index % 26)}{index // 26}'
        rows += [(call(seconds, name), seconds), (listed(), seconds),
                 (result(seconds + 1, name), seconds + 1), (listed(), seconds + 1)]
        seconds += 2
    return rows


def test_listed_response_rows_between_short_calls_never_move_or_spend_the_mark(tmp_path):
    rows = [prompt(0)]
    path = record(tmp_path / 'cached', rows)
    sequence = 1
    for index, (entry, seconds) in enumerate(short_calls(30)):
        rows.append(entry)
        mark = appended(path, entry)
        sequence += entry['type'] != 'data-flow-records'
        assert mark is not None, 'a listed-response row never spends the mark'
        assert (mark.at, mark.sequence, mark.time_trusted, mark.tail_known) == (at(seconds), sequence, True, True)
        if index % 7 == 0:
            assert mark == progress(record(tmp_path / str(index), rows)), 'incremental and full walks agree'
    assert claude.data_flow_metadata(listed())


def test_earlier_unknown_tools_do_not_stop_the_mark_or_its_tail(tmp_path):
    """Tools held unknown before the turn stay unknown in the state; the turn's own clean steps still count."""
    unknown = dict(type='synthetic-unmeasured-row', timestamp=stamp(0), sessionId=SESSION)
    rows = [unknown, prompt(1)] + [entry for entry, _ in short_calls(5, start=2)]
    path = record(tmp_path, rows)
    state = claude.state(path)
    assert state.pending_tools is None, 'the earlier unknown stands'
    assert claude.progress(state) == claude.Progress(at(11), 0, 11, len(rows) - 1, True, True)


def test_a_bound_reading_carries_the_same_mark(tmp_path):
    rows = [prompt(0), call(1, 'A'), result(2, 'A')]
    path = record(tmp_path, rows)
    binding = claude.eligibility.Binding(VERSION, '0' * 64, {'root-turn'})
    state, _ = claude.read_bound(path, binding)
    assert claude.progress(state) == progress(record(tmp_path / 'unbound', rows)) == \
        claude.Progress(at(2), 0, 3, 3, True, True)


# A record whose last line is unfinished: the reader holds its last decoded row unfinished (claude._Reader:
# unterminated is snapshot.last_row whenever the record does not end its last line, the undecodable partial itself
# never being a row). Readers are carried over an append only from one newline-ended reading to another
# (json_record._carry), so an unfinished reading is always walked fresh, and so is the one that completes it.

def unfinished(path, entry):
    """Write the first half of ENTRY's line, unfinished; return its other half, with the line's end."""
    text = json.dumps(entry)
    with path.open('a') as stream:
        stream.write(text[:len(text) // 2])
    return text[len(text) // 2:] + '\n'


def complete(path, rest):
    with path.open('a') as stream:
        stream.write(rest)


SNAPSHOTS = pytest.mark.parametrize(('mode', 'keep_rows'), [
    ('projected', False), ('projected', True), ('compatible', False), ('compatible', True)])
READINGS = pytest.mark.parametrize('cached', [False, True], ids=['cold', 'cached'])


@SNAPSHOTS
@READINGS
def test_an_unfinished_line_after_a_step_spends_that_readings_mark_and_the_digest_decides(
        tmp_path, monkeypatch, mode, keep_rows, cached):
    """An unmeasured progress change: the result, a step, is the last decoded row, held unfinished. That reading
    carries no mark, the stall check keeps the digest it always had, and the line can only come later. Once the
    line is complete, the fresh walk gives the exact mark."""
    modes(monkeypatch, mode, keep_rows)
    rows = [prompt(0), call(1, 'A'), result(2, 'A')]
    path = record(tmp_path, rows)
    first = None
    if cached:
        assert progress(path) == claude.Progress(at(2), 0, 3, 3, True, True)
        first = reader_of(path)
        assert first is not None
    rest = unfinished(path, call(3, 'B'))
    state = claude.state(path)
    assert state.turn_open is True and claude.progress(state) is None
    assert stalled_turn.progress_at(state) is None
    assert stalled_turn.evidence(state) == stalled_turn.evidence(replace(state)), 'the digest, unchanged'
    assert reader_of(path) is None, 'an unfinished reading keeps no reader to carry'
    complete(path, rest)
    assert progress(path) == progress(record(tmp_path / 'full', rows + [call(3, 'B')])) == \
        claude.Progress(at(3), 0, 4, 4, True, True)
    assert reader_of(path) not in (None, first), 'the completing reading is a fresh walk'


@SNAPSHOTS
@READINGS
def test_an_unfinished_line_after_bookkeeping_keeps_the_mark_with_its_tail_unread(
        tmp_path, monkeypatch, mode, keep_rows, cached):
    """No progress change: the last decoded row is a queue row, held unfinished. The mark stands at the last step,
    and its tail is unknown, which the stall check says as later rows unread. The completing reading clears it."""
    modes(monkeypatch, mode, keep_rows)
    rows = [prompt(0), call(1, 'A'), result(2, 'A'), queue('enqueue', 3, content='Synthetic queued')]
    path = record(tmp_path, rows)
    first = None
    if cached:
        assert progress(path) == claude.Progress(at(2), 0, 3, 3, True, True)
        first = reader_of(path)
    rest = unfinished(path, call(4, 'B'))
    state = claude.state(path)
    assert state.turn_open is True
    assert claude.progress(state) == claude.Progress(at(2), 0, 3, 3, True, False)
    assert stalled_turn.progress_at(state) == at(2)
    complete(path, rest)
    assert progress(path) == progress(record(tmp_path / 'full', rows + [call(4, 'B')])) == \
        claude.Progress(at(4), 0, 4, 5, True, True)
    assert reader_of(path) not in (None, first)


def stall_fact(tmp_path, monkeypatch, path):
    """The stall check's own reading of a record (stalled_turn.read), through a synthetic seat of one launch: the
    fact its line and alarm are worded from, its time included."""
    from types import SimpleNamespace
    monkeypatch.setattr(stalled_turn.compaction, 'key_for', lambda launched: {'launch': 'synthetic'})
    seat = SimpleNamespace(launched=lambda: object(), record=lambda: path,
                           trusted=tmp_path / f'trusted-{path.parent.name}', harness=SimpleNamespace(state=claude.state))
    return stalled_turn.read(seat, at(10))


def test_identical_bytes_give_the_same_alarm_time_and_digest_cached_or_cold(tmp_path, monkeypatch):
    """The second run's case: a compatible reading of a cached record, rows not kept, that gains an undecodable
    unfinished line. Its prefix is proved and not decoded again, so the snapshot's last decoded row is the cached
    entry's object, not the walk's; the reader's own unterminated misses every row the walk takes. The progress
    walk holds the unfinished row by its line number instead, so the reading equals a cold one of the same bytes:
    no mark, the same digest and the same alarm time."""
    import os
    from quarterdeck.harness import claude_record
    modes(monkeypatch, 'compatible', False)
    rows = [prompt(0), call(1, 'A'), result(2, 'A')]
    cached = record(tmp_path / 'cached', rows)
    assert progress(cached) == claude.Progress(at(2), 0, 3, 3, True, True)
    rest = unfinished(cached, call(3, 'B'))
    cold = record(tmp_path / 'cold', [])
    cold.write_bytes(cached.read_bytes())
    stamp_ns = 1_798_000_000 * 10 ** 9
    for path in (cached, cold):
        os.utime(path, ns=(stamp_ns, stamp_ns))
    snapshot = claude_record.parse(cached)
    walked = claude._Reader(cached, snapshot)
    assert snapshot.last_row[0] == 3 and not any(walked.unterminated is row for _, row in snapshot.rows[:]), \
        'the reparsed prefix: the reader\'s own unterminated is not a row of the walk'
    states = [claude.state(path) for path in (cached, cold)]
    assert [claude.progress(state) for state in states] == [None, None]
    assert stalled_turn.evidence(states[0]) == stalled_turn.evidence(states[1])
    facts = [stall_fact(tmp_path, monkeypatch, path) for path in (cached, cold)]
    assert facts[0]['since'] == facts[1]['since'] and facts[0]['evidence'] == facts[1]['evidence']
    assert 'later_unread' not in facts[0] and 'later_unread' not in facts[1]
    complete(cached, rest)
    assert progress(cached) == claude.Progress(at(3), 0, 4, 4, True, True)


def test_the_public_reading_keeps_the_mark_through_its_projection_replacement(tmp_path):
    """read_snapshot replaces the walked state to add its projection usage: the mark must survive that, on the
    unbound and the bound public paths alike, while any other rebuilt state still drops it."""
    rows = [prompt(0), call(1, 'A'), result(2, 'A')]
    path = record(tmp_path, rows)
    walked = claude._Reader(path).state()
    expected = claude.progress(walked)
    assert expected == claude.Progress(at(2), 0, 3, 3, True, True)
    state, _ = claude._Reader.read_snapshot(path, claude._Reader.parse_snapshot(path))
    assert state is not walked and claude.progress(state) == expected
    assert claude.progress(claude.read(path)[0]) == expected
    binding = claude.eligibility.Binding(VERSION, '0' * 64, {'root-turn'})
    assert claude.progress(claude.read_bound(path, binding)[0]) == expected
    assert claude.progress(replace(state, projection_usage=None)) is None


def test_a_change_of_calls_of_the_same_count_is_still_a_change(tmp_path):
    """The signature names the calls themselves, not how many: one call for another is a change."""
    reader = claude._Reader(record(tmp_path, [prompt(0), call(1, 'A')]))
    before = reader.progress_signature()
    reader.pending = {'toolu_SyntheticOther': next(iter(reader.pending.values()))}
    reader.live_tools = {'toolu_SyntheticOther': 'Write'}
    after = reader.progress_signature()
    assert len(after[3]) == len(before[3]) and after != before
    reader.progress_step(call(2, 'Other'), 3, before, after, clean=True)
    assert reader.progress_mark() == claude.Progress(at(2), 0, 3, 3, True, True)
