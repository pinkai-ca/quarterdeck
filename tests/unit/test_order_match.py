"""The indexed order match gives attribution's answers on generated real stores, by lookup and not by a scan per turn."""

from datetime import datetime, timedelta, timezone
import random

import pytest

from quarterdeck import ledger as ledgermod, post
from quarterdeck.harness.types import Tokens, Turn
from quarterdeck.ledger import Ledger, OrderMatch, UNATTRIBUTED, attribution

AT = datetime(2032, 1, 1, tzinfo=timezone.utc)
SEATS = ('crew-a', 'crew-b', 'crew-c')
ISSUERS = ('issuer-a', 'issuer-b')


def at(second):
    return AT + timedelta(seconds=second)


def turn(index, start, end):
    return Turn(index, None if start is None else at(start), None if end is None else at(end), 'synthetic input',
                'reply', 'model', Tokens(1, 2, 3, 4), cost=2)


def generated(store, seed, count=160):
    """A seeded post: orders and questions, acks of each kind, closing, foreign, repeated and dangling reports and
    answers, many on one second so that ties and inclusive endpoints are common."""
    rng = random.Random(seed)
    ids = []
    for n in range(count):
        second = rng.randrange(0, 60)
        kind = rng.choice(('order', 'order', 'report', 'report', 'ack', 'ack', 'question', 'answer'))
        sender = rng.choice(SEATS + ISSUERS)
        to = rng.choice(SEATS + ISSUERS)
        re = None
        if kind in ('report', 'ack', 'answer') or (kind == 'order' and rng.random() < 0.2):
            re = rng.choice(ids) if ids and rng.random() < 0.85 else f'ord-missing-{n % 3}'
        name = f'{kind[:3]}-gen{seed}-{n:04d}'
        store.write(post.Message(name, kind, sender, to, at(second), 'synthetic work', re))
        ids.append(name)
    return ids


def pinned(monkeypatch, store):
    """One stable observation of the store: a young directory timestamp would otherwise make every reading a fresh
    inventory, so cache hits and index counts would hang on the clock. The oracle and the index read the same one."""
    reading = store._loaded()
    monkeypatch.setattr(store, '_loaded', lambda: reading)
    return reading


def turns(seed, count=120):
    rng = random.Random(seed + 1000)
    out = []
    for n in range(count):
        start = rng.randrange(-5, 65)
        end = start + rng.randrange(0, 15)
        index = n if rng.random() > 0.05 else -1
        out.append(turn(index, None if rng.random() < 0.05 else start, None if rng.random() < 0.05 else end))
    return out


@pytest.mark.parametrize('seed', range(8))
def test_every_generated_turn_matches_attribution(tmp_path, monkeypatch, seed):
    store = post.Store(tmp_path)
    generated(store, seed)
    pinned(monkeypatch, store)
    match = OrderMatch.of(store)
    assert match.ordered
    found = 0
    for seat in SEATS + ISSUERS:
        for one in turns(seed):
            expected = attribution(store, seat, one)
            assert match(seat, one) == expected, (seat, one.index, one.started, one.ended)
            found += expected != UNATTRIBUTED
    assert found, 'the generated post attributes some turns'


def test_each_rule_on_a_hand_made_post(tmp_path, monkeypatch):
    store = post.Store(tmp_path)
    for message in (
            post.Message('ord-one', 'order', 'issuer-a', 'crew-a', at(1), 'work', None),
            post.Message('ord-two', 'order', 'issuer-a', 'crew-a', at(2), 'work', None),
            post.Message('que-one', 'question', 'issuer-b', 'crew-a', at(3), 'work', None),
            post.Message('ack-que', 'ack', 'crew-a', 'issuer-b', at(4), 'on it', 'que-one'),
            post.Message('ans-one', 'answer', 'issuer-a', 'crew-a', at(6), 'answer', 'que-one'),
            post.Message('rep-foreign', 'report', 'crew-b', 'issuer-a', at(7), 'not mine', 'ord-two'),
            post.Message('ack-gone', 'ack', 'crew-a', 'issuer-a', at(8), 'on it', 'ord-missing'),
            post.Message('rep-one', 'report', 'crew-a', 'issuer-a', at(10), 'done', 'ord-one'),
            post.Message('rep-one-again', 'report', 'crew-a', 'issuer-a', at(10), 'done again', 'ord-one'),
            post.Message('rep-dangling', 'report', 'crew-a', 'issuer-a', at(12), 'late', 'ord-missing')):
        store.write(message)
    pinned(monkeypatch, store)
    match = OrderMatch.of(store)
    cases = [turn(0, 0, 3), turn(1, 4, 5), turn(2, 6, 9), turn(3, 9, 10), turn(4, 10, 11), turn(5, 11, 11),
             turn(6, 12, 12), turn(7, 13, 20), turn(8, None, 10), turn(9, 3, None), turn(-1, 9, 11)]
    for one in cases:
        assert match('crew-a', one) == attribution(store, 'crew-a', one), one.index
    assert match('crew-a', turn(1, 4, 5)) == 'que-one', 'a claimed question until its answer'
    assert match('crew-a', turn(3, 9, 10)) == 'ord-one', 'the inclusive end takes the later of two tied reports'
    assert match('crew-a', turn(7, 13, 20)) == 'ord-two', 'only ord-two is open; a foreign report closes nothing'
    assert match('crew-a', turn(6, 12, 12)) == 'ord-missing', 'a report on a missing target still names it'
    assert match('crew-a', turn(-1, 9, 11)) == match('crew-a', turn(9, 3, None)) == UNATTRIBUTED


