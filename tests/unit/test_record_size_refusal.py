"""The ship's record-size start on a seat's own handoff (fresh_handoff): a refusal after its report is named at once on
the status line and told once to the systems seat; a handoff that counts is not held at its queue row; one made stale
by a later turn stays held whatever its queue says, until a renewed handoff on the same request replaces it; every
other staged route keeps its earlier rules; and the down guard sees the record-size handoff as its launch's own
(Seat.current_handoffs).

Generated stand-ins only (test_cross_program_failover's running seat, a synthetic Codex record): no live seat,
program, account or tmux server is touched, and no message text of any seat is used.
"""

from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, fresh_handoff, idle, post, provenance
from quarterdeck.seat import Launched
from quarterdeck.service import Service
from quarterdeck.ship import ShipError

from .test_cross_program_failover import running, usage  # noqa: F401
from .test_restart_resume_target import handoff_orders, report_handoff

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

REASON = 'the record is nearing its limit'
QUEUE = f'queue unknown: {idle.OWN_WATCH_NOTICE}'
STEP = ('worker', 'fresh_handoffs')


@pytest.fixture
def staged(running, monkeypatch):
    """The running seat with a systems seat beside it and the ship's record-size handoff order staged."""
    r = running
    r.seat.ship.seats['spock'] = replace(r.seat.ship.seats['worker'], name='spock', role='systems')
    usage(r.svc, 'first', 0.2)
    result = r.svc.request_fresh_handoff(r.seat, reason=REASON, expected_launch=r.seat.launched())
    assert result.disposition == 'staged'
    [r.order] = handoff_orders(r)
    assert fresh_handoff.record_size(fresh_handoff.load(r.svc.runtime, 'worker'))
    r.queue = {'unresolved': False}

    real = idle.reading

    def reading(seat, **kwargs):
        """The real reading of the synthetic record; with the switch on, its queue reads as the task notification
        queue left unresolved, as a generated Claude record would."""
        got = real(seat, **kwargs)
        if not r.queue['unresolved'] or got.state is None:
            return got
        state = replace(got.state, queue_error=idle.OWN_WATCH_NOTICE, queued=())
        return idle.Reading(state, idle.check(state))

    monkeypatch.setattr(fresh_handoff, 'idle', SimpleNamespace(reading=reading))
    return r


def told(r):
    return [m for m in r.svc.store.for_seat('spock') if m.sender == post.SHIP and 'its fresh start on handoff' in m.body]


def shown(svc):
    return svc.__dict__.get('seat_holds', {}).get(STEP)


def reported(r):
    handoff = report_handoff(r, r.order)
    r.source.end('Synthetic final reply')
    return handoff


def test_a_counted_handoff_starts_whatever_its_queue_row_says_and_only_once(staged):
    r = staged
    handoff = reported(r)
    r.queue['unresolved'] = True
    assert idle.check(fresh_handoff.idle.reading(r.seat).state).dimension == 'queue-unknown'
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and r.seat.launched().resume is None
    assert handoff.body in r.launches[-1][-1]
    assert shown(r.svc) is None and told(r) == []
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1, 'one handoff, one start'
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'done'


def later_turn(r, *, ended=True):
    r.source.begin('Synthetic later input', r.seat.spec.model, 'high')
    if ended:
        r.source.end('Synthetic later reply')


def renew(r, *, names=None):
    """A later turn in which the seat posts a new handoff on the same request and reports it to ship (or a report
    that NAMES another order), then ends."""
    r.source.begin('Synthetic renewal input', r.seat.spec.model, 'high')
    handoff = r.svc.store.new('order', 'worker', 'worker', 'Synthetic renewed notes to carry in full', re=r.order.id)
    r.svc.store.new('report', 'worker', post.SHIP, f'Handoff: {names or handoff.id}', re=r.order.id)
    r.source.end('Synthetic renewal reply')
    return handoff


def stale_words(handoff):
    return f'worker: its fresh start on handoff {handoff.id} is refused: {fresh_handoff.STALE}'


def test_a_stale_handoff_stays_held_when_its_queue_clears_and_a_renewal_starts_once(staged):
    r = staged
    handoff = reported(r)
    later_turn(r)  # input after its report: the handoff is stale
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    words = stale_words(handoff)
    assert words in shown(r.svc) and not r.launches, 'the first refusal names the stale handoff, not its queue row'
    [notice] = told(r)
    assert notice.body.startswith(words) and handoff.body not in notice.body
    assert fresh_handoff.load(r.svc.runtime, 'worker')['refused'] == dict(handoff=handoff.id, why=fresh_handoff.STALE)
    r.svc.fresh_handoffs()
    assert len(told(r)) == 1, 'told once'
    again = Service(r.seat.ship, r.seat.tmux)  # a restarted service
    try:
        again.fresh_handoffs()
        assert words in shown(again), 'shown again at once after a restart'
        assert len(told(r)) == 1, 'told once across a restart'
    finally:
        again.ledger.close()
    r.queue['unresolved'] = False  # a clean queue cannot restore a stale handoff
    r.svc.fresh_handoffs()
    r.svc.fresh_handoffs()
    assert not r.launches and words in shown(r.svc) and len(told(r)) == 1
    r.queue['unresolved'] = True  # the renewal counts, so its queue row does not hold it
    renewed = renew(r)
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and r.seat.launched().resume is None
    assert renewed.body in r.launches[-1][-1] and handoff.body not in r.launches[-1][-1], 'the renewal, not the stale'
    assert shown(r.svc) is None and len(told(r)) == 1, 'the line clears, and the renewal was never refused'
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1, 'one renewal, one start'
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'done'


