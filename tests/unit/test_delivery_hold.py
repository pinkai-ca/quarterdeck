"""Ordinary deliveries held between a seat's qualifying handoff and its fresh start (delivery_hold).

Generated records only (tests.compaction_shapes), through the compaction protocol's world: a real Service and seat
with a launch on file. The seat's handoff answers its compaction threshold request; its drop-time proof is written by
delivery_hold.prove, with the pane-ancestry proof stood in for (the test process descends from no pane: that walk is
request_queue's own, tested there). Every turn identity is read from the generated record itself."""

from dataclasses import fields, replace
from datetime import datetime, timedelta
import inspect
import json
import re

import pytest

from quarterdeck import compaction, delivery_hold, end_proof, headlines, output, post, request_queue, watch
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


def ordinary(w, body='Synthetic later work', sender='synthetic-sender'):
    return w.svc.store.new('order', sender, w.seat.name, body)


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
        f'{w.seat.name}: asked, deliveries held for fresh start']


def service_fresh(w, monkeypatch, hand):
    """The explicit counted start as qd fresh files it, dispatched once by this world's real service: the request."""
    from quarterdeck import handoff_refresh
    context = dict(caller=None, origin=request_queue.launch_binding(w.seat), expected_handoff=hand.id,
                   counted_request=w.request.id, counted_record=handoff_refresh.joined_record(w.seat))
    state, name = request_queue.file_counted(w.svc.runtime, dict(seat=w.seat.name, resume=False), context)
    assert state == 'filed'
    monkeypatch.setattr(w.svc, 'seat', lambda _name: w.seat)
    w.svc.requests()
    return w.svc.runtime / 'requests' / f'{name}.json'


def test_refused_explicit_fresh_leaves_its_reservation_available_to_fresh_ready(held, monkeypatch):
    w = held
    hand = handoff(w)
    runtime, name = w.svc.runtime, w.seat.name
    journal, hold = compaction.path(runtime, name), delivery_hold.path(runtime, name)
    before = journal.read_bytes(), hold.read_bytes()
    assert compaction.load(runtime, name)['reserved'] == hand.id
    # Its turn is still open: the service holds the counted start on it, answers nothing and ends nothing.
    path = service_fresh(w, monkeypatch, hand)
    waiting_on = request_queue.metadata(path)['waiting']
    assert (waiting_on['dimension'], waiting_on['reason']) == ('turn-open', 'its counted handoff turn has not ended')
    assert path.exists() and not path.with_suffix('.done').exists() and 'fresh' not in w.calls
    assert (journal.read_bytes(), hold.read_bytes()) == before
    after = compaction.load(runtime, name)
    assert after['reserved'] == hand.id and hand.id not in after['used']
    assert compaction.prepare_ready(w.seat, w.request.id, hand.id)['binding']['handoff'] == hand.id


def test_a_direct_fresh_start_holds_on_a_standing_counted_handoff_and_keeps_its_reservation(held):
    """No request of the service behind it: a direct start never runs the counted handoff, and changes nothing."""
    w = held
    hand = handoff(w)
    runtime, name = w.svc.runtime, w.seat.name
    journal, hold = compaction.path(runtime, name), delivery_hold.path(runtime, name)
    before = journal.read_bytes(), hold.read_bytes()
    with pytest.raises(end_proof.Held, match=f'its counted handoff {hand.id} goes through the service; nothing was ended'):
        w.seat.fresh()
    assert (journal.read_bytes(), hold.read_bytes()) == before and 'fresh' not in w.calls
    after = compaction.load(runtime, name)
    assert after['reserved'] == hand.id and hand.id not in after['used']
    assert compaction.prepare_ready(w.seat, w.request.id, hand.id)['binding']['handoff'] == hand.id


