"""Ordinary deliveries held between a seat's qualifying handoff and its fresh start (delivery_hold).

Generated records only (tests.compaction_shapes), through the compaction protocol's world: a real Service and seat
with a launch on file. The seat's handoff answers its compaction threshold request; its drop-time proof is written by
delivery_hold.prove, with the pane-ancestry proof stood in for (the test process descends from no pane: that walk is
request_queue's own, tested there). Every turn identity is read from the generated record itself."""

from datetime import timedelta
import json

import pytest

from quarterdeck import compaction, delivery_hold, post, request_queue, watch
from quarterdeck.ship import ShipError

from .test_compaction_protocol import threshold, world  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def held(world, monkeypatch):
    """The world with the proof's two stand-ins: the seat lookup and the pane ancestry, as a live launch gives them."""
    w = world
    monkeypatch.setattr(delivery_hold, '_seat', lambda ship, name: w.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: w.seat)

    def own(seat_name, origin):
        return dict(pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='9')
    monkeypatch.setattr(request_queue, 'own_proof', own)
    w.request = threshold(w)
    w.source[0].call()  # the seat is inside its own open recorded turn
    return w


def now(w):
    return post.now()


def handoff(w, *, proof=True, before_filing=None, body='Synthetic durable handoff'):
    """As qd post files a seat's self-handoff: prepared, proved at drop time, then filed under admission."""
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, body, re=w.request.id)
    if proof:
        assert delivery_hold.prove(w.svc.ship, message) is not None
    if before_filing:
        before_filing(message)
    w.svc.store.write(message)
    return message


def ordinary(w, body='Synthetic later work'):
    return w.svc.store.new('order', 'operator', w.seat.name, body)


def waiting(w):
    return [m.id for m in w.svc.attempts.undelivered(w.svc.store, w.seat.name)]


def carried(w):
    return [m.id for m in w.svc.attempts.undelivered(w.svc.store, w.seat.name, for_launch=True)]


def state(w):
    return delivery_hold.load(w.svc.runtime, w.seat.name)


def test_a_proved_handoff_holds_new_and_older_ordinary_posts_and_carries_them(held):
    w = held
    older = ordinary(w, 'Synthetic older work')
    hand = handoff(w)
    newer = ordinary(w)
    assert state(w)['state'] == 'holding' and state(w)['handoff'] == hand.id
    assert state(w)['request'] == w.request.id
    assert older.id not in waiting(w) and newer.id not in waiting(w) and hand.id not in waiting(w)
    assert {older.id, newer.id, hand.id} <= set(carried(w)), 'the fresh start carries every held post'
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=now(w)) == [
        f'{w.seat.name}: deliveries held for fresh start']


def test_ship_messages_and_alarms_keep_their_route(held):
    w = held
    handoff(w)
    notice = w.svc.store.new('report', post.SHIP, w.seat.name, 'Synthetic alarm')  # an alarm's own route
    assert notice.sender == post.SHIP and notice.id in waiting(w)


def test_an_attempt_already_in_flight_goes_on(held):
    w = held
    before = ordinary(w, 'Synthetic work being typed')
    attempt = w.svc.attempts.open(before, w.seat.name, '%1', 123, None)
    handoff(w)
    assert w.svc.attempts.latest()[before.id] is None, 'the open attempt is untouched'
    w.svc.attempts.close(attempt, 'delivered')
    assert before.id not in delivery_hold.for_successor(w.svc.runtime, w.svc.store, w.seat.name)


@pytest.mark.parametrize('fault', ['absent', 'other-bytes', 'other-launch', 'other-request', 'not-own'])
def test_without_its_exact_proof_a_handoff_files_as_ever_and_holds_nothing(held, monkeypatch, fault):
    w = held
    proofs = delivery_hold.proofs(w.svc.runtime)

    def spoil(message):
        target = proofs / f'{message.id}.json'
        data = json.loads(target.read_text())
        if fault == 'other-bytes':
            data['digest'] = '0' * 64
        elif fault == 'other-launch':
            data['launch'] = dict(data['launch'], at='2000-01-01T00:00:00+00:00')
        elif fault == 'other-request':
            data['request'] = 'ord-synthetic-other'
        elif fault == 'not-own':
            data['own'] = dict(data['own'], pane_start='0')
        target.write_text(json.dumps(data))
    hand = handoff(w, proof=fault != 'absent', before_filing=None if fault == 'absent' else spoil)
    later = ordinary(w)
    assert state(w) is None, 'no hold'
    assert later.id in waiting(w) and hand.id not in waiting(w)
    assert not (proofs / f'{hand.id}.json').exists(), 'a proof is taken once, whatever it shows'


def test_a_post_that_waited_into_another_turn_is_not_bound_to_it(held):
    w = held
    native = w.source[0]

    def next_turn(message):
        native.result()
        native.finish()
        native.begin('Synthetic next task')
        native.call()
    handoff(w, before_filing=next_turn)
    assert state(w) is None and ordinary(w).id in waiting(w)


def test_unreadable_turn_evidence_holds_nothing(held, monkeypatch):
    w = held
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic handoff', re=w.request.id)
    monkeypatch.setattr(delivery_hold, 'open_turn', lambda seat: None)
    assert delivery_hold.prove(w.svc.ship, message) is None, 'no proof without its open turn'
    w.svc.store.write(message)
    assert state(w) is None


