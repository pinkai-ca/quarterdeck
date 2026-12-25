"""Synthetic Claude Code tool starts, in disk order. Only ordinary blocks account for calls."""
from dataclasses import replace
import json
import uuid

import pytest

from quarterdeck.harness import claude, json_record
from quarterdeck.harness.types import ActiveTool, ToolCall
from tests.contract.test_claude_2331_background import write
from tests.contract.test_claude_2331_launch_history_cache import modes, reader_of
from tests.contract.test_claude_own_watch import SESSION, record, row, stamp, tool
from tests.unit import claude_first_read


VERSION = '2.1.358'
CALL, OTHER = 'toolu_SyntheticWrite', 'toolu_SyntheticOther'
PROMPT = row('user', 0, VERSION, message=dict(role='user', content='Synthetic turn'))
START = dict(type='call-started', sessionId=SESSION, timestamp=stamp(1), toolUseId=CALL, name='Write',
             input=dict(file_path='paper'), promptUuid=str(uuid.UUID(int=1)), lastRowUuid=str(uuid.UUID(int=2)))
BLOCK = tool(2, VERSION, CALL, 'Write', file_path='paper', content='Example')
END = row('system', 5, VERSION, subtype='turn_duration')


def result(call):
    return row('user', 4, VERSION, message=dict(role='user', content=[
        dict(type='tool_result', tool_use_id=call, content='Done')]))


RESULT = result(CALL)


@pytest.mark.parametrize('mode', ['projected', 'compatible'])
@pytest.mark.parametrize('keep_rows', [False, True])
def test_cached_append_agrees_with_full_walk_even_when_a_duplicate_follows(tmp_path, monkeypatch, mode, keep_rows):
    modes(monkeypatch, mode, keep_rows)
    rows = [PROMPT]
    path = record(tmp_path / 'cached', rows)
    probe = claude_first_read.watch(monkeypatch, path)
    probe.label('first')
    assert claude.state(path).pending_tools == (), probe.report()
    probe.label('reader_of')
    reader = reader_of(path)
    assert reader is not None, probe.report()
    for index, (entry, pending, since) in enumerate([
        (START, ('Write',), 1), (BLOCK, ('Write',), 2), (RESULT, (), None), (END, (), None),
        (PROMPT, (), None), (BLOCK, None, 2), (RESULT, None, None), (END, None, None),
    ]):
        rows.append(entry)
        write(path, [entry], 'a')
        step = f'append {index}'
        probe.label(step)
        state, turns = claude.read(path)
        probe.label(f'reader_of {index}')
        assert reader_of(path) is reader, probe.report()
        fresh, full = claude.read(record(tmp_path / str(index), rows))
        assert replace(fresh, last_write=state.last_write) == state and full == turns, probe.report(step)
        assert state.pending_tools == pending, probe.report(step)
        expected = () if since is None else (ActiveTool('Write', claude.when(stamp(since))),)
        assert state.active_tools == expected, probe.report(step)
        if entry is END:
            assert state.turn_open is False and turns[0].tools == (ToolCall('Write', 2),), probe.report(step)
        if entry is START:
            assert state.turn_open is True and state.open_tool == 'Write', probe.report(step)
            assert not reader.pending and not reader.live_tools, probe.report(step)