def test_many_records_in_one_job_build_one_index_and_read_the_post_once_per_ingest(tmp_path, monkeypatch):
    store = post.Store(tmp_path)
    generated(store, 3)
    reading = pinned(monkeypatch, store)
    readings = []
    monkeypatch.setattr(store, '_loaded', lambda: readings.append(1) or reading)
    built = []
    original = OrderMatch.__init__

    def counted(self, *args):
        built.append(1)
        original(self, *args)

    def kept(one):
        return one.index >= 0 and one.started is not None and one.ended is not None

    records = [tmp_path / f'record-{n}.jsonl' for n in range(3)]
    expected = {record: [attribution(store, 'crew-a', one) for one in turns(3 + n)] for n, record in enumerate(records)}
    readings.clear()
    monkeypatch.setattr(OrderMatch, '__init__', counted)
    monkeypatch.setattr(post.Store, 'all', lambda self: pytest.fail('a full read of the post during matching'))
    monkeypatch.setattr(post.Store, 'closing', lambda self, m: pytest.fail('a live closing read during matching'))
    book = Ledger(tmp_path / 'ledger.sqlite')
    for n, record in enumerate(records):
        book.ingest('crew-a', 'pool-a', record, [one for one in turns(3 + n) if kept(one)], store)
    assert len(built) == 1, 'one index for the unchanged post across every record of the job'
    assert len(readings) == len(records), 'one reading of the post per ingest, none per turn'
    for n, record in enumerate(records):
        stored = dict(book.db.execute('SELECT turn, order_id FROM turns WHERE record = ?', (str(record),)).fetchall())
        assert stored == {one.index: want for one, want in zip(turns(3 + n), expected[record]) if kept(one)}
    assert sum(bool(m.kind == 'ack' and m.re) for m in reading[0]), 'the generated post holds acks to resolve'
    book.close()


def test_negative_and_unfinished_turns_never_read_the_post(tmp_path, monkeypatch):
    store = post.Store(tmp_path)
    monkeypatch.setattr(store, '_loaded', lambda: pytest.fail('the post was read'))
    match = OrderMatch.lazy(store)
    assert match('crew-a', turn(-1, 1, 2)) == match('crew-a', turn(3, 1, None)) == UNATTRIBUTED


def test_a_post_changed_before_the_seat_is_built_answers_from_the_captured_snapshot(tmp_path, monkeypatch):
    store = post.Store(tmp_path)
    store.write(post.Message('ord-one', 'order', 'issuer-a', 'crew-a', at(1), 'work', None))
    later = turn(0, 20, 30)
    with monkeypatch.context() as pin:
        pinned(pin, store)
        captured = OrderMatch.of(store)
        assert attribution(store, 'crew-a', later) == 'ord-one'
    assert not captured.seats, 'no seat is built yet'
    store.write(post.Message('rep-one', 'report', 'crew-a', 'issuer-a', at(5), 'done', 'ord-one'))
    store.write(post.Message('ord-two', 'order', 'issuer-a', 'crew-a', at(6), 'work', None))
    monkeypatch.setattr(post.Store, '_load_current', lambda self: pytest.fail('a live read during lookup'))
    assert captured('crew-a', later) == 'ord-one', 'the seat is built from the snapshot it was captured with'
    monkeypatch.undo()
    assert OrderMatch.of(store)('crew-a', later) == attribution(store, 'crew-a', later) == 'ord-two'


def test_a_changed_post_is_indexed_afresh_between_jobs(tmp_path, monkeypatch):
    store = post.Store(tmp_path)
    store.write(post.Message('ord-one', 'order', 'issuer-a', 'crew-a', at(1), 'work', None))
    later = turn(0, 20, 30)
    with monkeypatch.context() as pin:
        pinned(pin, store)
        first = OrderMatch.of(store)
        assert OrderMatch.of(store) is first, 'the same reading keeps its index'
        assert first('crew-a', later) == attribution(store, 'crew-a', later) == 'ord-one'
    store.write(post.Message('ord-two', 'order', 'issuer-a', 'crew-a', at(2), 'work', None))
    second = OrderMatch.of(store)
    assert second is not first and second.messages is not first.messages
    assert second('crew-a', later) == attribution(store, 'crew-a', later) == UNATTRIBUTED, 'two open: none'
    store.write(post.Message('rep-one', 'report', 'crew-a', 'issuer-a', at(5), 'done', 'ord-one'))
    assert OrderMatch.of(store)('crew-a', later) == attribution(store, 'crew-a', later) == 'ord-two'
    for seed in (5, 6):
        generated(store, seed, count=40)
        with monkeypatch.context() as pin:
            pinned(pin, store)
            fresh = OrderMatch.of(store)
            for one in turns(seed, count=40):
                assert fresh('crew-b', one) == attribution(store, 'crew-b', one)


def test_the_index_does_not_keep_its_store_alive(tmp_path):
    import gc
    import weakref as weak

    store = post.Store(tmp_path)
    store.write(post.Message('ord-one', 'order', 'issuer-a', 'crew-a', at(1), 'work', None))
    OrderMatch.of(store)
    gone = weak.ref(store)
    del store
    gc.collect()
    assert gone() is None


def test_a_reading_out_of_time_order_asks_attribution_itself(tmp_path, monkeypatch):
    store = post.Store(tmp_path)
    generated(store, 9, count=40)
    match = OrderMatch(store, (list(reversed(store._loaded()[0])), {}))
    assert not match.ordered
    asked = []
    monkeypatch.setattr(ledgermod, 'attribution', lambda *args: asked.append(args) or 'oracle')
    assert match('crew-a', turn(0, 1, 2)) == 'oracle' and asked
