"""The ship's record-size start on a seat's own handoff (fresh_handoff): a refusal after its proved report is named at
once on the status line and told once to the systems seat; a handoff that counts is not held at its queue row; and
the down guard sees that handoff as its launch's own (Seat.current_handoffs).

Generated stand-ins only (test_cross_program_failover's running seat, a synthetic Codex record): no live seat,
program, account or tmux server is touched, and no message text of any seat is used.
"""

from contextlib import ExitStack
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import fresh_handoff, idle, post, provenance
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


def test_an_uncounted_handoff_is_refused_at_its_queue_row_shown_at_once_and_told_once(staged):
    r = staged
    handoff = reported(r)
    later_turn(r)  # input after its report: the handoff no longer counts, so its queue row stands
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {QUEUE}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words) and handoff.body not in notice.body
    assert fresh_handoff.load(r.svc.runtime, 'worker')['refused'] == dict(handoff=handoff.id, why=QUEUE)
    r.svc.fresh_handoffs()
    assert len(told(r)) == 1, 'told once'
    again = Service(r.seat.ship, r.seat.tmux)  # a restarted service
    try:
        again.fresh_handoffs()
        assert words in shown(again), 'shown again at once after a restart'
        assert len(told(r)) == 1, 'told once across a restart'
    finally:
        again.ledger.close()
    r.queue['unresolved'] = False  # the row clears: the start goes ahead, and the line clears with it
    r.svc.fresh_handoffs()
    assert len(r.launches) == 1 and shown(r.svc) is None and len(told(r)) == 1


def test_its_own_reporting_turn_still_running_is_preparation_and_a_later_turn_is_a_refusal(staged):
    r = staged
    handoff = report_handoff(r, r.order)  # its reporting turn has not ended
    r.queue['unresolved'] = True
    r.svc.fresh_handoffs()
    assert shown(r.svc) is None and told(r) == [] and not r.launches
    r.source.end('Synthetic final reply')
    later_turn(r, ended=False)  # a later turn, after the reporting turn's proved end, is still running
    r.svc.fresh_handoffs()
    words = f'worker: its fresh start on handoff {handoff.id} is refused: {idle.REASONS["turn-open"]}'
    assert words in shown(r.svc) and not r.launches
    [notice] = told(r)
    assert notice.body.startswith(words)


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
    later = Launched('%1', 101, (post.now() + timedelta(seconds=1)).isoformat(), 'first', None, ['codex'],
                     'synthetic', 'codex', start='1', provider_route=provenance.provider_route(s.pool))
    assert handoff.id not in s.current_handoffs(later), 'a handoff from before this launch is not its own'


def test_the_down_guard_holds_a_seat_over_its_record_size_handoff(staged):
    r = staged
    reported(r)
    with ExitStack() as owned:
        with pytest.raises(ShipError, match='It holds a handoff from its current launch'):
            r.seat._down_guard_under_claim(owned, None, None)