@pytest.mark.parametrize('mode', ['projected', 'compatible'])
@pytest.mark.parametrize('keep_rows', [False, True])
def test_result_before_the_marked_call_stays_unknown_at_every_append(tmp_path, monkeypatch, mode, keep_rows):
    modes(monkeypatch, mode, keep_rows)
    rows = [PROMPT, START]
    path = record(tmp_path / 'cached', rows)
    probe = claude_first_read.watch(monkeypatch, path)
    probe.label('first')
    assert claude.state(path).pending_tools == ('Write',), probe.report()
    probe.label('reader_of')
    reader = reader_of(path)
    assert reader is not None and CALL not in reader.live_tools, probe.report()
    for entry in (RESULT, BLOCK, RESULT, END):
        rows.append(entry)
        write(path, [entry], 'a')
        step = f'append {len(rows)}'
        probe.label(step)
        state, turns = claude.read(path)
        probe.label(f'reader_of {len(rows)}')
        assert reader_of(path) is reader and not reader.tools_known, probe.report()
        fresh, full = claude.read(record(tmp_path / str(len(rows)), rows))
        assert state.pending_tools is None and fresh.pending_tools is None, probe.report(step)
        assert replace(fresh, last_write=state.last_write) == state and full == turns, probe.report(step)
    assert state.turn_open is False and not state.active_tools, probe.report(step)
    assert turns[0].tools == (ToolCall('?', None), ToolCall('Write', 2)), probe.report(step)


def left_whole_without_text(folder, monkeypatch):
    """What [False-compatible] of the sibling above leaves in the cache at its path: the whole record read without its
    text, a reader kept on it after the turn's end. pytest removes a passed test's folder and gives the next test of the
    same name its number, so a later sibling on that worker can read the same path, through a cache this module never
    clears. FOLDER is the caller's own, so no other test of this module reads the same path."""
    modes(monkeypatch, 'compatible', False)
    path = record(folder, [PROMPT, START, RESULT, BLOCK, RESULT, END])
    assert claude.state(path).pending_tools is None
    old = reader_of(path)
    assert old is not None
    monkeypatch.setattr(json_record, '_KEEP_ROWS', True)  # [True-compatible]
    path.unlink()
    record(folder, [PROMPT, START])
    return path, old


def test_a_whole_reading_kept_without_text_is_no_prefix_of_one_that_keeps_rows(tmp_path, monkeypatch):
    """The record left read whole without its text proves no prefix of the new one: the reading is cold, its lines its
    own, and the old reader, ahead of the new rows, is not carried into it."""
    path, old = left_whole_without_text(tmp_path / 'modes-in-turn', monkeypatch)
    probe = claude_first_read.watch(monkeypatch, path)
    probe.label('first')
    assert claude.state(path).pending_tools == ('Write',), probe.report()
    assert reader_of(path) is not old
    assert json_record._snapshots[path].complete_lines == 2


AT_YEAR = stamp(0)[:4]
WORDS = frozenset({'absent', 'projected', 'ordinary', 'whole-text', 'whole-bytes', 'scan', 'scan-prefix',
                   'scan-refused', 'entry', 'none', 'new', 'carried', 'unknown', 'other', *claude_first_read.KINDS})
FACTS = frozenset({*claude_first_read.reading('first'), 'before', 'first', 'named', 'readings', 'readers',
                   'first_clear', 'ordinal', 'open', 'call_root', 'started_calls', 'children_calls', 'tools_known',
                   'turn_open', 'pending', 'active', 'input_id', 'queue_error', 'error', 'row', 'kind', 'where'})


def facts_only(text, tmp_path):
    """A report holds fixed keys, words, counts and booleans, and nothing of the record, its rows or its path."""
    for value in (SESSION, CALL, OTHER, 'toolu', 'synthetic', 'paper', 'example', str(tmp_path), str(AT_YEAR)):
        assert value.lower() not in text.lower()

    def check(value):
        if isinstance(value, dict):
            assert set(value) <= FACTS
            for item in value.values():
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, str):
            forms = (claude_first_read.NAME, claude_first_read.CLASS, claude_first_read.LABEL)
            assert value in WORDS or any(form.fullmatch(value) for form in forms), 'an unlisted word'
        else:
            assert value is None or type(value) in (bool, int)
    report = json.loads(text)
    check(report)
    return report