def test_the_hold_ends_at_its_deadline_and_every_post_is_delivered_again(held, monkeypatch):
    w = held
    hand = handoff(w)
    later = ordinary(w)
    assert later.id not in waiting(w)
    deadline = post.now() + delivery_hold.HOLD
    monkeypatch.setattr(post, 'now', lambda: deadline + timedelta(seconds=1))
    assert later.id in waiting(w), 'ordinary delivery resumes by its own path'
    assert hand.id not in waiting(w), 'its handoff is never typed, after expiry too'
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) == []


def test_a_service_restart_on_the_same_boot_keeps_the_deadline(held):
    w = held
    handoff(w)
    later = ordinary(w)
    deadline = state(w)['until']
    from quarterdeck.service import Service
    again = Service(w.svc.ship, w.svc.tmux)
    try:
        assert later.id not in [m.id for m in again.attempts.undelivered(again.store, w.seat.name)]
        assert state(w)['until'] == deadline, 'the fixed deadline survives the restart'
    finally:
        again.ledger.close()


@pytest.mark.parametrize('change', ['boot', 'launch'])
def test_a_changed_boot_or_launch_ends_the_hold(held, monkeypatch, change):
    w = held
    handoff(w)
    later = ordinary(w)
    if change == 'boot':
        monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-other-boot')
    else:
        launch = w.seat.trusted / 'launch.json'
        data = json.loads(launch.read_text())
        launch.write_text(json.dumps(dict(data, at='2031-01-01T00:00:00+00:00')))
    assert later.id in waiting(w)


def test_cancel_resumes_ordinary_delivery(held):
    w = held
    handoff(w)
    later = ordinary(w)
    assert delivery_hold.cancel(w.svc.runtime, w.seat.name)['state'] == 'cancelled'
    assert later.id in waiting(w)
    assert delivery_hold.cancel(w.svc.runtime, w.seat.name) is None, 'nothing left to cancel'


def test_a_fresh_start_takes_the_hold_over_and_ends_it_done(held):
    w = held
    hand = handoff(w)
    later = ordinary(w)
    with delivery_hold.taken_into(w.svc.runtime, w.seat.name) as taken:
        assert taken['state'] == 'taken' and state(w)['state'] == 'taken'
        assert later.id not in waiting(w), 'still held while the start runs'
    assert state(w)['state'] == 'done'
    assert hand.id not in waiting(w)


def test_a_failed_start_ends_the_hold_failed_and_every_post_waits_again(held):
    w = held
    handoff(w)
    posts = [ordinary(w, f'Synthetic work {n}') for n in range(3)]
    with pytest.raises(ShipError):
        with delivery_hold.taken_into(w.svc.runtime, w.seat.name):
            raise ShipError('synthetic start failure')
    assert state(w)['state'] == 'failed'
    assert {p.id for p in posts} <= set(waiting(w)), 'every pending post is accounted for'


def test_a_taken_hold_outlasts_its_deadline_but_not_a_second_one(held, monkeypatch):
    w = held
    handoff(w)
    later = ordinary(w)
    delivery_hold.take_over(w.svc.runtime, w.svc.store, w.seat.name, now=post.now())
    start = post.now()
    monkeypatch.setattr(post, 'now', lambda: start + delivery_hold.HOLD + timedelta(seconds=1))
    assert later.id not in waiting(w)
    monkeypatch.setattr(post, 'now', lambda: start + 2 * delivery_hold.HOLD + timedelta(seconds=1))
    assert later.id in waiting(w), 'a start lost on the way holds no seat for good'


def test_a_handoff_never_reopens_a_hold(held, monkeypatch):
    w = held
    hand = handoff(w)
    delivery_hold.cancel(w.svc.runtime, w.seat.name)
    assert delivery_hold.arm(w.svc.runtime, w.svc.store, hand, w.request, now=post.now()) is None
    assert state(w)['state'] == 'cancelled'


def test_an_unreadable_hold_holds_nothing_and_says_so(held):
    w = held
    handoff(w)
    later = ordinary(w)
    delivery_hold.path(w.svc.runtime, w.seat.name).write_text('{')
    assert later.id in waiting(w)
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) == [
        delivery_hold.UNREADABLE.format(seat=w.seat.name)]


def test_held_posts_neither_release_readiness_nor_make_it_stale(held):
    w = held
    hand = handoff(w)
    act = compaction.prepare_ready(w.seat, w.request.id, hand.id)
    ordinary(w)
    data = compaction.load(w.svc.runtime, w.seat.name)
    assert data['attestation'] is not None, 'a post held for the successor releases nothing'
    compaction.arm(w.seat, **act)
    assert compaction.load(w.svc.runtime, w.seat.name)['ready'] == act['binding']


def test_the_status_reading_carries_the_line(held, monkeypatch):
    w = held
    handoff(w)
    lines = delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now())
    assert lines == [delivery_hold.LINE.format(seat=w.seat.name)]
    assert 'delivery_holds' in {f.name for f in watch.Facts.__dataclass_fields__.values()}