def test_a_previously_released_reservation_is_never_recreated(held):
    w = held
    hand = handoff(w)
    compaction.disarm(w.seat, 'synthetic explicit cancellation')
    runtime, name = w.svc.runtime, w.seat.name
    journal, hold = compaction.path(runtime, name), delivery_hold.path(runtime, name)
    before = journal.read_bytes(), hold.read_bytes()
    with pytest.raises(end_proof.Held, match='already been used or released'):
        w.seat.fresh(counted=hand.id)
    assert (journal.read_bytes(), hold.read_bytes()) == before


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
    monkeypatch.setattr(delivery_hold, 'open_turn', lambda seat, *answered: None)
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


@pytest.mark.parametrize('window', ['absent', 'active', 'expired'])
def test_every_threshold_reply_waits_for_the_successor(held, monkeypatch, window):
    from types import SimpleNamespace
    from quarterdeck import service

    w = held
    name, store = w.seat.name, w.svc.store
    start = post.now()
    replies = []
    for index in range(3):
        moment = start + timedelta(seconds=index)
        monkeypatch.setattr(post, 'now', lambda: moment)
        replies.append(handoff(w, proof=window != 'absent', body=f'Synthetic handoff {index}'))
    if window == 'absent':
        assert state(w) is None
    else:
        assert state(w)['used'] == [replies[0].id]
        if window == 'expired':
            moment = datetime.fromisoformat(state(w)['until'])
    work = store.new('order', name, name, 'Synthetic ordinary self-order')
    note = store.new('order', name, name, 'Synthetic reply to ordinary work', re=work)
    other = store.new('order', 'desk', name, 'Synthetic other sender', re=w.request)
    pending = set(waiting(w))
    assert {work.id, note.id, other.id} & pending == (set() if window == 'active' else {work.id, note.id, other.id})
    assert all(item.id not in pending and store.is_open(item) for item in replies)
    assert {item.id for item in replies} <= set(carried(w))
    monkeypatch.setattr(service, 'Door', lambda seat: SimpleNamespace(
        reading=lambda: SimpleNamespace(open=True, clears=None)))
    for item in replies:
        assert 'waits for its fresh start' in w.svc._deliver_current(w.seat, item)
        assert 'waits for its fresh start' in w.svc.answer(dict(kind='resend', message=item.id))
        assert not w.svc.attempts.for_message(item.id)


@pytest.mark.parametrize('taken', [False, True])
def test_expiry_preserves_the_latest_publication_and_takeover(held, monkeypatch, taken):
    w = held
    runtime, name = w.svc.runtime, w.seat.name
    first = handoff(w)
    moment = first.at + timedelta(seconds=1)
    monkeypatch.setattr(post, 'now', lambda: moment)
    latest = handoff(w, body='Synthetic replacement')
    w.svc.store.new('report', name, post.SHIP, 'Synthetic reply', re=w.request)
    if taken:
        assert delivery_hold.take_over(runtime, w.svc.store, name, now=moment)
    before = state(w)
    assert before['publication']['handoff'] == latest.id
    moment = datetime.fromisoformat(before['until'])
    if taken:
        delivery_hold.settle_expiry(w.svc, name)
        assert state(w) == before
        moment += delivery_hold.HOLD
    assert not waiting(w)
    assert delivery_hold.line(runtime, w.svc.store, name, now=moment) is None
    assert state(w) == before
    for _ in range(2):
        delivery_hold.settle_expiry(w.svc, name)
    expected = dict(before, state='expired')
    if taken:
        expected['started'] = True
    assert state(w) == expected
    assert expiry_events(w) == [dict(seat=name, state='expired', request=w.request.id, handoff=first.id,
                                    until=before['until'], taken=taken)]


def expiry_events(w):
    events = [json.loads(line) for line in w.svc.log_path.read_text().splitlines()]
    return [{k: v for k, v in event.items() if k not in ('at', 'event')}
            for event in events if event['event'] == 'delivery-hold']


