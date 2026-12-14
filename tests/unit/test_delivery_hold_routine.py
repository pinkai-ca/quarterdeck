"""What a delivery hold holds of the ship's own notices, and of posts due within it (delivery_hold, post_notices).

The ship's routine notices, matched whole in the exact forms the ship sends them, wait with the seat's other posts,
but never past the hold's own ten minutes and never once a refusal of its request is on record. Every post due by the
moment the hold would release it passes, crew posts included, and so does one whose due time cannot be read as one
instant. Generated records and synthetic text only, through the same world as tests/unit/test_delivery_hold.py."""

from datetime import timedelta, timezone
import json

import pytest

from quarterdeck import compaction, delivery_hold, handoff_refresh as refresh, post, post_notices, request_queue
from quarterdeck.service import Service

from .test_compaction_protocol import threshold, world  # noqa: F401  (the fixtures)
from .test_delivery_hold import carried, handoff, held, ordinary, state, waiting  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

REQUEST = 'ord-20991231-2359-ship-5a17c3e'  # synthetic identities: seven hex characters, so no runtime post id's shape
HANDOFF = 'ord-20991231-2359-sample-5a17c4e'


def before(at=None):
    return refresh.before_line('sample', HANDOFF, at=at or post.now(), order_id=REQUEST)


DOWN = 'sample down · pane %12 closed · process ended'  # Seat._relaunch_down's line on the ordinary path
WAITED = ' · still ending after 10s, ended after 14s; the relaunch follows'


def told(at, *, sent=None, remote=(), words=None, named='', proof=DOWN, name='sample'):
    """started_unconfirmed as the refresh act tells the desk: its request and reason, an explicit start's handoff,
    then the first line of the start's own proof (handoff_refresh's act, after the start returns)."""
    after = refresh.started_unconfirmed(name, at, sent, remote_input=remote)
    return f"{after} (request {REQUEST}, {words or refresh.given('asked')}){named} {proof}"


def notice(w, body=None, kind='report', **fields):
    return w.svc.store.new(kind, post.SHIP, w.seat.name, before() if body is None else body, **fields)


def successor(w):
    return delivery_hold.for_successor(w.svc.runtime, w.svc.store, w.seat.name)


def holds(w, message, now=None):
    return delivery_hold.holds(w.svc.runtime, w.svc.store, w.seat.name, message, now=now or post.now())


def until(w):
    return delivery_hold._moment(state(w)['until'])


def at(monkeypatch, moment):
    monkeypatch.setattr(post, 'now', lambda: moment)


def refused(w, **fields):
    use = refresh.folder(w.svc.runtime) / f'{w.request.id}.json'
    use.parent.mkdir(parents=True, exist_ok=True)
    use.write_text(json.dumps(dict(phase='refused', **fields)))


# -- which of the ship's messages are routine --------------------------------------------------------------------

def _forms():
    now = post.now()
    late = now + timedelta(minutes=30)
    return {
        'before': before(now),
        'before, after compactions, with both remote warnings': refresh.before_line(
            'sample', HANDOFF, at=None, count=2, remote_input=['before', 'after']),
        'before, one compaction, the later warning': refresh.before_line(
            'sample', HANDOFF, at=now, count=1, remote_input=['after']),
        'received, as the desk is told': f"{refresh.started_received('sample', now, late, remote_input=['before'])}"
                                         f' (request {REQUEST})',
        'stayed, the ship stopped asking': refresh.stayed_line('sample', 'synthetic reason'),
        'stayed, stale, with its closing statement': refresh.stayed_line(
            'sample', 'its handoff is stale: synthetic', automatic=True, final=False)
            + f" Request {REQUEST} ({refresh.given('compactions', 2)}) cannot be used again.",
        'stayed, the cap': refresh.stayed_line('sample', 'its handoff is stale: synthetic', automatic=True,
                                               final=True),
        'stayed, explicit': refresh.stayed_line('sample', 'synthetic reason') + f' Handoff {HANDOFF} was not used.',
        'changed orders': 'brief changed · read runtime/brief/desk.md',  # addressed to desk below
        'started, queued request': told(now),
        'started, direct, with its handoff': told(now, named=f' Handoff {HANDOFF}.'),
        'started, late, remote, after compactions': told(now, sent=late, remote=['before', 'after'],
                                                         words=refresh.given('compactions', 3)),
        'started, at an unreadable time, its program waited': told(None, proof=DOWN + WAITED),
    }