@pytest.mark.parametrize('mode', ['projected', 'compatible'])
@pytest.mark.parametrize('keep_rows', [False, True])
def test_the_first_read_facts_show_a_cold_walk_in_every_mode(tmp_path, monkeypatch, mode, keep_rows):
    """Each case reads a path of its own: the four share one numbered folder on a worker (left_whole_without_text),
    and none clears the cache, so a shared path would show the case before it."""
    modes(monkeypatch, mode, keep_rows)
    path = record(tmp_path / f'cold-{mode}-{int(keep_rows)}', [PROMPT, START])
    probe = claude_first_read.watch(monkeypatch, path)
    probe.label('first')
    assert claude.state(path).pending_tools == ('Write',)
    first = facts_only(probe.report(), tmp_path)['first']
    decode = ['scan'] if mode == 'projected' else ['scan-refused', 'whole-text' if keep_rows else 'whole-bytes']
    assert first['entry_before'] == 'absent' and first['decode'] == decode and first['walk'] == 'new'
    assert first['decode_base'] == (None if mode == 'projected' else 'none')
    assert first['entry_after'] == ('projected' if mode == 'projected' else decode[-1])
    assert first['lines_counted'] == first['lines_present'] == first['rows'] == first['rows_taken'] == 2
    assert first['reader'] == dict(ordinal=0, open=True, call_root=True, started_calls=1, children_calls=0,
                                   tools_known=True)
    assert first['state']['turn_open'] is True and first['state']['pending'] == 1 and first['state']['active'] == 1
    assert first['clears'] == first['take_errors'] == first['later_states'] == 0 and first['first_error'] is None
    probe.label('reader_of')
    reader_of(path)
    report = facts_only(probe.report('reader_of'), tmp_path)
    assert report['first'] == first and report['named']['reading'] == 'reader_of' and report['named']['state'] is None
    assert report['first_clear'] == [None]


def test_the_first_read_facts_name_a_row_the_reader_could_not_take(tmp_path, monkeypatch):
    """A prompt whose taking raises, caught as a row not taken: the same closed turn with unknown tools, told apart
    by the row, its kind and the function that cleared the tools."""
    path = record(tmp_path / 'untaken', [PROMPT, START])  # its own path: the next test's name shares its folder
    probe = claude_first_read.watch(monkeypatch, path)

    def unreadable_prompt(*_args):
        raise TypeError('generated')
    monkeypatch.setattr(claude._Reader, 'user', unreadable_prompt)  # taken from take() alone
    probe.label('first')
    assert claude.state(path).pending_tools is None
    report = facts_only(probe.report(), tmp_path)
    first = report['first']
    assert first['first_error'] == dict(error='TypeError', row=0, kind='user', where='unreadable_prompt')
    assert first['state']['turn_open'] is False and first['state']['pending'] == 'unknown'
    assert first['reader']['open'] is False and first['reader']['call_root'] is None
    assert report['first_clear'] == [dict(where='unknown_tools', reading='first')]


def test_the_first_read_facts_name_a_carried_reader_ahead_of_the_rows(tmp_path, monkeypatch):
    """A first read that returns a closed turn with unknown tools, made by the route the cache took before it refused
    the entry kept without its text: the old reader carried over rows it never took. Its facts tell it from a cold walk
    and from a row not taken."""
    path, old = left_whole_without_text(tmp_path / 'carried', monkeypatch)
    monkeypatch.setattr(json_record._snapshots[path], 'prefix_sha256', None)  # as the entry read before the guard
    probe = claude_first_read.watch(monkeypatch, path)
    probe.label('first')
    assert claude.state(path).pending_tools is None
    first = facts_only(probe.report(), tmp_path)['first']
    assert first['entry_before'] == 'whole-text' and first['reader_before'] is True
    assert first['decode'] == ['scan-refused', 'whole-text'] and first['decode_base'] == 'entry'
    assert first['walk'] == 'carried' and first['carried_count'] == 6 and first['rows'] == 2
    assert first['lines_counted'] == 8 and first['lines_present'] == 2 and first['rows_taken'] == 0
    assert first['state']['turn_open'] is False and first['state']['pending'] == 'unknown'
    assert first['reader']['open'] is False and first['reader']['tools_known'] is False
    assert reader_of(path) is old