def test_expiry_rechecks_a_concurrent_takeover_inside_admission(held, monkeypatch):
    from contextlib import contextmanager

    w = held
    runtime, name = w.svc.runtime, w.seat.name
    handoff(w)
    deadline = datetime.fromisoformat(state(w)['until'])
    monkeypatch.setattr(post, 'now', lambda: deadline)
    admission = post.admission

    @contextmanager
    def after_takeover(runtime, name):
        with admission(runtime, name):
            assert delivery_hold.take_over(runtime, w.svc.store, name, now=deadline - timedelta(microseconds=1))
        with admission(runtime, name):
            yield

    monkeypatch.setattr(post, 'admission', after_takeover)
    delivery_hold.settle_expiry(w.svc, name)
    assert state(w)['state'] == 'taken'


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
    """Done once the start has succeeded: its successor's launch is recorded (tests/unit/test_fresh_hold_success.py
    has every route and every refusal)."""
    w = held
    hand = handoff(w)
    later = ordinary(w)
    with delivery_hold.taken_into(w.svc.runtime, w.seat.name) as taken:
        assert taken['state'] == 'taken' and state(w)['state'] == 'taken'
        assert later.id not in waiting(w), 'still held while the start runs'
        launch = w.seat.trusted / 'launch.json'
        data = json.loads(launch.read_text())
        launch.write_text(json.dumps(dict(data, pid=data['pid'] + 1, at='2031-01-01T00:00:00+00:00')))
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
    assert delivery_hold.arm(w.svc.runtime, w.svc.store, hand, w.request, owner='compaction', operator='operator',
                             now=post.now()) is None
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


# -- the review's corrections (each a generated regression) ---------------------------------------------------------

def prior(w, **fields):
    """A hold of the seat for another request, with its own published handoff, written as arm writes it, with
    FIELDS changed."""
    asked = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic earlier request')
    earlier = w.svc.store.new('order', w.seat.name, w.seat.name, 'Synthetic earlier handoff', re=asked.id)
    data = dict(version=delivery_hold.VERSION, seat=w.seat.name, request=asked.id, owner='compaction',
                operator='operator', handoff=earlier.id, digest=delivery_hold.digest(earlier),
                launch=delivery_hold.launch(w.svc.runtime, w.seat.name), boot=delivery_hold.boot() or '',
                at=post.now().isoformat(), until=(post.now() + delivery_hold.HOLD).isoformat(), state='taken',
                used=[earlier.id], requests=[asked.id])
    data.update(fields)
    delivery_hold.save(w.svc.runtime, w.seat.name, data)
    return data


@pytest.mark.parametrize('previous', ['holding', 'taken'])
def test_an_expired_window_is_logged_before_a_new_handoff_arms(held, previous):
    w = held
    long_ago = post.now() - 3 * delivery_hold.HOLD
    earlier = prior(w, state=previous, at=long_ago.isoformat(), until=(long_ago + delivery_hold.HOLD).isoformat())
    hand = handoff(w)
    assert state(w)['handoff'] == hand.id and state(w)['state'] == 'holding'
    assert earlier['handoff'] in state(w)['used'], 'what the seat used before is kept'
    delivery_hold.settle_expiry(w.svc, w.seat.name)
    assert expiry_events(w) == [dict(seat=w.seat.name, state='expired', request=earlier['request'],
                                    handoff=earlier['handoff'], until=earlier['until'], taken=previous == 'taken')]


def test_a_still_current_takeover_is_never_replaced(held):
    w = held
    earlier = prior(w)  # taken, its deadline not passed: a start is under way
    hand = handoff(w)
    assert state(w)['handoff'] == earlier['handoff'] and hand.id not in state(w)['used']


def test_a_hold_in_force_is_never_replaced_nor_extended(held, monkeypatch):
    w = held
    first = handoff(w)
    until = state(w)['until']
    monkeypatch.setattr(post, 'now', lambda: datetime_after(first, minutes=5))  # half way through the hold
    second = handoff(w, body='Synthetic later handoff')
    assert state(w)['handoff'] == first.id and state(w)['until'] == until, 'one hold per request, never extended'
    assert second.id not in state(w)['used']


