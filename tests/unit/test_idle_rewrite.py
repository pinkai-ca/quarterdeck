"""Synthetic call clocks and counter evidence. No transcript text is used by the estimate."""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import ledger
from quarterdeck.harness import cache_rewrite, claude, codex, opencode_record, pi
from quarterdeck.post import Store
from tests.contract.test_claude_2331_background import AT, SESSION, compact, duration, prompt, row


def split(short, long):
    return dict(ephemeral_5m_input_tokens=short, ephemeral_1h_input_tokens=long)


def call(second, read, write, **extra):
    at = AT + timedelta(seconds=second)
    usage = dict(read=read, write=write, **extra)
    return cache_rewrite.Call.measured(at, at, usage, 'read', 'write')


@pytest.mark.parametrize('gap,prior,expected', [
    (299, split(50, 0), 0), (300, split(50, 0), 0), (300.001, split(50, 0), 80),
    (3600, split(0, 50), 0), (3601, split(0, 50), 80), (3500, split(20, 30), 0),
    (3601, split(20, 30), 80), (5000, split(20, 20), 0), (5000, None, 0),
    (5000, {'ephemeral_5m_input_tokens': 50}, 0), (5000, split(False, 50), 0),
])
def test_only_previous_lifetime_and_only_shortfall(gap, prior, expected):
    history = cache_rewrite.History()
    assert history.advance(call(0, 100, 50, cache_creation=prior)) == 0
    assert history.advance(call(gap, 70, 100, cache_creation=split(0, 100))) == expected


def test_default_and_missing_evidence():
    assert cache_rewrite.DEFAULT_CACHE_SECONDS == 3600
    assert cache_rewrite.timestamp('2032-01-01T12:00:00') is None
    assert cache_rewrite.Call.measured(AT, AT, {}, 'read', 'write') is None
    assert cache_rewrite.Call.measured(AT, AT, {'write': 3}, 'read', 'write') is None
    history = cache_rewrite.History()
    for second, expected in [(0, 0), (3600, 0), (7201, 10)]:
        assert history.advance(call(second, 100, 10)) == expected
    for bad in [call(7200, 0, 90), call(7201, 0, 90), call(8000, False, 90), None]:
        history.clear()
        history.advance(call(7201, 100, 10))
        assert history.advance(bad) == 0
        assert history.advance(call(20000, 0, 70)) == 0


def exchange(n, at, read, write):
    request = row('api-request', at, id=f'request-{n}', querySource='repl_main_thread')
    usage = dict(input_tokens=3, output_tokens=4, cache_read_input_tokens=read,
                 cache_creation_input_tokens=write, cache_creation=split(0, write))
    reply = row('assistant', at + 1, requestId=f'wire-{n}', requestRef=request['id'], madeBy='model',
                message=dict(id=f'message-{n}', role='assistant', model='model', stop_reason='end_turn',
                             content=[dict(type='text', text='done')], usage=usage))
    return [prompt(at - 1), request, reply, duration(at + 2)]


def write_rows(path, rows, mode='w'):
    with path.open(mode) as stream:
        for entry in rows:
            stream.write(json.dumps(entry) + '\n')


@pytest.mark.parametrize('read,write,expected', [(0, 200, 200), (0, 220, 200), (120, 100, 80),
                                                (200, 30, 0), (250, 30, 0)])
def test_wake_full_and_incremental_count_each_message_once(tmp_path, read, write, expected):
    path = tmp_path / (SESSION + '.jsonl')
    first = exchange(1, 1, 170, 30)
    wake = exchange(2, 8000, read, write)
    wake.insert(2, dict(wake[2], timestamp=(AT + timedelta(seconds=8000.5)).isoformat()))
    write_rows(path, first)
    assert [t.idle_rewrite for t in claude.turns(path)] == [0]
    write_rows(path, wake, 'a')
    appended = claude.turns(path)
    other = tmp_path / 'fresh'
    other.mkdir()
    write_rows(other / path.name, first + wake)
    assert appended == claude.turns(other / path.name)
    assert [t.idle_rewrite for t in appended] == [0, expected]
    assert appended[-1].tokens.cache_written == write
    assert appended[-1].tokens.read_uncached == 3


@pytest.mark.parametrize('reason', ['compact', 'fresh', 'missing', 'overlap', 'duplicate', 'broken', 'foreign'])
def test_unproved_pair_keeps_all_writes(tmp_path, reason):
    path = tmp_path / (SESSION + '.jsonl')
    first, wake = exchange(1, 1, 170, 30), exchange(2, 8000, 0, 200)
    if reason == 'compact':
        first.append(compact(4))
    elif reason == 'fresh':
        first = []
    elif reason == 'missing':
        del first[2]['message']['usage']['cache_read_input_tokens']
    elif reason == 'overlap':
        wake[1]['timestamp'] = first[2]['timestamp']
    elif reason == 'duplicate':
        wake.insert(2, dict(wake[1]))
    elif reason == 'broken':
        first.append(None)
    elif reason == 'foreign':
        wake[1]['sessionId'] = 'different'
    write_rows(path, first + wake)
    turn = claude.turns(path)[-1]
    assert turn.idle_rewrite == 0 and turn.tokens.cache_written == 200