def test_a_start_alone_never_supplies_a_watch(tmp_path):
    notice = dict(START, name='Bash', input=dict(command='qd inbox --wait', run_in_background=True))
    path = record(tmp_path, [PROMPT, notice])
    state = claude.state(path)
    assert state.pending_tools == ('Bash',)
    assert state.active_tools == (ActiveTool('Bash', claude.when(stamp(1))),)
    assert not reader_of(path).background.calls
    write(path, [END], 'a')
    state, turns = claude.read(path)
    assert state.pending_tools is None and not state.active_tools and not turns[0].tools


def test_parallel_starts_join_by_id_and_only_their_ordinary_results_count(tmp_path):
    path = record(tmp_path, [PROMPT, START, dict(START, toolUseId=OTHER, name='Edit')])
    assert claude.state(path).pending_tools == ('Write', 'Edit')
    write(path, [tool(2, VERSION, OTHER, 'Edit'), result(OTHER)], 'a')
    assert claude.state(path).pending_tools == ('Write',)
    write(path, [BLOCK, RESULT, END], 'a')
    state, turns = claude.read(path)
    assert state.pending_tools == () and turns[0].tools == (ToolCall('Edit', 2), ToolCall('Write', 2))


def test_read_without_a_start_beside_a_marked_write_is_ordinary(tmp_path):
    read = tool(2, VERSION, OTHER, 'Read', file_path='paper')
    rows = [read, BLOCK, RESULT, result(OTHER), END]
    path = record(tmp_path, [PROMPT, START, read])
    assert set(claude.state(path).pending_tools) == {'Read', 'Write'}
    write(path, rows[1:], 'a')
    state, turns = claude.read(path)
    assert state.pending_tools == () and turns[0].tools == (ToolCall('Write', 2), ToolCall('Read', 2))
    assert turns == claude.turns(record(tmp_path / 'ordinary', [PROMPT, *rows]))


@pytest.mark.parametrize('key', tuple(START))
def test_each_field_is_required(tmp_path, key):
    missing = {k: v for k, v in START.items() if k != key}
    assert claude.state(record(tmp_path, [PROMPT, missing, BLOCK, RESULT, END])).pending_tools is None


@pytest.mark.parametrize('change', [
    dict(type='call-ended'), dict(extra=True), dict(version=VERSION), dict(isSidechain=False), dict(isSidechain=True),
    dict(sessionId=[]), dict(sessionId='foreign'), dict(timestamp=1), dict(timestamp='bad'), dict(timestamp='2034-01-02'),
    dict(toolUseId=[]), dict(toolUseId='other'), dict(toolUseId='toolu_'), dict(toolUseId='toolu_a/b'),
    dict(name=False), dict(name=''), dict(input=[]), dict(input=None), dict(promptUuid=None), dict(lastRowUuid=1),
    dict(promptUuid='invalid'), dict(lastRowUuid='22222222222242228222222222222222'),
])
def test_unmeasured_shape_is_unknown_even_after_an_ordinary_call(tmp_path, change):
    path = record(tmp_path, [PROMPT, dict(START, **change), BLOCK, RESULT, END])
    assert claude.state(path).pending_tools is None


@pytest.mark.parametrize('change', [
    dict(version='2.1.355'), dict(version='2.1.357'), dict(version='2.1.359'), dict(version=VERSION + '.0'),
    dict(version=[VERSION]), dict(version=None), dict(sessionId='other'), dict(session_id='other'),
    dict(isSidechain=True), dict(isSidechain=0), dict(isVirtual=True),
])
def test_only_this_sessions_root_turn_and_block_supply_release_evidence(tmp_path, change):
    opener = dict(PROMPT, **change)
    assert claude.state(record(tmp_path / 'open', [opener, START])).pending_tools is None
    assert claude.state(record(tmp_path / 'join', [PROMPT, START, dict(BLOCK, **change)])).pending_tools is None


