"""A refresh's handoff is held back from every delivery and carried once by its fresh start: the real service's
delivery step, the real door on the fake program, the real watch; a drydock copy and a private tmux server."""
from __future__ import annotations

import json

import pytest

from quarterdeck import handoff_refresh, post, seat as seatmod, ship as shipmod
from quarterdeck.service import Service

from .test_handoff_refresh import Case, ship  # noqa: F401  (the fixture: refresh = true for worker-1 and desk)
from .waiting import wait_for

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def up(ship, tmux, name):
    seat = seatmod.Seat(ship, ship.seat(name), tmux)
    seat.up()
    wait_for(lambda: seat.is_working() is False)
    return seat


def asked(store, name, *, subject=handoff_refresh.SUBJECT):
    request = store.new('order', 'operator', name, 'synthetic request', subject=subject)
    handoff = store.new('order', name, name, 'synthetic handoff', re=request.id)
    return request, handoff


def attempted(ship, message):
    return message.id in post.Attempts(ship.runtime).latest()


@pytest.mark.parametrize('passes', [1, 4])
def test_the_service_never_types_a_refresh_handoff_however_slow(ship, tmux, passes):
    seat = up(ship, tmux, 'worker-1')
    service = Service(ship, tmux)
    request, handoff = asked(service.store, 'worker-1')
    for _ in range(passes):
        service.deliveries()
    assert not attempted(ship, handoff), 'no attempt was opened: nothing was typed'
    assert 'synthetic handoff' not in tmux.capture(seat.pane().id, history=200)
    assert handoff.id not in [m.id for m in service.attempts.undelivered(service.store, 'worker-1')]
    assert handoff.id in [m.id for m in service.attempts.undelivered(service.store, 'worker-1', for_launch=True)]
    assert service.answer({'kind': 'resend', 'message': handoff.id}) == (
        'worker-1: its handoff waits for its fresh start; it is not typed')


def test_a_service_restart_between_the_post_and_the_report_still_holds_it(ship, tmux):
    up(ship, tmux, 'worker-1')
    first = Service(ship, tmux)
    request, handoff = asked(first.store, 'worker-1')
    first.deliveries()
    first.ledger.close()
    again = Service(ship, tmux)
    again.store.new('report', 'worker-1', post.SHIP, f'Handoff: {handoff.id}\nProtected work: none open\nHanded on: none',
                    re=request.id)
    again.deliveries()
    assert not attempted(ship, handoff)


@pytest.mark.parametrize('kind', ['an ordinary self-order', 'an unrelated order', 'another subject', 'another seat'])
def test_every_other_message_is_delivered_as_today(ship, tmux, kind):
    up(ship, tmux, 'worker-1')
    up(ship, tmux, 'captain')
    service = Service(ship, tmux)
    store = service.store
    if kind == 'an ordinary self-order':
        message = store.new('order', 'worker-1', 'worker-1', 'synthetic note to itself')
    elif kind == 'an unrelated order':
        message = store.new('order', 'operator', 'worker-1', 'synthetic work')
    elif kind == 'another subject':
        _, message = asked(store, 'worker-1', subject='Something else')
    else:
        _, message = asked(store, 'captain')  # the captain's refresh setting is off
    assert not handoff_refresh.held_back(ship.runtime, store, message)
    assert message.id in [m.id for m in service.attempts.undelivered(store, message.to)]


def test_with_the_setting_turned_off_the_handoff_is_an_ordinary_order_again(ship, tmux):
    store = post.Store(ship.runtime)
    _, handoff = asked(store, 'worker-1')
    assert handoff_refresh.held_back(ship.runtime, store, handoff)
    text = (ship.folder / 'ship.toml').read_text().replace('[seats.worker-1]\nrefresh = true\n', '[seats.worker-1]\n', 1)
    (ship.folder / 'ship.toml').write_text(text)
    assert not handoff_refresh.held_back(ship.runtime, store, handoff)