def test_two_calls_in_one_turn_only_the_wake_is_expired(tmp_path):
    path = tmp_path / (SESSION + '.jsonl')
    first, wake = exchange(1, 1, 170, 30), exchange(2, 8000, 0, 200)
    follow = exchange(3, 8010, 0, 50)
    write_rows(path, first + wake[:-1] + follow[1:])
    turn = claude.turns(path)[-1]
    assert (turn.idle_rewrite, turn.tokens.cache_written) == (200, 250)


def test_breakdown_is_sparse_and_does_not_reprice_or_move_usage(tmp_path):
    path = tmp_path / (SESSION + '.jsonl')
    write_rows(path, exchange(1, 1, 170, 30) + exchange(2, 8000, 0, 220))
    turns = claude.turns(path)
    store = Store(tmp_path)
    before = [replace(t, idle_rewrite=0) for t in turns]
    with ledger.Ledger(tmp_path / 'ledger.sqlite') as book:
        def ingest(rows):
            return book.ingest('worker', 'pool', path, rows, store)

        def totals():
            return [book.rollup(by) for by in ('pool', 'seat', 'order')]

        def estimates():
            return book.db.execute('SELECT turn,tokens FROM turn_idle_rewrites').fetchall()

        assert ingest(before) == 2
        billed = totals()
        assert ingest(turns) == 1 and estimates() == [(turns[-1].index, 200)]
        assert ingest(turns) == 0 and totals() == billed
        assert ingest(before) == 1 and estimates() == []
        assert ingest(turns) == 1 and totals() == billed
        book.db.execute('INSERT OR REPLACE INTO turns SELECT * FROM turns WHERE turn=?', (turns[-1].index,))
        assert estimates() == []


def stamp(seconds):
    return (AT + timedelta(seconds=seconds)).isoformat()


@pytest.mark.parametrize('missing', [False, True])
def test_pi_linked_calls_require_explicit_cache_counters(tmp_path, missing):
    rows = [dict(type='session', id='session', timestamp=stamp(0))]
    parent = None
    for n, at in enumerate([1, 5000]):
        usage = dict(input=2, output=5)
        if not missing:
            usage.update(cacheRead=10, cacheWrite=40)
        rows.extend([dict(type='message', id=f'u{n}', parentId=parent, timestamp=stamp(at),
                          message=dict(role='user', content='input')),
                     dict(type='message', id=f'a{n}', parentId=f'u{n}', timestamp=stamp(at + 1),
                          message=dict(role='assistant', model='model', usage=usage, stopReason='stop',
                                       content=[dict(type='text', text='answer')]))])
        parent = f'a{n}'
    path = tmp_path / 'record.jsonl'
    write_rows(path, rows)
    assert [t.idle_rewrite for t in pi.turns(path)] == [0, 0 if missing else 40]


@pytest.mark.parametrize('write', [None, 40])
def test_codex_usage_follows_a_response(tmp_path, write):
    rows = []
    for at in [1, 5000]:
        counts = dict(input_tokens=80, cached_input_tokens=10, output_tokens=4)
        if write is not None:
            counts['cache_write_input_tokens'] = write
        for offset, (kind, payload) in enumerate([
            ('event_msg', dict(type='task_started', turn_id=f'turn-{at}')),
            ('response_item', dict(type='message', role='assistant', content=[dict(type='output_text', text='done')])),
            ('event_msg', dict(type='token_count', info=dict(last_token_usage=counts))),
            ('event_msg', dict(type='task_complete', last_agent_message='done')),
        ]):
            rows.append(dict(type=kind, payload=payload, timestamp=stamp(at + offset)))
    path = tmp_path / 'record.jsonl'
    write_rows(path, rows)
    assert [t.idle_rewrite for t in codex.turns(path)] == [0, write or 0]


@pytest.mark.parametrize('summary', [False, True])
def test_opencode_resets_at_compaction(summary):
    users, answers = [], {}
    for n, at in enumerate([1000, 5000000]):
        users.append((n, str(n), dict(time=dict(created=at)), [dict(type='text', text='prompt')]))
        step = dict(time=dict(created=at + 1, completed=at + 2), modelID='model', finish='stop',
                    summary=summary and n == 0,
                    tokens=dict(input=1, output=2, total=53, cache=dict(read=10, write=40)))
        answers[str(n)] = [(step, [])]
    assert [t.idle_rewrite for t in opencode_record._Session(users, answers).turns] == [0, 0 if summary else 40]
    assert [t.idle_rewrite for t in opencode_record._Session(users, answers, ordered=False).turns] == [0, 0]
