"""Synthetic call clocks and counter evidence. No transcript text is used by the estimate."""

from dataclasses import replace
from datetime import timedelta
import json

import pytest

from quarterdeck import ledger
from quarterdeck.harness import claude, key_prices
from quarterdeck.harness.types import Turn
from quarterdeck.post import Store
from tests.contract.test_claude_2331_background import AT, SESSION, compact, duration, prompt, row


def split(short, long):
    return dict(ephemeral_5m_input_tokens=short, ephemeral_1h_input_tokens=long)


@pytest.mark.parametrize('gap,prior,expected', [
    (299, split(50, 0), 0), (300, split(50, 0), 0), (300.001, split(50, 0), 80),
    (3600, split(0, 50), 0), (3601, split(0, 50), 80), (3500, split(20, 30), 0),
    (3601, split(20, 30), 80), (5000, split(20, 20), None), (5000, None, None),
    (5000, {'ephemeral_5m_input_tokens': 50}, None), (5000, split(False, 50), None),
])
def test_only_previous_lifetime_and_only_shortfall(tmp_path, gap, prior, expected):
    path = tmp_path / (SESSION + '.jsonl')
    first = exchange(1, 1, 100, 50)
    first[2]['message']['usage']['cache_creation'] = prior
    write_rows(path, first + exchange(2, 2 + gap, 70, 100))
    assert claude.turns(path)[-1]._claude_idle_rewrite == expected


@pytest.mark.parametrize('gap,expected', [(3600, 0), (3600.001, 10)])
def test_default_only_for_absent_split(tmp_path, gap, expected):
    assert claude.DEFAULT_CACHE_SECONDS == 3600
    path = tmp_path / (SESSION + '.jsonl')
    first = exchange(1, 1, 100, 10)
    del first[2]['message']['usage']['cache_creation']
    write_rows(path, first + exchange(2, 2 + gap, 100, 10))
    assert claude.turns(path)[-1]._claude_idle_rewrite == expected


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
    assert [t._claude_idle_rewrite for t in claude.turns(path)] == [None]
    write_rows(path, wake, 'a')
    appended = claude.turns(path)
    other = tmp_path / 'fresh'
    other.mkdir()
    write_rows(other / path.name, first + wake)
    assert appended == claude.turns(other / path.name)
    assert [t._claude_idle_rewrite for t in appended] == [None, expected]
    assert appended[-1].tokens.cache_written == write
    assert appended[-1].tokens.read_uncached == 3


@pytest.mark.parametrize('reason', ['compact', 'fresh', 'missing', 'overlap', 'duplicate', 'broken', 'foreign',
                                    'summary', 'derived', 'missing-write', 'offset', 'bad-id', 'wire', 'boolean'])
def test_unproved_pair_keeps_all_writes(tmp_path, reason):
    path = tmp_path / (SESSION + '.jsonl')
    first, wake = exchange(1, 1, 170, 30), exchange(2, 8000, 0, 200)
    if reason == 'compact':
        first.append(compact(4))
    elif reason == 'summary':
        first.append(dict(prompt(4), isCompactSummary=True))
    elif reason == 'derived':
        first.append(row('derived-from', 4))
    elif reason == 'bad-id':
        wake[2]['message']['id'] = 'invalid id'
    elif reason == 'wire':
        wake[2]['requestId'] = first[2]['requestId']
    elif reason == 'missing-write':
        del first[2]['message']['usage']['cache_creation_input_tokens']
    elif reason == 'boolean':
        first[2]['message']['usage']['cache_read_input_tokens'] = False
    elif reason == 'offset':
        wake[1]['timestamp'] = '2032-04-05T11:00:00'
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
    assert turn._claude_idle_rewrite is None and turn.tokens.cache_written == 200