def _passing():
    now = post.now()
    return {
        'an alarm': 'Synthetic alarm: the ledger cannot be written.',
        'a failed start': refresh.failed_line('sample', 'synthetic failure.', now, now),
        'an unknown outcome': refresh.unknown_line('sample', now, now),
        'started, told with its proof line': f"{refresh.started_unconfirmed('sample', now)} (request {REQUEST}, "
                                             f"{refresh.given('asked')}) sample down · synthetic proof",
        'received, bare': refresh.started_received('sample', now),
        'stayed, with an unrecorded refusal': refresh.stayed_line('sample', 'synthetic')
            + f' Handoff {HANDOFF} was not used. Its refusal could not be recorded (synthetic).',
        'stayed, on two lines': 'sample stayed on its current conversation: a\nb. ' + refresh.NO_RETRY,
        'before, with a remote loss alone': before() + refresh.REMOTE_LOSS,
        'before, one compactions': refresh.before_line('sample', HANDOFF, at=now, count=1).replace(
            '1 compaction', '1 compactions'),
        'started, another seat went down': told(now, proof='other down · pane %12 closed · process ended'),
        'started, a renewal pending': told(now, proof=DOWN + '; credential renewal for synthetic pending'),
        'started, the program still ending': told(now, proof='sample down · pane %12 closed · process still ending '
                                                             'after 10s; credential and launch left for the next tick'),
        'started, a stand-in proof': told(now, proof='Synthetic start'),
        'started, unknown reason words': told(now, words='reason given: synthetic'),
        'started, another wait': told(now, proof=DOWN + ' · still ending after 9s, ended after 14s; the relaunch '
                                                       'follows'),
        'started, with more text': told(now) + ' Synthetic more.',
        'started, another seat started': told(now, name='other'),
    }


@pytest.mark.parametrize('form', sorted(_forms()))
def test_the_exact_forms_the_ship_sends_are_routine(form):
    message = post.Message('rep-x', 'report', post.SHIP, 'desk', post.now(), _forms()[form])
    assert post_notices.routine(message) is not None
    assert post_notices.routine(post.Message('rep-x', 'report', post.SHIP, 'desk', post.now(), _forms()[form],
                                             speed='now')) is None, 'a fast notice is never routine'
    for other in (dict(kind='order'), dict(kind='question'), dict(sender='sample'), dict(re='ord-x')):
        fields = {**dict(kind='report', sender=post.SHIP, re=None), **other}
        assert post_notices.routine(post.Message('rep-x', fields['kind'], fields['sender'], 'desk', post.now(),
                                                 _forms()[form], re=fields['re'])) is None, other


@pytest.mark.parametrize('form', sorted(_passing()))
def test_every_other_form_and_every_alarm_is_not_routine(form):
    assert post_notices.routine(post.Message('rep-x', 'report', post.SHIP, 'desk', post.now(), _passing()[form])) \
        is None


# -- before, during and after the hold ------------------------------------------------------------------------

def test_a_routine_notice_before_or_during_the_hold_waits_and_the_successor_carries_it_once(held):
    w = held
    older = notice(w)
    hand = handoff(w)
    newer = notice(w, f"{refresh.started_received('sample', post.now())} (request {REQUEST})")
    for message in (older, newer):
        assert message.id not in waiting(w) and holds(w, message)
        assert message.id in carried(w) and message.id in successor(w)
    assert carried(w).count(older.id) == 1 and hand.id not in waiting(w)
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) == [
        f'{w.seat.name}: asked, deliveries held for fresh start']


@pytest.mark.parametrize('form', sorted(_passing()))
def test_every_other_ship_report_passes_the_hold(held, form):
    w = held
    handoff(w)
    message = notice(w, _passing()[form])
    assert message.id in waiting(w) and not holds(w, message) and message.id not in successor(w)


@pytest.mark.parametrize('kind', ['order', 'question'])
def test_the_ships_orders_and_questions_pass_whatever_their_words(held, kind):
    w = held
    handoff(w)
    message = notice(w, kind=kind)
    assert message.id in waiting(w) and message.id not in successor(w)


def test_a_fast_routine_notice_passes(held):
    w = held
    handoff(w)
    message = notice(w, speed='now')
    assert message.id in waiting(w)


def test_routine_notices_go_at_the_deadline_even_while_a_start_has_taken_the_hold(held, monkeypatch):
    w = held
    handoff(w)
    routine, work = notice(w), ordinary(w)
    delivery_hold.take_over(w.svc.runtime, w.svc.store, w.seat.name, now=post.now())
    at(monkeypatch, until(w) - timedelta(seconds=1))
    assert routine.id not in waiting(w) and work.id not in waiting(w)
    at(monkeypatch, until(w))
    assert routine.id in waiting(w) and not holds(w, routine) and routine.id not in successor(w)
    assert work.id not in waiting(w) and work.id in successor(w), 'the takeover still holds the crew post'
    assert waiting(w).count(routine.id) == 1