def datetime_after(message, *, minutes):
    return message.at + timedelta(minutes=minutes)


def test_one_hold_per_request_even_after_it_ends(held):
    w = held
    handoff(w)
    delivery_hold.cancel(w.svc.runtime, w.seat.name)
    again = handoff(w, body='Synthetic second handoff to the same request')
    assert state(w)['state'] == 'cancelled' and again.id not in state(w)['used']


def test_a_failed_publication_arms_nothing_and_leaves_a_live_hold(held, monkeypatch):
    w = held
    live = prior(w, state='holding')
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic handoff', re=w.request.id)
    assert delivery_hold.prove(w.svc.ship, message) is not None

    def refuse(*args, **kwargs):
        raise OSError('synthetic publication failure')
    monkeypatch.setattr(post.Store, '_write_text', refuse)
    with pytest.raises(OSError):
        w.svc.store.write(message)
    assert state(w) == live, 'the hold on file is untouched'
    assert (delivery_hold.proofs(w.svc.runtime) / f'{message.id}.json').exists(), 'kept for the drop filed later'


def test_a_later_post_publication_attempt_arms_once_on_the_published_handoff(held):
    w = held
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic handoff', re=w.request.id)
    delivery_hold.prove(w.svc.ship, message)
    w.svc.store.write(message)
    armed = state(w)
    assert armed['handoff'] == message.id
    assert delivery_hold.prove(w.svc.ship, message) is not None  # a proof written again for the same drop
    with post.admission(w.svc.runtime, w.seat.name):
        delivery_hold.admitting(w.svc.runtime, w.svc.store, message)
    assert state(w) == armed, 'the same handoff never arms twice'


def test_a_proof_write_failure_never_refuses_the_post(held, monkeypatch):
    w = held
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic handoff', re=w.request.id)

    def broken(*args, **kwargs):
        raise OSError('synthetic disk failure')
    monkeypatch.setattr(delivery_hold.durable, 'replace_file', broken)
    assert delivery_hold.prove(w.svc.ship, message) is None
    assert not (delivery_hold.proofs(w.svc.runtime) / f'{message.id}.json').exists()
    monkeypatch.undo()
    w.svc.store.write(message)
    assert state(w) is None and message.id in [m.id for m in w.svc.store.for_seat(w.seat.name)]


def test_a_non_qualifying_self_reply_consumes_its_proof(held):
    w = held
    work = ordinary(w, 'Synthetic work to reply to')
    message = w.svc.store.prepare('order', w.seat.name, w.seat.name, 'Synthetic note on it', re=work.id)
    assert delivery_hold.prove(w.svc.ship, message) is not None
    w.svc.store.write(message)
    assert not (delivery_hold.proofs(w.svc.runtime) / f'{message.id}.json').exists(), 'no proof is left behind'
    assert state(w) is None


def test_the_hold_line_comes_with_the_waiting_list_in_one_reading(held):
    w = held
    handoff(w)
    ordinary(w)
    step = watch._run_step('pending', w.seat, {}, w.svc.store, w.svc.attempts, w.svc.attempts.latest())
    ops = {(field, value if isinstance(value, str) else None) for field, value, _ in step.ops}
    assert ('delivery_holds', delivery_hold.LINE.format(seat=w.seat.name)) in ops


@pytest.mark.parametrize('phase', ['refused', 'failed', 'unreadable'])
def test_a_refresh_request_that_became_unusable_ends_the_hold(world, monkeypatch, phase):
    from quarterdeck import handoff_refresh
    w = world
    monkeypatch.setattr(delivery_hold, '_seat', lambda ship, name: w.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: w.seat)
    monkeypatch.setattr(request_queue, 'own_proof',
                        lambda name, origin: dict(pane=origin['pid'], pane_start=origin['start']))
    w.request = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic request',
                                subject=handoff_refresh.SUBJECT)
    w.source[0].call()
    handoff(w)
    later = ordinary(w)
    assert state(w)['owner'] == 'refresh' and later.id not in waiting(w)
    use = handoff_refresh.folder(w.svc.runtime) / f'{w.request.id}.json'
    use.parent.mkdir(parents=True, exist_ok=True)
    use.write_text('{' if phase == 'unreadable' else json.dumps(dict(phase=phase)))
    assert later.id in waiting(w), 'delivery resumes at once'
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) == []


