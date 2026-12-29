"""The compactions duty routes a person's seat set for refresh to the ship's own asking (auto_refresh), never to the
crew's threshold request; files the one act after its admission; and says on the status line why it does not ask.
Synthetic records (tests.compaction_shapes); the quiet reading is stood in. Names are synthetic."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import auto_refresh, compaction, handoff_refresh, post, record_owner, request_queue
from quarterdeck.seat import Seat
from quarterdeck.service import Service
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
    monkeypatch.setattr(inbox_watch, 'current', lambda seat, at, watch_calls=None: seat is person.seat and at == AT)
    assert auto_refresh._reask_hold(person.seat, reading, person.store) is None


@pytest.fixture
def pending_service(person, monkeypatch, synthetic_disk_room):
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 0)
    service = Service(person.ship, person.seat.tmux)
    try:
        person.native.compact()
        person.native.compact()
        duty(service)
        [asked] = ship_requests(person)
        service.store.get(asked.id)  # the service already knows its post before this duty
        yield service, asked
    finally:
        service.ledger.close()


def duty(service):
    with post.service_pass():
        service.compactions()


@pytest.mark.parametrize('replacement', [False, True])
def test_pending_service_validates_both_lookups_and_sees_a_changed_reply(person, pending_service, monkeypatch,
                                                                       replacement):
    service, asked = pending_service
    store = service.store
    if replacement:
        other = person.store.new('report', 'elsewhere', post.SHIP, 'Synthetic reply', re=asked.id)
        store.get(asked.id)
    load = Mock(wraps=store._load_current)
    inventory = Mock(wraps=store._refresh_messages)
    monkeypatch.setattr(store, '_load_current', load)
    monkeypatch.setattr(store, '_refresh_messages', inventory)

    for _ in range(2):
        duty(service)
        assert 'waiting for its reply' in compaction.load(service.runtime, 'office')['reason']
    assert load.call_count == 4  # get and replies, with no reading pass spanning them
    inventory.assert_not_called()

    body = 'Handoff: ord-synthetic-handoff'
    if replacement:
        # Synthetic change to the directory between passes, including a changed sender at the same name.
        temp = store.dir / 'replacement'
        temp.write_text(replace(other, sender='office', body=body).to_json())
        temp.replace(store.dir / f'{other.id}.json')
    else:
        person.store.new('report', 'office', post.SHIP, body, re=asked.id)
    person.quiet.span = timedelta(minutes=1)
    duty(service)
    inventory.assert_called_once()
    data = compaction.load(service.runtime, 'office')
    [request] = data['auto']['requests']
    assert request['outcome'] == auto_refresh._outcome(
        service.runtime, post.Store(service.runtime), person.seat, request, AT) == 'answered'
    assert request['filed'] is None and 'twenty minutes of quiet' in data['reason']
    person.quiet.span = timedelta(minutes=21)
    duty(service)
    duty(service)
    [path] = (service.runtime / 'requests').glob('*.json')
    assert request_queue.load(path)['order'] == asked.id


def test_pending_service_reads_ownership_again_before_accepting_an_answer(person, pending_service):
    service, asked = pending_service
    duty(service)
    record_owner.register(person.seat.trusted, person.native.path, 'codex')
    person.store.new('report', 'office', post.SHIP, 'Handoff: ord-synthetic-handoff', re=asked.id)
    duty(service)
    data = compaction.load(service.runtime, 'office')
    assert data['reading_unknown'] and 'identity not proved' in data['reason']
    assert data['auto']['requests'][0]['outcome'] is None
    assert not list((service.runtime / 'requests').glob('*.json'))


@pytest.fixture
def refused_refresh(person, pending_service):
    service, asked = pending_service
    report = person.store.new('report', 'office', post.SHIP, 'Handoff: ord-synthetic-handoff', re=asked.id)
    duty(service)
    [path] = (service.runtime / 'requests').glob('*.json')
    assert request_queue.load(path)['order'] == asked.id
    request_queue.answer(path, 'refused: office: a synthetic check refused it; nothing was ended')
    request_queue.retire(path)
    assert person.store.closing_report(asked) == report
    return service, asked


def test_service_reasks_immediately_when_the_seat_has_reported(person, refused_refresh):
    service, asked = refused_refresh
    attempts = post.Attempts(service.runtime)
    assert attempts.undelivered(person.store, 'office') == []
    assert not attempts.for_message(asked.id)
    duty(service)
    first, second = compaction.load(service.runtime, 'office')['auto']['requests']
    assert first['id'] == asked.id and first['outcome'] == 'refused'
    assert second['id'] != asked.id and second['filed'] is None
    assert {m.id for m in ship_requests(person)} == {asked.id, second['id']}
    assert not attempts.for_message(asked.id)


def test_service_reask_waits_for_delivery_and_rechecks_attempts(person, refused_refresh):
    service, asked = refused_refresh
    waiting = person.store.new('question', post.SHIP, 'office', 'Synthetic unanswered question')
    duty(service)
    assert 'ship messages are waiting for delivery' in compaction.load(service.runtime, 'office')['reason']
    assert ship_requests(person) == [asked]
    attempts = post.Attempts(service.runtime)
    assert person.store.is_open(waiting) and not attempts.for_message(waiting.id)
    assert attempts.undelivered(person.store, 'office') == [waiting]
    attempts.close(attempts.open(waiting, 'office', None, None, None), 'delivered')
    duty(service)
    assert len(ship_requests(person)) == 2
    assert person.store.is_open(waiting) and attempts.latest('office')[waiting.id] == 'delivered'