def test_a_restarted_service_reads_the_same_deadline(held, monkeypatch):
    w = held
    handoff(w)
    routine = notice(w)
    deadline = until(w)
    again = Service(w.svc.ship, w.svc.tmux)
    try:
        pending = lambda: [m.id for m in again.attempts.undelivered(again.store, w.seat.name)]  # noqa: E731
        at(monkeypatch, deadline - timedelta(seconds=1))
        assert routine.id not in pending()
        at(monkeypatch, deadline + timedelta(seconds=1))
        assert routine.id in pending() and until(w) == deadline
    finally:
        again.ledger.close()


def test_a_later_handoff_never_extends_the_routine_deadline(held, monkeypatch):
    w = held
    handoff(w)
    deadline = state(w)['until']
    routine = notice(w)
    handoff(w, body='Synthetic later handoff')
    assert state(w)['until'] == deadline
    at(monkeypatch, delivery_hold._moment(deadline) + timedelta(seconds=1))
    assert routine.id in waiting(w)


def test_a_cancelled_hold_releases_routine_notices_once(held):
    w = held
    handoff(w)
    routine = notice(w)
    delivery_hold.cancel(w.svc.runtime, w.seat.name)
    assert waiting(w).count(routine.id) == 1 and routine.id not in successor(w)


# -- a refusal on record -------------------------------------------------------------------------------------

def test_a_proved_unspent_refusal_releases_routine_notices_while_a_compaction_hold_goes_on(held):
    w = held
    handoff(w)
    routine, work = notice(w), ordinary(w)
    refused(w, unspent=True)
    assert routine.id in waiting(w) and routine.id not in successor(w)
    assert work.id not in waiting(w) and work.id in successor(w)
    assert delivery_hold.status(w.svc.runtime, [w.seat.name], now=post.now()) != []


@pytest.fixture
def asked(world, monkeypatch):
    """A refresh-owned hold: the seat's handoff answers an order with the refresh rule's own subject."""
    w = world
    monkeypatch.setattr(delivery_hold, '_seat', lambda ship, name: w.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda runtime, name: w.seat)
    monkeypatch.setattr(request_queue, 'own_proof',
                        lambda name, origin: dict(pane=origin['pid'], pane_start=origin['start']))
    w.request = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic request',
                                subject=refresh.SUBJECT)
    w.source[0].call()
    return w


def test_a_refused_explicit_retry_that_still_owns_its_handoff_releases_routine_notices(asked):
    w = asked
    handoff(w)
    routine, work = notice(w), ordinary(w)
    assert state(w)['owner'] == 'refresh' and routine.id not in waiting(w)
    refused(w, unspent=True)
    assert routine.id in waiting(w), 'released at once on the refusal'
    assert work.id not in waiting(w), 'the hold itself goes on for the retry'


def test_a_spent_refusal_ends_the_whole_hold(asked):
    w = asked
    handoff(w)
    routine, work = notice(w), ordinary(w)
    refused(w)
    assert routine.id in waiting(w) and work.id in waiting(w)


def test_a_starting_use_is_no_refusal(asked):
    w = asked
    handoff(w)
    routine = notice(w)
    refresh.folder(w.svc.runtime).mkdir(parents=True, exist_ok=True)
    (refresh.folder(w.svc.runtime) / f'{w.request.id}.json').write_text(json.dumps(dict(phase='starting')))
    assert routine.id not in waiting(w)


# -- posts due within the hold --------------------------------------------------------------------------------

def _due(w, when):
    deadline = until(w)
    return {'overdue': (deadline - timedelta(hours=2)).isoformat(),
            'one second before': (deadline - timedelta(seconds=1)).isoformat(),
            'at the deadline': deadline.isoformat(),
            'at the deadline, in another zone': deadline.astimezone(timezone(timedelta(hours=5))).isoformat()}[when]


@pytest.mark.parametrize('when', ['overdue', 'one second before', 'at the deadline', 'at the deadline, in another zone'])
@pytest.mark.parametrize('who', ['crew', 'ship'])
def test_a_post_due_by_the_deadline_passes_the_hold(held, who, when):
    w = held
    handoff(w)
    due = _due(w, when)
    message = (w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic due work', due=due)
               if who == 'crew' else notice(w, due=due))
    assert message.id in waiting(w) and not holds(w, message) and message.id not in successor(w)


@pytest.mark.parametrize('who', ['crew', 'ship'])
def test_a_later_due_time_alone_exempts_nothing(held, who):
    w = held
    handoff(w)
    due = (until(w) + timedelta(seconds=1)).isoformat()
    message = (w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic later work', due=due)
               if who == 'crew' else notice(w, due=due))
    assert message.id not in waiting(w) and holds(w, message) and message.id in successor(w)