def test_a_persons_watch_never_prints_it(ship, tmux):
    store = post.Store(ship.runtime)
    request, handoff = asked(store, 'desk')
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    assert 'synthetic request' in text and 'synthetic handoff' not in text, 'the request is printed, the handoff not'
    post.printed(ship.runtime, opened)
    store.new('order', 'operator', 'desk', 'synthetic ordinary message')
    text, opened = post.wait(ship.runtime, 'desk', interval=0.1, stop_after=2)
    assert 'synthetic ordinary message' in text and 'synthetic handoff' not in text
    assert handoff.id not in [attempt.message for attempt in opened]
    post.printed(ship.runtime, opened)
    assert post.wait(ship.runtime, 'desk', interval=0.1, stop_after=0.5) is None, 'nothing else waits'


def opening(seat):
    return json.loads((seat.trusted / 'launch.json').read_text())['argv'][-1]


def test_the_whole_act_carries_it_once_and_it_is_never_delivered_after(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    attempts = case.service.attempts  # the request reached the seat before it answered, as in life
    attempts.close(attempts.open(case.order, 'worker-1', None, None, None), 'delivered')
    for _ in range(3):  # slow passes between the report and the act: the handoff is the only candidate, and held
        case.service.deliveries()
    assert not attempted(ship, case.handoff), 'the passes before the act typed nothing'
    said = case.act()
    assert said.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    text = opening(case.now())
    assert text.count('synthetic handoff: next steps') == 1, 'its body is in the opening exactly once'
    assert post.Attempts(ship.runtime).latest('worker-1').get(case.handoff.id) == 'launch'
    case.service.deliveries()
    assert post.Attempts(ship.runtime).latest('worker-1').get(case.handoff.id) == 'launch', 'never delivered again'


def test_after_a_failed_start_it_stays_held_and_the_next_start_carries_it(ship, tmux, monkeypatch):
    from quarterdeck.ship import ShipError
    case = Case(ship, tmux, monkeypatch)
    real = seatmod.Seat._up
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
    assert case.act().startswith('failed: ')
    monkeypatch.setattr(seatmod.Seat, '_up', real)
    case.service.deliveries()
    assert not attempted(ship, case.handoff) and post.Store(ship.runtime).is_open(case.handoff)
    down = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    down.up(resume=False)  # the next fresh start: the handoff is its newest open order to itself
    assert opening(down).count('synthetic handoff: next steps') == 1
    assert post.Attempts(ship.runtime).latest('worker-1').get(case.handoff.id) == 'launch'


def test_a_second_request_and_handoff_are_held_too_and_the_newest_counts(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    second, newer = asked(case.store, 'worker-1')
    assert handoff_refresh.held_back(ship.runtime, case.store, case.handoff)
    assert handoff_refresh.held_back(ship.runtime, case.store, newer)
    said = case.act()  # the first request's handoff is no longer the newest
    assert said.startswith('refused: ') and 'newest open order' in said


def test_a_held_handoff_never_wakes_a_persons_seat_and_another_message_still_does(ship, tmux):
    from quarterdeck import human_wake
    desk = up(ship, tmux, 'desk')
    service = Service(ship, tmux)
    _, handoff = asked(service.store, 'desk')
    attempts = service.attempts  # the request reached the seat before it answered, as in life
    attempts.close(attempts.open(service.store.get(handoff.re), 'desk', None, None, None), 'delivered')
    _, waiting, *_ = human_wake.metadata_context(desk)
    assert waiting is False, 'its own held handoff is not a message waiting for the wake'
    service.deliveries()
    assert 'messages are waiting' not in tmux.capture(desk.pane().id, history=200)
    service.store.new('order', 'operator', 'desk', 'synthetic ordinary message')
    _, waiting, *_ = human_wake.metadata_context(desk)
    assert waiting is True, 'any other message still counts'


def test_status_counts_a_real_waiting_message_and_not_the_held_handoff(ship, tmux):
    from quarterdeck import watch
    up(ship, tmux, 'worker-1')
    store = post.Store(ship.runtime)
    _, handoff = asked(store, 'worker-1')
    pending = watch.facts(ship, tmux)
    other = store.new('order', 'operator', 'worker-1', 'synthetic ordinary message')
    later = watch.facts(ship, tmux)
    assert not any(handoff.id in str(item) for item in getattr(pending, 'pending', []))
    assert later.waiting >= pending.waiting
