"""Synthetic Claude Code tool starts, in disk order. Only ordinary blocks account for calls."""
from dataclasses import replace
import json

import pytest

from quarterdeck.harness import claude
from quarterdeck.harness.types import ActiveTool, ToolCall
from tests.contract.test_claude_2331_background import write
from tests.contract.test_claude_2331_launch_history_cache import modes, reader_of
from tests.contract.test_claude_own_watch import SESSION, record, row, stamp, tool


VERSION = '2.1.358'
CALL, OTHER = 'toolu_SyntheticWrite', 'toolu_SyntheticOther'
PROMPT = row('user', 0, VERSION, message=dict(role='user', content='Synthetic turn'))
START = dict(type='call-started', sessionId=SESSION, timestamp=stamp(1), toolUseId=CALL, name='Write',
             input=dict(file_path='paper'), promptUuid='11111111-1111-4111-8111-111111111111',
             lastRowUuid='22222222-2222-4222-8222-222222222222')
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
    assert claude.state(path).pending_tools == ()
    reader = reader_of(path)
    assert reader is not None
    for index, (entry, pending, since) in enumerate([
        (START, ('Write',), 1), (BLOCK, ('Write',), 2), (RESULT, (), None), (END, (), None),
        (PROMPT, (), None), (BLOCK, None, 2), (RESULT, None, None), (END, None, None),
    ]):
        rows.append(entry)
        write(path, [entry], 'a')
        state, turns = claude.read(path)
        assert reader_of(path) is reader
        fresh, full = claude.read(record(tmp_path / str(index), rows))
        assert replace(fresh, last_write=state.last_write) == state and full == turns
        assert state.pending_tools == pending
        expected = () if since is None else (ActiveTool('Write', claude.when(stamp(since))),)
        assert state.active_tools == expected
        if entry is END:
            assert state.turn_open is False and turns[0].tools == (ToolCall('Write', 2),)
        if entry is START:
            assert state.turn_open is True and state.open_tool == 'Write'
            assert not reader.pending and not reader.live_tools


@pytest.mark.parametrize('mode', ['projected', 'compatible'])
@pytest.mark.parametrize('keep_rows', [False, True])
def test_result_before_the_marked_call_stays_unknown_at_every_append(tmp_path, monkeypatch, mode, keep_rows):
    modes(monkeypatch, mode, keep_rows)
    rows = [PROMPT, START]
    path = record(tmp_path / 'cached', rows)
    assert claude.state(path).pending_tools == ('Write',)
    reader = reader_of(path)
    assert reader is not None and CALL not in reader.live_tools
    for entry in (RESULT, BLOCK, RESULT, END):
        rows.append(entry)
        write(path, [entry], 'a')
        state, turns = claude.read(path)
        assert reader_of(path) is reader and not reader.tools_known
        fresh, full = claude.read(record(tmp_path / str(len(rows)), rows))
        assert state.pending_tools is None and fresh.pending_tools is None
        assert replace(fresh, last_write=state.last_write) == state and full == turns
    assert state.turn_open is False and not state.active_tools
    assert turns[0].tools == (ToolCall('?', None), ToolCall('Write', 2))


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