def test_a_compaction_request_that_became_unusable_ends_the_hold(held):
    w = held
    handoff(w)
    later = ordinary(w)
    data = compaction.load(w.svc.runtime, w.seat.name)
    data['disabled'] = True
    compaction.save(w.svc.runtime, w.seat.name, data)
    assert later.id in waiting(w)


@pytest.mark.parametrize('fault', ['naive-time', 'no-owner', 'until-before-at', 'launch-keys'])
def test_a_malformed_hold_holds_nothing_is_shown_and_cancel_ends_it(held, fault):
    w = held
    handoff(w)
    later = ordinary(w)
    data = state(w)
    if fault == 'naive-time':
        data['until'] = data['until'][:19]
    elif fault == 'no-owner':
        del data['owner']
    elif fault == 'until-before-at':
        data['until'] = (post.now() - timedelta(days=1)).isoformat()
    else:
        data['launch'] = dict(data['launch'], extra=1)
    delivery_hold.path(w.svc.runtime, w.seat.name).write_text(json.dumps(data))
    assert later.id in waiting(w), 'it holds nothing and raises nothing'
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) == [
        delivery_hold.UNREADABLE.format(seat=w.seat.name)]
    assert delivery_hold.cancel(w.svc.runtime, w.seat.name)['state'] == 'cancelled'
    assert state(w) is None and delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) == []


def test_the_one_look_of_an_open_attempt_goes_on_and_a_new_typing_is_held(held, monkeypatch):
    from types import SimpleNamespace
    from quarterdeck import service as servicemod
    w = held
    handoff(w)
    later = ordinary(w)
    monkeypatch.setattr(servicemod, 'Door', lambda seat: SimpleNamespace(
        reading=lambda: SimpleNamespace(open=True, clears=None)))
    monkeypatch.setattr(servicemod.pending_delivery, 'current_identity', lambda seat: None)
    assert w.svc._deliver_current(w.seat, later).endswith(delivery_hold.HELD_DETAIL)
    journal = w.svc.runtime / 'post' / 'pending' / w.seat.name / f'{later.id}-1.json'
    servicemod.pending_delivery._RETYPING.add(str(journal))  # its one look retypes its own open journal now
    try:
        passed = w.svc._deliver_current(w.seat, later, True)
    finally:
        servicemod.pending_delivery._RETYPING.discard(str(journal))
    assert passed.endswith('current pane/process/launch unproved; message waits unread'), 'past the hold'


def test_a_resend_under_the_hold_is_refused_before_any_attempt_changes(held):
    w = held
    before = ordinary(w, 'Synthetic work in flight')
    attempt = w.svc.attempts.open(before, w.seat.name, '%1', 123, None)
    handoff(w)
    answer = w.svc.answer({'kind': 'resend', 'message': before.id})
    assert answer == delivery_hold.RESEND_HELD.format(short=before.short, seat=w.seat.name)
    assert w.svc.attempts.latest()[before.id] is None and attempt.result is None, 'the attempt is untouched'


def test_pending_posts_through_expiry_are_each_delivered_once_again(held, monkeypatch):
    w = held
    hand = handoff(w)
    posts = [ordinary(w, f'Synthetic held work {n}') for n in range(4)]
    assert not set(p.id for p in posts) & set(waiting(w))
    deadline = datetime_after(hand, minutes=10)
    monkeypatch.setattr(post, 'now', lambda: deadline + timedelta(seconds=1))
    found = waiting(w)
    assert {p.id for p in posts} <= set(found), 'every pending post is accounted for'
    assert len(found) == len(set(found)) and hand.id not in found, 'each once, and never the handoff'


