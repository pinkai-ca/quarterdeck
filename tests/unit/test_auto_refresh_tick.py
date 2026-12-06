"""The compactions duty routes a person's seat set for refresh to the ship's own asking (auto_refresh), never to the
crew's threshold request; files the one act after its admission; and says on the status line why it does not ask.
Synthetic records (tests.compaction_shapes); the quiet reading is stood in. Names are synthetic."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import auto_refresh, compaction, handoff_refresh, post, request_queue
from quarterdeck.seat import Seat
from tests.compaction_shapes import AT

from .test_compaction_status import ship_view  # noqa: F401 (fixture)


@pytest.fixture
def person(ship_view, monkeypatch):
    ship, tmux, add = ship_view
    seat, native = add('office')
    ship.sessions['crew'] = replace(seat.session, human=True)
    spec = replace(ship.seats['office'], refresh=True)
    ship.seats['office'] = spec
    seat = Seat(ship, spec, tmux)
    quiet = SimpleNamespace(span=timedelta(minutes=21), unknown=None)
    monkeypatch.setattr(auto_refresh, 'quiet', lambda seat, now: (quiet.span, quiet.unknown, AT - timedelta(hours=1)))
    return SimpleNamespace(ship=ship, seat=seat, native=native, quiet=quiet, store=post.Store(ship.runtime))


def ship_requests(world):
    return [m for m in world.store.all() if m.sender == post.SHIP and m.to == 'office' and m.kind == 'order']


def test_below_the_mark_nothing_is_asked(person):
    person.native.compact()
    compaction.tick(person.seat)
    assert ship_requests(person) == []


def test_at_the_mark_the_ship_asks_with_its_fixed_request_and_never_the_threshold_request(person):
    person.native.compact()
    person.native.compact()
    compaction.tick(person.seat)
    [asked] = ship_requests(person)
    assert (asked.subject, asked.body) == (handoff_refresh.SUBJECT, handoff_refresh.request_text(True))
    data = compaction.load(person.ship.runtime, 'office')
    assert data['request'] is None, 'not the crew threshold protocol'
    assert [item['id'] for item in data['auto']['requests']] == [asked.id]
    compaction.tick(person.seat)
    assert len(ship_requests(person)) == 1, 'once'


def test_with_quiet_unknown_nothing_is_asked_and_the_status_says_why(person):
    person.quiet.span, person.quiet.unknown = None, 'no person input recorded'
    person.native.compact()
    person.native.compact()
    compaction.tick(person.seat)
    assert ship_requests(person) == []
    assert 'quiet time unknown: no person input recorded; not asked for a handoff' in compaction.status(person.seat)


def test_its_answer_files_the_one_act_at_a_natural_break(person, monkeypatch):
    person.native.compact()
    person.native.compact()
    compaction.tick(person.seat)
    [asked] = ship_requests(person)
    person.store.new('report', 'office', post.SHIP, 'Handoff: ord-synthetic-handoff', re=asked.id)
    monkeypatch.setattr(type(person.seat.harness), 'state', lambda harness, record: SimpleNamespace(turn_open=False),
                        raising=False)
    compaction.tick(person.seat)
    filed = [request_queue.load(path) for path in (person.ship.runtime / 'requests').glob('*.json')]
    assert filed == [dict(kind='refresh', seat='office', order=asked.id, why='compactions', asker=post.SHIP, count=2)]
    [path] = (person.ship.runtime / 'requests').glob('*.json')
    data = compaction.load(person.ship.runtime, 'office')
    assert path.stem == data['auto']['requests'][0]['act'], 'filed under the name its receipt saved first'
    compaction.tick(person.seat)
    assert len(list((person.ship.runtime / 'requests').glob('*.json'))) == 1, 'filed once'


def test_an_unknown_count_says_it_is_not_asked_on_a_count(person, monkeypatch):
    data = compaction.load(person.ship.runtime, 'office')
    data.update(count=None, reason='synthetic reason')
    compaction.save(person.ship.runtime, 'office', data)
    assert compaction.status(person.seat).endswith('; it is not asked for a handoff on a count')


def test_the_cap_is_told_once_after_the_admission_and_stays_on_the_status_line(person, monkeypatch):
    told = []
    monkeypatch.setattr(auto_refresh, 'tell', lambda seat, text: told.append(text))
    person.native.compact()
    person.native.compact()
    data = compaction.load(person.ship.runtime, 'office') or compaction.new()
    compaction.tick(person.seat)
    data = compaction.load(person.ship.runtime, 'office')
    for request in data['auto']['requests']:
        request['outcome'] = 'not-ready'
    data['auto']['requests'].append(dict(data['auto']['requests'][0], id='ord-synthetic-second'))
    compaction.save(person.ship.runtime, 'office', data)
    compaction.tick(person.seat)
    compaction.tick(person.seat)
    assert told == [f'office stayed on its current conversation: {auto_refresh.CAP}. Nothing is tried again by itself.']
    assert compaction.status(person.seat, alerts_only=True) == f'compactions 2/2: {auto_refresh.CAP}'


def test_a_refused_refresh_reasks_at_the_first_quiet_break_with_no_queued_or_lifecycle_work(person):
    person.native.compact()
    person.native.compact()
    compaction.tick(person.seat)
    [asked] = ship_requests(person)
    runtime = person.ship.runtime
    attempts = post.Attempts(runtime)
    attempts.close(attempts.open(asked, 'office', None, None, None), 'delivered')
    person.store.new('report', 'office', post.SHIP, 'Handoff: ord-synthetic-handoff', re=asked.id)
    compaction.tick(person.seat)
    [path] = (runtime / 'requests').glob('*.json')
    request_queue.answer(path, 'refused: office: a synthetic check refused it; nothing was ended')
    request_queue.retire(path)
    person.native.add('queue-operation', operation='enqueue', content='Synthetic queued work')

    compaction.tick(person.seat)
    assert len(ship_requests(person)) == 1
    assert 'waiting for a natural break' in compaction.status(person.seat, alerts_only=True)
    assert 'queue' in compaction.status(person.seat, alerts_only=True)

    person.native.begin('Synthetic queued work')
    person.native.finish()
    lifecycle = request_queue.enqueue(runtime, 'stop', {'seat': 'office'})
    compaction.tick(person.seat)
    assert len(ship_requests(person)) == 1
    assert 'a request that could change it is pending' in compaction.status(person.seat, alerts_only=True)
    request_queue.retire(lifecycle)

    compaction.tick(person.seat)
    assert len(ship_requests(person)) == 2
    data = compaction.load(runtime, 'office')
    first, second = data['auto']['requests']
    assert first['id'] == asked.id and first['outcome'] == 'refused' and first['filed'] is not None
    assert second['id'] != first['id'] and second['filed'] is None
    assert 'asked for its handoff' in compaction.status(person.seat, alerts_only=True)
    compaction.tick(person.seat)
    assert len(ship_requests(person)) == 2


def test_refusal_reask_counts_a_registered_own_watch_as_infrastructure(person, monkeypatch):
    from quarterdeck import inbox_watch
    from quarterdeck.harness.types import ActiveTool

    _, reading, _ = compaction.current(person.seat)
    state = replace(reading.state, pending_tools=('Bash',), active_tools=(ActiveTool('Bash', AT, AT),))
    reading = replace(reading, state=state)
    assert 'tools pending' in auto_refresh._reask_hold(person.seat, reading, person.store)
    monkeypatch.setattr(inbox_watch, 'current', lambda seat, at: seat is person.seat and at == AT)
    assert auto_refresh._reask_hold(person.seat, reading, person.store) is None