def test_no_inference_from_an_earlier_turn_or_intervening_version(tmp_path):
    bare = PROMPT.copy()
    del bare['version']
    assert claude.state(record(tmp_path / 'bare', [PROMPT, END, bare, START])).pending_tools is None
    mixed = [PROMPT, row('system', 1, '2.1.357'), row('system', 1, VERSION), START]
    assert claude.state(record(tmp_path / 'mixed', mixed)).pending_tools is None
    fresh = [dict(PROMPT, version='2.1.357'), dict(END, version='2.1.357'), PROMPT, START]
    assert claude.state(record(tmp_path / 'new', fresh)).pending_tools == ('Write',)


def test_a_binding_does_not_change_the_literal_release(tmp_path):
    for version in ('2.1.357', VERSION, '2.1.359'):
        binding = claude.eligibility.Binding(version, '0' * 64, {'root-turn'})
        path = record(tmp_path / version, [dict(PROMPT, version=version), START])
        state, _ = claude.read_bound(path, binding)
        assert state.pending_tools == (('Write',) if version == VERSION else None)


def test_a_different_id_with_the_same_name_cannot_pair_by_time_or_name(tmp_path):
    path = record(tmp_path, [PROMPT, START, tool(1, VERSION, OTHER, 'Write'), result(OTHER)])
    assert claude.state(path).pending_tools == ('Write',)
    write(path, [END], 'a')
    assert claude.state(path).pending_tools is None


@pytest.mark.parametrize('rows', [
    [START, PROMPT], [PROMPT, END, START], [PROMPT, BLOCK, START], [PROMPT, BLOCK, RESULT, START],
    [PROMPT, BLOCK, RESULT, END, PROMPT, START], [PROMPT, START, START], [PROMPT, START, BLOCK, RESULT, START],
    [PROMPT, START, END], [PROMPT, START, PROMPT], [PROMPT, START, END, PROMPT, BLOCK, RESULT, END],
    [PROMPT, START, RESULT, BLOCK], [PROMPT, START, tool(2, VERSION, CALL, 'Read')],
    [PROMPT, START, BLOCK, BLOCK], [PROMPT, START, BLOCK, RESULT, BLOCK, RESULT],
    [PROMPT, START, dict(BLOCK, message=dict(role='assistant', content=BLOCK['message']['content'] * 2))],
    [PROMPT, START, BLOCK, dict(RESULT, sessionId='other')], [PROMPT, START, BLOCK, RESULT, dict(END, version='2.1.357')],
    [PROMPT, dict(type='unlisted'), START, BLOCK, RESULT, END],
    [PROMPT, START, dict(type='unlisted'), BLOCK, RESULT, END],
])
def test_order_scope_and_independent_doubt_hold(tmp_path, rows):
    assert claude.state(record(tmp_path, rows)).pending_tools is None


def test_decline_with_the_same_nested_id_cannot_settle_or_be_forgotten(tmp_path):
    path = record(tmp_path, [PROMPT, START, dict(type='declined-call', sessionId=SESSION, call=dict(id=CALL))])
    state = claude.state(path)
    assert state.pending_tools is None and state.active_tools == (ActiveTool('Write', claude.when(stamp(1))),)
    write(path, [BLOCK, RESULT, END], 'a')
    state, turns = claude.read(path)
    assert state.pending_tools is None and turns[0].tools == (ToolCall('Write', 2),)


@pytest.mark.parametrize('prefix, tail', [([PROMPT], START), ([PROMPT, START], BLOCK)])
def test_unterminated_notice_or_block_is_not_evidence(tmp_path, prefix, tail):
    path = record(tmp_path, prefix)
    with path.open('a') as stream:
        stream.write(json.dumps(tail))
    assert claude.state(path).pending_tools is None
    with path.open('a') as stream:
        stream.write('\n')
    assert claude.state(path).pending_tools == ('Write',)