def test_a_renewal_naming_no_open_handoff_of_its_own_is_refused_and_the_earlier_report_is_not_taken(staged):
    r = staged
    handoff = reported(r)  # a report that would count on its own
    stranger = r.svc.store.new('order', 'worker', 'worker', 'Synthetic unrelated notes')  # not on this request
    renew(r, names=stranger.id)
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {stranger.id} is refused: {fresh_handoff.NOT_OPEN}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words) and handoff.id not in notice.body


def test_an_unproved_posting_turn_is_held_and_named(staged, monkeypatch):
    r = staged
    handoff = reported(r)
    monkeypatch.setattr(compaction, 'posted_in_last_turn', lambda *a: False)  # its last turn cannot be proved
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {fresh_handoff.UNPROVED}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


def test_its_own_reporting_turn_still_running_is_preparation_and_a_later_turn_is_a_refusal(staged):
    r = staged
    handoff = report_handoff(r, r.order)  # its reporting turn has not ended
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is None and told(r) == [] and not r.launches
    r.source.end('Synthetic final reply')
    later_turn(r, ended=False)  # a later turn, after the reporting turn's proved end, is still running
    r.svc.fresh_handoffs()
    words = stale_words(handoff)
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


def test_a_staged_route_other_than_record_size_keeps_its_earlier_rules(running):
    r = running
    usage(r.svc, 'first', 0.2)
    result = fresh_handoff.request(r.seat, reason='synthetic other route', expected_launch=r.seat.launched(),
                                   service=r.svc)
    assert result.disposition == 'staged'
    assert not fresh_handoff.record_size(fresh_handoff.load(r.svc.runtime, 'worker'))
    [order] = handoff_orders(r)
    handoff = report_handoff(r, order)
    r.source.end('Synthetic final reply')
    later_turn(r)
    r.svc.store.new('report', 'worker', post.SHIP, 'Handoff: ord-synthetic-not-a-handoff', re=order.id)
    r.svc.fresh_handoffs()  # as before: the oldest proved report, and no refusal shown or told
    assert len(r.launches) == 1 and handoff.body in r.launches[-1][-1]
    assert shown(r.svc) is None
    assert s_current(r) == set(), 'and its handoff is not counted as the record-size one'


def test_incoming_work_after_the_reporting_turn_is_refused_and_told_at_once(staged):
    r = staged
    handoff = reported(r)
    r.svc.store.new('order', 'issuer', 'worker', 'Synthetic newer order')  # not yet delivered
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: incoming work has not reached it yet'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


@pytest.mark.parametrize('case, why', [
    ('unavailable', 'its observed launch is no longer running'),
    ('pending', 'a delivery to it is not settled'),
    ('record', 'its record is no longer the one its handoff was asked on'),
])
def test_each_refusal_before_the_idle_proof_is_named_and_told(staged, monkeypatch, case, why):
    r = staged
    handoff = reported(r)
    if case == 'unavailable':
        monkeypatch.setattr(fresh_handoff, '_unavailable', lambda *a: True)
    elif case == 'pending':
        monkeypatch.setattr(fresh_handoff.pending, 'active', lambda seat: True)
    else:
        monkeypatch.setattr(fresh_handoff, '_current_record', lambda seat: 'synthetic-other-record')
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {why}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


def test_a_bare_order_with_no_report_is_no_refusal(staged):
    r = staged
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is None and told(r) == [] and not r.launches


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_a_later_launch_supersedes_the_refused_handoff_and_clears_its_line(staged):
    r = staged
    reported(r)
    later_turn(r)
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is not None and len(told(r)) == 1
    r.queue['unresolved'] = False
    r.seat.fresh()  # another launch: the refused handoff is not this launch's
    r.svc.fresh_handoffs()
    assert fresh_handoff.load(r.svc.runtime, 'worker')['phase'] == 'superseded'
    assert shown(r.svc) is None and len(told(r)) == 1 and len(r.launches) == 1


def s_current(r):
    return r.seat.current_handoffs(r.seat.launched())


def test_the_launch_counts_its_record_size_handoff_and_only_its_own(staged):
    r = staged
    s = r.seat
    handoff = reported(r)
    other = r.svc.store.new('order', 'issuer', 'worker', 'Synthetic order', subject=fresh_handoff.SUBJECT)
    not_ship = r.svc.store.new('order', 'worker', 'worker', 'Synthetic notes', re=other.id)
    stranger = r.svc.store.new('order', 'issuer', 'worker', 'Synthetic notes', re=r.order.id)
    found = s.current_handoffs(s.launched())
    assert handoff.id in found
    assert not_ship.id not in found and stranger.id not in found
    renewed = renew(r)
    assert {handoff.id, renewed.id} <= s_current(r), 'a renewal and the stale handoff it replaces alike'
    later = Launched('%1', 101, (post.now() + timedelta(seconds=1)).isoformat(), 'first', None, ['codex'],
                     'synthetic', 'codex', start='1', provider_route=provenance.provider_route(s.pool))
    assert handoff.id not in s.current_handoffs(later), 'a handoff from before this launch is not its own'


def test_the_down_guard_holds_a_seat_over_its_record_size_handoff(staged):
    r = staged
    reported(r)
    with ExitStack() as owned:
        with pytest.raises(ShipError, match='It holds a handoff from its current launch'):
            r.seat._down_guard_under_claim(owned, None, None)