UNKNOWN = ['tomorrow', '2099-12-31', '2099-12-31T23:59:00', 'soon, at 23:59', '2099-13-45T25:61:00+00:00', '']


@pytest.mark.parametrize('due', UNKNOWN)
def test_a_crew_post_whose_due_time_is_not_one_zoned_instant_stays_held(held, due):
    """Free text, a date alone, a time with no zone, a malformed time and an empty due: never guessed at, so the crew
    post keeps its hold, as every crew post does, and the successor carries it."""
    w = held
    handoff(w)
    message = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic work, due unknown', due=due)
    assert message.id not in waiting(w) and holds(w, message) and message.id in successor(w)


def test_a_naive_time_inside_the_hold_is_no_zoned_instant_and_stays_held(held):
    w = held
    handoff(w)
    naive = (until(w) - timedelta(minutes=5)).replace(tzinfo=None).isoformat()
    message = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic work, naive due', due=naive)
    assert message.id not in waiting(w) and holds(w, message)


@pytest.mark.parametrize('due', ['tomorrow', '2099-12-31'])
def test_a_crew_post_of_unknown_due_time_is_released_with_the_hold(held, monkeypatch, due):
    w = held
    handoff(w)
    message = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic work, due unknown', due=due)
    at(monkeypatch, until(w) + timedelta(seconds=1))
    assert waiting(w).count(message.id) == 1 and not holds(w, message)


@pytest.mark.parametrize('due', [due for due in UNKNOWN if due])
def test_a_routine_notice_of_unknown_due_time_still_passes(held, due):
    w = held
    handoff(w)
    message = notice(w, due=due)
    assert message.id in waiting(w) and not holds(w, message) and message.id not in successor(w)


def test_crew_posts_with_no_due_time_are_held_as_ever(held):
    w = held
    handoff(w)
    work = [w.svc.store.new(kind, 'synthetic-sender', w.seat.name, f'Synthetic {kind}') for kind in
            ('order', 'question', 'report', 'answer')]
    fast = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic fast work', speed='now')
    assert not {m.id for m in [*work, fast]} & set(waiting(w)), 'crew posts, a fast one too, wait as before'


def test_a_taken_hold_reads_its_own_later_deadline_for_crew_posts(held, monkeypatch):
    w = held
    handoff(w)
    delivery_hold.take_over(w.svc.runtime, w.svc.store, w.seat.name, now=post.now())
    within = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic due in the taken window',
                             due=(until(w) + delivery_hold.HOLD / 2).isoformat())
    beyond = w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic due beyond it',
                             due=(until(w) + delivery_hold.HOLD + timedelta(seconds=1)).isoformat())
    assert within.id in waiting(w) and beyond.id not in waiting(w)


def test_the_operator_and_alarms_pass_whatever_their_due_time(held):
    w = held
    handoff(w)
    later = (until(w) + timedelta(hours=1)).isoformat()
    his = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic word of the operator', due=later)
    alarm = notice(w, 'Synthetic alarm', due=later)
    assert his.id in waiting(w) and alarm.id in waiting(w)


# -- readiness, resend and the door -----------------------------------------------------------------------------

def test_a_held_routine_notice_keeps_readiness_and_a_due_post_releases_it(held):
    w = held
    hand = handoff(w)
    compaction.prepare_ready(w.seat, w.request.id, hand.id)
    notice(w)
    assert compaction.load(w.svc.runtime, w.seat.name)['attestation'] is not None, 'held: never reached the launch'
    w.svc.store.new('order', 'synthetic-sender', w.seat.name, 'Synthetic due work',
                    due=(until(w) - timedelta(minutes=1)).isoformat())
    assert compaction.load(w.svc.runtime, w.seat.name)['attestation'] is None, 'due work is new incoming work'


def test_a_resend_of_a_held_routine_notice_is_refused_before_any_attempt(held):
    w = held
    handoff(w)
    routine = notice(w)
    answer = w.svc.answer({'kind': 'resend', 'message': routine.id})
    assert answer == delivery_hold.RESEND_HELD.format(short=routine.short, seat=w.seat.name)
    assert routine.id not in w.svc.attempts.latest()


def test_a_routine_notice_delivered_after_release_is_never_carried_again(held, monkeypatch):
    w = held
    handoff(w)
    routine = notice(w)
    at(monkeypatch, until(w) + timedelta(seconds=1))
    attempt = w.svc.attempts.open(routine, w.seat.name, '%1', 123, None)
    w.svc.attempts.close(attempt, 'delivered')
    assert routine.id not in waiting(w) and routine.id not in successor(w)