def test_two_calls_in_one_turn_only_the_wake_is_expired(tmp_path):
    path = tmp_path / (SESSION + '.jsonl')
    first, wake = exchange(1, 1, 170, 30), exchange(2, 8000, 0, 200)
    follow = exchange(3, 8010, 0, 50)
    write_rows(path, first + wake[:-1] + follow[1:])
    turn = claude.turns(path)[-1]
    assert (turn._claude_idle_rewrite, turn.tokens.cache_written) == (200, 250)


def test_breakdown_is_sparse_and_does_not_reprice_or_move_usage(tmp_path):
    path = tmp_path / (SESSION + '.jsonl')
    write_rows(path, exchange(1, 1, 170, 30) + exchange(2, 8000, 0, 220))
    turns = claude.turns(path)
    store = Store(tmp_path)
    before = [replace(t, _claude_idle_rewrite=None) for t in turns]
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
        zero = [replace(turns[-1], _claude_idle_rewrite=0)]
        assert ingest(zero) == 1 and estimates() == [(turns[-1].index, 0)]
        assert ingest(zero) == 0 and totals() == billed
        assert ingest(before) == 1 and estimates() == []
        assert ingest(turns) == 1 and totals() == billed
        book.db.execute('INSERT OR REPLACE INTO turns SELECT * FROM turns WHERE turn=?', (turns[-1].index,))
        assert estimates() == []


def test_repeated_block_extends_the_gap_clock_and_inconsistent_blocks_revoke(tmp_path):
    first = exchange(1, 1, 50, 50)
    first.insert(2, dict(first[2], timestamp=(AT + timedelta(seconds=1.5)).isoformat()))
    path = tmp_path / (SESSION + '.jsonl')
    wake = exchange(2, 3602, 0, 100)
    write_rows(path, first + wake)
    assert claude.turns(path)[-1]._claude_idle_rewrite == 0
    later = exchange(3, 8000, 0, 110)
    conflict = exchange(3, 8000.5, 0, 120)[2]
    later.insert(-1, conflict)
    write_rows(path, later, 'a')
    last = claude.turns(path)[-1]
    assert last._claude_idle_rewrite is None and last.tokens.cache_written == 120


def test_pricing_and_unproved_completion_preserve_estimates_through_ingest(tmp_path, monkeypatch):
    path = tmp_path / (SESSION + '.jsonl')
    write_rows(path, exchange(1, 1, 100, 20) + exchange(2, 5000, 20, 130) + exchange(3, 5010, 0, 15))
    adapter = claude.ClaudeHarness()
    seen = []

    def unproved(reader):
        if len(reader.turns) < 2:
            return False, False
        reader.unproved_turns = {1}
        seen.append(reader.turns[1])
        return True, False

    monkeypatch.setattr(claude._Reader, 'monitor_proof', unproved)
    _, turns = adapter.read(path)
    assert turns[1] is not seen[-1] and turns[1].successful is None
    rates = {'key_rates': {'*': key_prices.LISTED['claude-opus-5-5']}, 'basis': 'synthetic'}
    priced = [key_prices.priced(adapter.price_turn(t, rates), rates) for t in turns]
    assert [t._claude_idle_rewrite for t in priced] == [None, 100, 0]
    assert all(t.cost > 0 and t is not old for old, t in zip(turns, priced))
    ordinary = Turn(3, AT, AT, 'input', 'reply', 'model', priced[-1].tokens)
    assert not hasattr(ordinary, '_claude_idle_rewrite')
    with ledger.Ledger(tmp_path / 'ledger.sqlite') as book:
        store = Store(tmp_path)
        book.ingest('worker', 'pool', path, [*priced, ordinary], store)
        assert book.db.execute('SELECT turn,tokens FROM turn_idle_rewrites ORDER BY turn').fetchall() == [(1, 100), (2, 0)]
        assert book.db.execute('SELECT cache_written,cost FROM turns WHERE turn=1').fetchone() == (130, priced[1].cost)
        book.ingest('worker', 'pool', path, [replace(ordinary, index=1)], store)
        assert book.db.execute('SELECT turn,tokens FROM turn_idle_rewrites').fetchall() == [(2, 0)]