def test_the_operators_own_posts_are_his_word_and_never_held(held):
    w = held
    handoff(w)
    his = ordinary(w, 'Synthetic word of the operator', sender='operator')
    other = ordinary(w)
    assert his.id in waiting(w) and other.id not in waiting(w)
    assert his.id not in delivery_hold.for_successor(w.svc.runtime, w.svc.store, w.seat.name)



# -- the status collection: a full collection and a post refresh carry the line, and every other alert goes on ------

def collected(w):
    return watch.collect(w.svc.ship, w.svc.tmux, store=w.svc.store, attempts=w.svc.attempts)


def blind(w):
    """Another alert, the post's: a delivery gone blind, which a post refresh must show at once."""
    message = w.svc.store.new('order', 'synthetic-sender', 'synthetic-absent', 'Synthetic delivery gone blind')
    w.svc.attempts.close(w.svc.attempts.open(message, 'synthetic-absent', None, None, None), 'blind')


def projected(facts, expected):
    """The line as every projection of the facts shows it: the status line, the detailed status and the JSON."""
    assert facts.delivery_holds == expected
    shown = [line for line in expected if line in headlines.details(facts)]
    assert shown == expected, 'the detailed status names each hold'
    line = facts.line()  # one hold shows in its own words where they fit, more as a count
    assert all(item in line or 'delivery hold' in line for item in expected), 'the status line shows it'
    assert expected or ('delivery hold' not in line and 'deliveries held' not in line)
    assert output.value(facts)['delivery_holds'] == expected, 'the JSON status carries it'


def hold_in_force(w):
    handoff(w)
    return [delivery_hold.LINE.format(seat=w.seat.name)]


def hold_unreadable(w):
    handoff(w)
    delivery_hold.path(w.svc.runtime, w.seat.name).write_text('{')
    return [delivery_hold.UNREADABLE.format(seat=w.seat.name)]


def no_hold(w):
    return []


@pytest.mark.parametrize('make', [hold_in_force, hold_unreadable, no_hold])
def test_a_full_collection_and_a_post_refresh_carry_the_hold_and_every_other_alert(held, make):
    w = held
    expected = make(w)
    facts, kept = collected(w)
    assert not facts.seat_holds, 'the seat reads whole: its hold step holds nothing'
    projected(facts, expected)
    blind(w)
    refreshed = watch.refresh_post(kept, store=w.svc.store, attempts=w.svc.attempts)
    assert refreshed is not None, 'a post refresh reads on over the full collection'
    projected(refreshed, expected)
    assert refreshed.blind == facts.blind + 1 and 'blind' in refreshed.line(), 'the other alerts go on refreshing'
    again, _ = collected(w)
    assert refreshed == again, 'what a full collection would give'


@pytest.mark.parametrize('make', [hold_in_force, hold_unreadable])
def test_a_hold_that_arrives_with_post_traffic_shows_at_the_next_post_refresh(held, make):
    w = held
    facts, kept = collected(w)
    projected(facts, [])
    expected = make(w)
    refreshed = watch.refresh_post(kept, store=w.svc.store, attempts=w.svc.attempts)
    projected(refreshed, expected)
    again = collected(w)[0]  # the compaction reading is a slow step: kept from the last full collection, by design
    assert replace(refreshed, compactions=again.compactions) == again


def test_every_list_a_seat_step_appends_to_is_replayed_into_the_facts():
    """A step's append to a list the replay does not build ended every seat's reading: name each one here."""
    targets = set(re.findall(r"ops\.append\(\('(\w+)'", inspect.getsource(watch._run_step)))
    assert 'delivery_holds' in targets
    assert targets <= set(watch._SEAT_LISTS), targets - set(watch._SEAT_LISTS)
    assert set(watch._SEAT_LISTS) - {'waiting'} <= {f.name for f in fields(watch.Facts)}
